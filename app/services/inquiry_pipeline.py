"""询盘分类与评分流水线（Stage 3）。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Classification, Contact, Inquiry, ReviewHistory, TaxonomyCategory
from app.services.decision.base import DecisionContext, DecisionEngine, TaxonomyOption
from app.services.decision.factory import get_decision_engine
from app.services.email_parser import is_free_email_domain
from app.services.lead_scorer import LeadScorer, ScoreInput, has_spec_clues, load_scoring_weights


def load_active_taxonomy_options(session: Session) -> tuple[list[TaxonomyOption], list[TaxonomyOption]]:
    rows = session.execute(
        select(TaxonomyCategory)
        .where(TaxonomyCategory.is_active.is_(True))
        .order_by(TaxonomyCategory.sort_order, TaxonomyCategory.id)
    ).scalars().all()
    industries: list[TaxonomyOption] = []
    products: list[TaxonomyOption] = []
    for r in rows:
        opt = TaxonomyOption(code=r.code, label=r.label, description=r.description or "")
        if r.category_type == "industry":
            industries.append(opt)
        elif r.category_type == "product_category":
            products.append(opt)
    return industries, products


def build_effective_decision(
    classification: Classification | None,
    reviews: list[ReviewHistory],
) -> dict:
    """合并最新 AI 分类与按时间排序的人工覆盖记录，返回当前生效结论。"""
    if classification is None:
        base: dict = {
            "inquiry_intent": None,
            "customer_type": None,
            "industry": None,
            "product_category": None,
            "buying_stage": None,
            "urgency": None,
            "is_icp": None,
            "worth_follow_up": None,
        }
    else:
        base = {
            "inquiry_intent": classification.inquiry_intent,
            "customer_type": classification.customer_type,
            "industry": classification.industry,
            "product_category": classification.product_category,
            "buying_stage": classification.buying_stage,
            "urgency": classification.urgency,
            "is_icp": classification.is_icp,
            "worth_follow_up": bool(classification.worth_follow_up),
        }
    effective = dict(base)
    overridden_keys: list[str] = []
    for rev in sorted(reviews, key=lambda r: (r.created_at, r.id)):
        if isinstance(rev.overridden_fields, dict):
            for k, v in rev.overridden_fields.items():
                effective[k] = v
                if k not in overridden_keys:
                    overridden_keys.append(k)
    return {
        "ai_values": base,
        "effective_values": effective,
        "human_overridden_fields": overridden_keys,
        "has_human_override": bool(overridden_keys),
    }


def classify_inquiry(
    session: Session,
    inquiry: Inquiry,
    *,
    settings: Settings | None = None,
    engine: DecisionEngine | None = None,
) -> Classification:
    """对单条询盘运行决策引擎与 Python 评分，追加写入 classifications 新版本。"""
    cfg = settings or get_settings()
    decision_engine = engine or get_decision_engine(cfg)
    industries, products = load_active_taxonomy_options(session)

    is_free = is_free_email_domain(inquiry.sender_domain)
    if inquiry.contact_id:
        contact = session.get(Contact, inquiry.contact_id)
        if contact is not None:
            is_free = bool(contact.is_free_email)

    ctx = DecisionContext(
        subject=inquiry.subject,
        body_text=inquiry.body_text,
        sender_email=inquiry.sender_email,
        sender_domain=inquiry.sender_domain,
        is_free_email=is_free,
        sender_name=inquiry.sender_name,
        company_name=inquiry.parsed_company_name,
        phone=inquiry.parsed_phone,
        attachments_meta=list(inquiry.attachments_meta or []),
        industry_options=industries,
        product_category_options=products,
    )
    result = decision_engine.classify(ctx)

    scorer = LeadScorer(load_scoring_weights(session))
    spec_flag = has_spec_clues(inquiry.subject, inquiry.body_text)
    ai_score = scorer.score(
        ScoreInput(
            inquiry_intent=result.inquiry_intent.value,
            buying_stage=result.buying_stage.value,
            urgency=result.urgency.value,
            is_icp=result.is_icp.value,
            is_free_email=is_free,
            has_company_name=bool(inquiry.parsed_company_name),
            has_phone=bool(inquiry.parsed_phone),
            has_spec_clues=spec_flag,
        )
    )

    prev_latest = session.execute(
        select(Classification).where(
            Classification.inquiry_id == inquiry.id,
            Classification.is_latest.is_(True),
        )
    ).scalars().all()
    for old in prev_latest:
        old.is_latest = False

    max_version = session.execute(
        select(func.coalesce(func.max(Classification.version), 0)).where(
            Classification.inquiry_id == inquiry.id
        )
    ).scalar_one()

    new_cls = Classification(
        inquiry_id=inquiry.id,
        version=int(max_version) + 1,
        is_latest=True,
        engine_name=result.engine_name,
        model_version=result.model_version,
        inquiry_intent=result.inquiry_intent.value,
        customer_type=result.customer_type.value,
        industry=result.industry,
        product_category=result.product_category,
        buying_stage=result.buying_stage.value,
        urgency=result.urgency.value,
        is_icp=result.is_icp.value,
        worth_follow_up=result.worth_follow_up,
        overall_confidence=result.overall_confidence,
        field_confidences=result.field_confidences,
        reason_codes=result.reason_codes,
        ai_lead_score=ai_score.lead_score,
        ai_priority=ai_score.priority,
        score_breakdown=ai_score.score_breakdown,
        raw_engine_output={
            "is_simulation": result.is_simulation,
            "evaluation_status": result.evaluation_status,
            **result.raw_output,
        },
    )
    session.add(new_cls)
    session.flush()

    existing_reviews = session.execute(
        select(ReviewHistory).where(ReviewHistory.inquiry_id == inquiry.id)
    ).scalars().all()
    if existing_reviews:
        eff = build_effective_decision(new_cls, list(existing_reviews))["effective_values"]
        eff_score = scorer.score(
            ScoreInput(
                inquiry_intent=str(eff.get("inquiry_intent") or new_cls.inquiry_intent),
                buying_stage=str(eff.get("buying_stage") or new_cls.buying_stage),
                urgency=str(eff.get("urgency") or new_cls.urgency),
                is_icp=str(eff.get("is_icp") or new_cls.is_icp),
                is_free_email=is_free,
                has_company_name=bool(eff.get("company_name") or inquiry.parsed_company_name),
                has_phone=bool(inquiry.parsed_phone),
                has_spec_clues=spec_flag,
            )
        )
        inquiry.current_lead_score = eff_score.lead_score
        inquiry.current_priority = eff_score.priority
    else:
        inquiry.current_lead_score = ai_score.lead_score
        inquiry.current_priority = ai_score.priority

    inquiry.processing_status = "classified"
    # 审批只对复核人当时看到的内容有效：已批准的询盘一旦产生新的 AI 分类版本，
    # 必须重新人工复核后才能再次同步（M1）。
    if inquiry.review_status == "approved":
        inquiry.review_status = "pending_review"
    session.flush()
    return new_cls
