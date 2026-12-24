"""人工复核、字段覆盖与状态流转服务（Stage 4）。

铁律：classifications 表中的原始 AI 预测记录绝对零修改；
所有人工覆盖与审批动作均追加写入 review_history，并由 Python LeadScorer 重算有效分数。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import Classification, Contact, Inquiry, ReviewHistory, ReviewUndo, TaxonomyCategory
from app.schemas.classification import BuyingStage, CustomerType, InquiryIntent, IsIcp, Urgency
from app.services.email_parser import is_free_email_domain
from app.services.inquiry_pipeline import build_effective_decision
from app.services.lead_scorer import LeadScorer, ScoreInput, has_spec_clues, load_scoring_weights

VALID_REVIEW_ACTIONS = {"approve", "reject", "override_only", "reopen"}
ENUM_VALIDATORS: dict[str, set[str]] = {
    "inquiry_intent": {e.value for e in InquiryIntent},
    "customer_type": {e.value for e in CustomerType},
    "buying_stage": {e.value for e in BuyingStage},
    "urgency": {e.value for e in Urgency},
    "is_icp": {e.value for e in IsIcp},
}
ALLOWED_OVERRIDE_KEYS = {
    "inquiry_intent",
    "customer_type",
    "industry",
    "product_category",
    "buying_stage",
    "urgency",
    "is_icp",
    "worth_follow_up",
    "company_name",
}


def _validate_overrides(session: Session, overrides: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, val in overrides.items():
        if key not in ALLOWED_OVERRIDE_KEYS:
            raise AppError(422, "INVALID_OVERRIDE_FIELD", f"不支持覆盖字段：{key}")
        if val is None:
            continue
        if key in ENUM_VALIDATORS:
            sval = str(val).strip()
            if sval not in ENUM_VALIDATORS[key]:
                raise AppError(422, "INVALID_OVERRIDE_VALUE", f"字段 {key} 取值非法：{sval}")
            cleaned[key] = sval
        elif key == "worth_follow_up":
            if isinstance(val, bool):
                cleaned[key] = val
            elif isinstance(val, str):
                cleaned[key] = val.strip().lower() in {"true", "1", "yes", "on"}
            else:
                cleaned[key] = bool(val)
        elif key in {"industry", "product_category"}:
            sval = str(val).strip()
            if not sval:
                continue
            if sval not in {"other", "unknown"}:
                exists = session.execute(
                    select(TaxonomyCategory.id).where(
                        TaxonomyCategory.category_type == key,
                        TaxonomyCategory.code == sval,
                    )
                ).scalar_one_or_none()
                if exists is None:
                    raise AppError(422, "UNKNOWN_TAXONOMY_CODE", f"类目 {key}={sval} 不存在。")
            cleaned[key] = sval
        elif key == "company_name":
            sval = str(val).strip()[:255]
            if sval:
                cleaned[key] = sval
    return cleaned


def get_review_queue(
    session: Session,
    *,
    priority: str | None = None,
    min_confidence: float | None = None,
    max_confidence: float | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    stmt = (
        select(Inquiry)
        .where(Inquiry.review_status == "pending_review")
        .order_by(desc(Inquiry.current_lead_score), desc(Inquiry.received_at), desc(Inquiry.id))
    )
    if priority:
        stmt = stmt.where(Inquiry.current_priority == priority)
    rows = session.execute(stmt).scalars().all()

    items: list[dict[str, Any]] = []
    for inq in rows:
        latest_cls = session.execute(
            select(Classification).where(
                Classification.inquiry_id == inq.id,
                Classification.is_latest.is_(True),
            )
        ).scalar_one_or_none()
        conf = latest_cls.overall_confidence if latest_cls else None
        if min_confidence is not None and (conf is None or conf < min_confidence):
            continue
        if max_confidence is not None and (conf is None or conf > max_confidence):
            continue
        reviews = session.execute(
            select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(ReviewHistory.created_at, ReviewHistory.id)
        ).scalars().all()
        eff = build_effective_decision(latest_cls, list(reviews))
        items.append(
            {
                "id": inq.id,
                "sender_name": inq.sender_name,
                "sender_email": inq.sender_email,
                "sender_domain": inq.sender_domain,
                "parsed_company_name": inq.parsed_company_name,
                "subject": inq.subject,
                "body_excerpt": (inq.body_text or "")[:240],
                "received_at": inq.received_at.isoformat() if inq.received_at else None,
                "review_status": inq.review_status,
                "current_lead_score": inq.current_lead_score,
                "current_priority": inq.current_priority,
                "overall_confidence": conf,
                "effective_decision": eff["effective_values"],
                "has_human_override": eff["has_human_override"],
            }
        )

    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def submit_review(
    session: Session,
    *,
    inquiry_id: int,
    action: str,
    reviewer_name: str = "founder",
    overrides: dict[str, Any] | None = None,
    comment: str | None = None,
) -> tuple[ReviewHistory, Inquiry]:
    if action not in VALID_REVIEW_ACTIONS:
        raise AppError(422, "INVALID_REVIEW_ACTION", f"非法复核动作：{action}")

    inq = session.get(Inquiry, inquiry_id)
    if inq is None:
        raise AppError(404, "INQUIRY_NOT_FOUND", f"未找到询盘 #{inquiry_id}。")

    latest_cls = session.execute(
        select(Classification).where(
            Classification.inquiry_id == inq.id,
            Classification.is_latest.is_(True),
        )
    ).scalar_one_or_none()
    if action == "approve" and latest_cls is None:
        raise AppError(409, "INQUIRY_NOT_CLASSIFIED", f"询盘 #{inquiry_id} 尚未分类，请先运行 AI 分类再批准。")
    prior_reviews = session.execute(
        select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(ReviewHistory.created_at, ReviewHistory.id)
    ).scalars().all()

    current_effective = dict(build_effective_decision(latest_cls, list(prior_reviews))["effective_values"])
    current_effective["company_name"] = inq.parsed_company_name

    cleaned_overrides = _validate_overrides(session, overrides or {})
    actual_overrides: dict[str, Any] = {}
    previous_values: dict[str, Any] = {}
    final_values = dict(current_effective)

    for k, new_val in cleaned_overrides.items():
        old_val = current_effective.get(k)
        if old_val != new_val:
            actual_overrides[k] = new_val
            previous_values[k] = old_val
            final_values[k] = new_val

    if "company_name" in actual_overrides:
        # 公司名覆盖只作用于当前询盘（N2）：不改写按域名共享的 companies.name，
        # 否则同域名下其他已批准询盘显示的公司名和同步载荷会在未经重新批准的情况下改变。
        # 该询盘的同步载荷通过 review_history 中的 company_name 覆盖取到新名称。
        inq.parsed_company_name = actual_overrides["company_name"]

    is_free = is_free_email_domain(inq.sender_domain)
    if inq.contact_id:
        contact = session.get(Contact, inq.contact_id)
        if contact is not None:
            is_free = bool(contact.is_free_email)

    recalculated_score: int | None = inq.current_lead_score
    recalculated_priority: str | None = inq.current_priority
    if final_values.get("inquiry_intent"):
        scorer = LeadScorer(load_scoring_weights(session))
        scored = scorer.score(
            ScoreInput(
                inquiry_intent=str(final_values.get("inquiry_intent") or "other"),
                buying_stage=str(final_values.get("buying_stage") or "early_research"),
                urgency=str(final_values.get("urgency") or "low"),
                is_icp=str(final_values.get("is_icp") or "unknown"),
                is_free_email=is_free,
                has_company_name=bool(final_values.get("company_name") or inq.parsed_company_name),
                has_phone=bool(inq.parsed_phone),
                has_spec_clues=has_spec_clues(inq.subject, inq.body_text),
            )
        )
        recalculated_score = scored.lead_score
        recalculated_priority = scored.priority
        inq.current_lead_score = recalculated_score
        inq.current_priority = recalculated_priority

    if action == "approve":
        inq.review_status = "approved"
    elif action == "reject":
        inq.review_status = "rejected"
    elif action == "reopen":
        inq.review_status = "pending_review"
    elif action == "override_only" and actual_overrides and inq.review_status == "approved":
        # 已批准的内容被人工修正改变后，旧审批失效，需重新批准才能同步（M1）。
        inq.review_status = "pending_review"

    rev = ReviewHistory(
        inquiry_id=inq.id,
        classification_id=latest_cls.id if latest_cls else None,
        reviewer_name=(reviewer_name or "founder").strip()[:100] or "founder",
        action=action,
        overridden_fields=actual_overrides,
        previous_values=previous_values,
        final_values=final_values,
        recalculated_lead_score=recalculated_score,
        recalculated_priority=recalculated_priority,
        comment=comment.strip() if comment and comment.strip() else None,
    )
    session.add(rev)
    session.flush()
    return rev, inq


UNDO_COMMENT_PREFIX = "撤销复核 #"
UNDOABLE_ACTIONS = {"approve", "reject", "override_only"}


def undo_targets(session: Session, reviews: list[ReviewHistory]) -> dict[int, int]:
    """返回 {撤销记录 id: 被撤销的复核 id}，只依据结构化表 review_undos，不解析备注。

    只承认 undo_review 能写出的形状：撤销记录是 reopen，与被撤销的复核属于同一询盘，
    被撤销的是紧挨在它前面的一条 approve / reject / override_only。其他形状一律忽略，
    对应的 reopen 按普通「重新打开」处理。
    """
    if not reviews:
        return {}
    ids = [rv.id for rv in reviews]
    rows = session.execute(
        select(ReviewUndo.undo_review_id, ReviewUndo.target_review_id).where(ReviewUndo.undo_review_id.in_(ids))
    ).all()
    recorded = {int(u): int(t) for u, t in rows}
    by_id = {rv.id: rv for rv in reviews}
    position = {rv.id: i for i, rv in enumerate(reviews)}
    valid: dict[int, int] = {}
    for undo_id, target_id in recorded.items():
        undo = by_id.get(undo_id)
        target = by_id.get(target_id)
        if undo is None or target is None or undo.action != "reopen":
            continue
        if undo.inquiry_id != target.inquiry_id or target.action not in UNDOABLE_ACTIONS:
            continue
        if position[undo_id] == 0 or reviews[position[undo_id] - 1].id != target_id:
            continue
        valid[undo_id] = target_id
    return valid


def drop_undone_reviews(reviews: list[ReviewHistory], targets: dict[int, int]) -> list[ReviewHistory]:
    """去掉被撤销的复核和撤销记录本身，其余记录保持原顺序。"""
    removed = set(targets) | set(targets.values())
    return [rv for rv in reviews if rv.id not in removed]


def _replay_status(reviews: list[ReviewHistory]) -> str:
    """按时间顺序重放复核动作，推算复核状态。"""
    status = "pending_review"
    for rv in reviews:
        if rv.action == "approve":
            status = "approved"
        elif rv.action == "reject":
            status = "rejected"
        elif rv.action == "reopen":
            status = "pending_review"
        elif rv.action == "override_only" and rv.overridden_fields and status == "approved":
            status = "pending_review"
    return status


def undo_review(
    session: Session,
    *,
    inquiry_id: int,
    review_id: int,
    reviewer_name: str = "founder",
) -> tuple[ReviewHistory, Inquiry]:
    """撤销刚保存的一次人工复核（追加一条 reopen 记录，不删除历史、不改原始预测）。

    只允许撤销该询盘最近一次复核，且该次复核本身不能是撤销/重新打开。
    撤销与目标的对应关系写入 review_undos；备注只供人阅读，不参与判断。
    """
    inq = session.get(Inquiry, inquiry_id)
    if inq is None:
        raise AppError(404, "INQUIRY_NOT_FOUND", f"未找到询盘 #{inquiry_id}。")
    reviews = list(session.execute(
        select(ReviewHistory)
        .where(ReviewHistory.inquiry_id == inq.id)
        .order_by(ReviewHistory.created_at, ReviewHistory.id)
    ).scalars().all())
    if not reviews or reviews[-1].id != review_id:
        raise AppError(409, "UNDO_NOT_LATEST", "只能撤销这条询盘最近一次保存的标注。")
    target = reviews[-1]
    if target.action not in UNDOABLE_ACTIONS:
        raise AppError(409, "UNDO_NOT_ALLOWED", "这次操作已经是撤销或重新打开，不能再撤销。")

    # 之前的状态：先去掉之前已被撤销的复核和对应的撤销记录，再重放剩下的动作。
    # 否则之前的撤销记录（也是一条 reopen）会被当成普通重新打开，状态被算成待复核。
    earlier = reviews[:-1]
    previous_status = _replay_status(drop_undone_reviews(earlier, undo_targets(session, earlier)))
    prev_values = dict(target.previous_values or {})
    # 公司名：previous_values 里记的是覆盖前的值
    restore: dict[str, Any] = {}
    for k, v in prev_values.items():
        if k not in ALLOWED_OVERRIDE_KEYS:
            continue
        if v is None:
            # 覆盖前没有值：分类字段回到 unknown（如果允许），否则保持现状
            if k in {"industry", "product_category"}:
                restore[k] = "unknown"
            continue
        restore[k] = v

    rev, inq = submit_review(
        session,
        inquiry_id=inquiry_id,
        action="reopen",
        reviewer_name=reviewer_name,
        overrides=restore,
        comment=f"{UNDO_COMMENT_PREFIX}{target.id}（{target.action}）",
    )
    session.add(ReviewUndo(undo_review_id=rev.id, inquiry_id=inq.id, target_review_id=target.id))
    inq.review_status = previous_status
    session.flush()
    return rev, inq
