"""人工反馈闭环：汇总 app 内的人工复核，计算与 Jev 原始预测的一致率，并导出人工标签。

- 只读取 ``classifications``（原始预测，只追加、不修改）和 ``review_history``（人工复核）。
- 一致率（agreement）= Jev 被复核时的原始预测与人工复核结果逐字段相同的比例。
  它不是真实准确率；评测状态始终为「未评测」。
- 没有任何人工复核时，报告写明「没有人工标签」，不给出任何百分比。
- 不根据复核自动修改分类规则；不上传任何数据。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Classification, Inquiry, ReviewHistory

FEEDBACK_FIELDS: tuple[str, ...] = (
    "inquiry_intent",
    "customer_type",
    "industry",
    "product_category",
    "buying_stage",
    "urgency",
    "is_icp",
    "worth_follow_up",
)
FIELD_LABELS_ZH = {
    "inquiry_intent": "询盘意图",
    "customer_type": "客户类型",
    "industry": "行业",
    "product_category": "产品大类",
    "buying_stage": "采购阶段",
    "urgency": "紧急程度",
    "is_icp": "是否 ICP",
    "worth_follow_up": "是否值得跟进",
}
DECISION_ACTIONS = {"approve", "override_only", "reject"}
UNDO_COMMENT_PREFIX = "撤销复核 #"
EXPORT_FORMAT = "jev-app-human-review-labels-v1"
NOT_EVALUATED = "未评测"
NO_HUMAN_LABELS_MESSAGE = "还没有人工复核记录，因此没有人工标签，不计算一致率，也不显示任何准确率。"
AGREEMENT_NOTE = (
    "一致率是 Jev 原始预测与 app 中已记录人工复核之间的逐字段相同比例，"
    "只反映这些复核，不是真实世界准确率，也不是经确认的真实评测。评测状态保持「未评测」。"
)
NO_LABELS_REASON = {
    "override_only": "只保存了修正但尚未批准：未修改的字段不算人工确认",
    "reject": "已拒绝：拒绝本身不给出正确标签，只统计同时修正过的字段",
    "prediction_changed_after_review": "复核后重新运行了分类，原复核针对的是旧版本预测",
    "no_reviewed_prediction": "复核时没有可对照的分类结果",
}


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _prediction(cls: Classification) -> dict[str, Any]:
    return {
        "inquiry_intent": cls.inquiry_intent,
        "customer_type": cls.customer_type,
        "industry": cls.industry,
        "product_category": cls.product_category,
        "buying_stage": cls.buying_stage,
        "urgency": cls.urgency,
        "is_icp": cls.is_icp,
        "worth_follow_up": bool(cls.worth_follow_up),
    }


def _norm(field: str, value: Any) -> Any:
    if field == "worth_follow_up" and value is not None:
        if isinstance(value, str):
            return value.strip().lower() in {"true", "1", "yes", "on"}
        return bool(value)
    return value


def _drop_undone(reviews: list[ReviewHistory]) -> list[ReviewHistory]:
    """撤销记录（reopen，备注为「撤销复核 #N…」）只作废第 N 条复核，其余复核仍然有效。"""
    undone: set[int] = set()
    skip: set[int] = set()
    for rv in reviews:
        comment = rv.comment or ""
        if rv.action == "reopen" and comment.startswith(UNDO_COMMENT_PREFIX):
            digits = ""
            for ch in comment[len(UNDO_COMMENT_PREFIX):]:
                if not ch.isdigit():
                    break
                digits += ch
            if digits:
                undone.add(int(digits))
                skip.add(rv.id)
    return [rv for rv in reviews if rv.id not in undone and rv.id not in skip]


def _latest_cycle(reviews: list[ReviewHistory]) -> list[ReviewHistory]:
    """reopen 表示之前的复核结论作废，只看最后一次 reopen 之后的复核。"""
    reviews = _drop_undone(list(reviews))
    start = 0
    for i, rv in enumerate(reviews):
        if rv.action == "reopen":
            start = i + 1
    return [rv for rv in reviews[start:] if rv.action in DECISION_ACTIONS]


def build_feedback_records(session: Session) -> list[dict[str, Any]]:
    inquiries = session.execute(select(Inquiry).order_by(Inquiry.id)).scalars().all()
    records: list[dict[str, Any]] = []
    for inq in inquiries:
        reviews = session.execute(
            select(ReviewHistory)
            .where(ReviewHistory.inquiry_id == inq.id)
            .order_by(ReviewHistory.created_at, ReviewHistory.id)
        ).scalars().all()
        cycle = _latest_cycle(list(reviews))
        if not cycle:
            continue
        last = cycle[-1]
        reviewed_cls = session.get(Classification, last.classification_id) if last.classification_id else None
        if reviewed_cls is None:
            # 旧记录可能没有 classification_id：取复核之前最新的一版预测。
            reviewed_cls = session.execute(
                select(Classification)
                .where(Classification.inquiry_id == inq.id, Classification.created_at <= last.created_at)
                .order_by(Classification.version.desc())
            ).scalars().first()
        latest_cls = session.execute(
            select(Classification).where(Classification.inquiry_id == inq.id, Classification.is_latest.is_(True))
        ).scalar_one_or_none()

        corrections: dict[str, Any] = {}
        for rv in cycle:
            if isinstance(rv.overridden_fields, dict):
                for k, v in rv.overridden_fields.items():
                    if k in FEEDBACK_FIELDS:
                        corrections[k] = v

        final_values = last.final_values if isinstance(last.final_values, dict) else {}
        human_labels: dict[str, Any] = {}
        exclusion: str | None = None
        if reviewed_cls is None:
            exclusion = "no_reviewed_prediction"
        elif latest_cls is not None and latest_cls.id != reviewed_cls.id:
            exclusion = "prediction_changed_after_review"
        elif last.action == "approve":
            for f in FEEDBACK_FIELDS:
                if f in final_values and final_values[f] is not None:
                    human_labels[f] = _norm(f, final_values[f])
        else:
            for f, v in corrections.items():
                human_labels[f] = _norm(f, v)
            if not human_labels:
                exclusion = last.action

        prediction = _prediction(reviewed_cls) if reviewed_cls is not None else None
        field_results: dict[str, dict[str, Any]] = {}
        if prediction is not None and exclusion is None:
            for f, hv in human_labels.items():
                field_results[f] = {
                    "prediction": prediction.get(f),
                    "human_label": hv,
                    "agreed": prediction.get(f) == hv,
                    "corrected_by_human": f in corrections,
                }
        if not field_results and exclusion is None:
            exclusion = last.action if last.action != "approve" else "no_reviewed_prediction"
        mismatches = [
            {"field": f, "field_label": FIELD_LABELS_ZH[f], **fr} for f, fr in field_results.items() if not fr["agreed"]
        ]
        records.append(
            {
                "inquiry_id": inq.id,
                "subject": inq.subject,
                "review_status": inq.review_status,
                "last_action": last.action,
                "reviewer_name": last.reviewer_name,
                "reviewed_at": _iso(last.created_at),
                "review_count_in_cycle": len(cycle),
                "reviewers": sorted({rv.reviewer_name for rv in cycle if rv.reviewer_name}),
                "reviewed_classification_id": reviewed_cls.id if reviewed_cls else None,
                "reviewed_classification_version": reviewed_cls.version if reviewed_cls else None,
                "engine_name": reviewed_cls.engine_name if reviewed_cls else None,
                "model_version": reviewed_cls.model_version if reviewed_cls else None,
                "original_prediction": prediction,
                "human_corrections": corrections,
                "human_labels": human_labels if field_results else {},
                "label_source": "human_review_in_app",
                "field_results": field_results,
                "mismatches": mismatches,
                "excluded_from_agreement": None if field_results else exclusion,
                "excluded_reason": None if field_results else NO_LABELS_REASON.get(exclusion or ""),
                "comment": last.comment,
            }
        )
    return records


def build_feedback_report(session: Session) -> dict[str, Any]:
    records = build_feedback_records(session)
    total_inquiries = session.execute(select(Inquiry.id)).scalars().all()
    classified = session.execute(
        select(Classification.inquiry_id).where(Classification.is_latest.is_(True))
    ).scalars().all()

    by_action = {"approve": 0, "override_only": 0, "reject": 0}
    for r in records:
        by_action[r["last_action"]] = by_action.get(r["last_action"], 0) + 1

    per_field: dict[str, dict[str, Any]] = {
        f: {"field": f, "field_label": FIELD_LABELS_ZH[f], "labeled": 0, "agreed": 0, "corrected": 0, "agreement": None}
        for f in FEEDBACK_FIELDS
    }
    labeled_total = agreed_total = 0
    exact_records = scored_records = 0
    for r in records:
        if not r["field_results"]:
            continue
        scored_records += 1
        all_ok = True
        for f, fr in r["field_results"].items():
            st = per_field[f]
            st["labeled"] += 1
            labeled_total += 1
            if fr["corrected_by_human"]:
                st["corrected"] += 1
            if fr["agreed"]:
                st["agreed"] += 1
                agreed_total += 1
            else:
                all_ok = False
        exact_records += 1 if all_ok else 0
    for st in per_field.values():
        st["agreement"] = round(st["agreed"] / st["labeled"], 4) if st["labeled"] else None

    has_reviews = bool(records)
    has_labels = labeled_total > 0
    mismatches = [
        dict(m, inquiry_id=r["inquiry_id"], subject=r["subject"], reviewer_name=r["reviewer_name"], reviewed_at=r["reviewed_at"])
        for r in records
        for m in r["mismatches"]
    ]
    excluded = [
        {
            "inquiry_id": r["inquiry_id"],
            "last_action": r["last_action"],
            "reason": r["excluded_from_agreement"],
            "reason_text": r["excluded_reason"],
        }
        for r in records
        if r["excluded_from_agreement"]
    ]
    message = None
    if not has_reviews:
        message = NO_HUMAN_LABELS_MESSAGE
    elif not has_labels:
        message = "已有人工复核，但没有可用于比对的人工标签（例如只有未附带修正的拒绝），因此不计算一致率。"
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inquiries_total": len(total_inquiries),
        "inquiries_classified": len(set(classified)),
        "inquiries_reviewed": len(records),
        "reviews_by_last_action": by_action,
        "has_human_reviews": has_reviews,
        "has_human_labels": has_labels,
        "records_scored": scored_records,
        "field_labels_scored": labeled_total,
        "field_labels_agreed": agreed_total,
        "agreement_with_human_reviews": round(agreed_total / labeled_total, 4) if has_labels else None,
        "exact_match_records": exact_records if has_labels else None,
        "exact_match_rate_with_human_reviews": (
            round(exact_records / scored_records, 4) if has_labels and scored_records else None
        ),
        "per_field": [per_field[f] for f in FEEDBACK_FIELDS],
        "mismatches": mismatches,
        "excluded_from_agreement": excluded,
        "records": records,
        "message": message,
        "agreement_note": AGREEMENT_NOTE,
        "accuracy": None,
        "evaluated": False,
        "evaluation_status": NOT_EVALUATED,
        "rules_auto_updated": False,
    }


def build_labels_export(session: Session) -> dict[str, Any]:
    """本地导出：人工复核得到的标签，供之后人工分析并改进规则。"""
    report = build_feedback_report(session)
    return {
        "format": EXPORT_FORMAT,
        "generated_at": report["generated_at"],
        "label_source": "human_review_in_app",
        "description": (
            "Labels derived from human reviews recorded in the Inquiry Intelligence app. "
            "Reviewers saw Jev's prediction before reviewing, so these are not blind labels. "
            "Not a confirmed real evaluation; do not report as real-world accuracy."
        ),
        "说明": "这些标签来自 app 内的人工复核。复核人在复核前能看到 Jev 的预测，因此不是盲标。不是经确认的真实评测，不能当作真实准确率。",
        "confirmed_real_evaluation": False,
        "evaluated": False,
        "evaluation_status": NOT_EVALUATED,
        "rules_auto_updated": False,
        "stored": "local download only; nothing is uploaded",
        "inquiries_reviewed": report["inquiries_reviewed"],
        "has_human_labels": report["has_human_labels"],
        "agreement_with_human_reviews": report["agreement_with_human_reviews"],
        "records": [
            {
                "inquiry_id": r["inquiry_id"],
                "label_source": r["label_source"],
                "last_action": r["last_action"],
                "reviewer_name": r["reviewer_name"],
                "reviewed_at": r["reviewed_at"],
                "reviewed_classification_id": r["reviewed_classification_id"],
                "reviewed_classification_version": r["reviewed_classification_version"],
                "engine_name": r["engine_name"],
                "model_version": r["model_version"],
                "original_prediction": r["original_prediction"],
                "human_corrections": r["human_corrections"],
                "human_labels": r["human_labels"],
                "mismatched_fields": [m["field"] for m in r["mismatches"]],
                "excluded_from_agreement": r["excluded_from_agreement"],
                "comment": r["comment"],
            }
            for r in report["records"]
        ],
    }
