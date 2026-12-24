"""本地 Jev v0.1 适配后端（Stage 3，复用同仓库 jev.engine）。"""

from __future__ import annotations

from app.schemas.classification import (
    BuyingStage,
    ClassificationResult,
    CustomerType,
    InquiryIntent,
    IsIcp,
    Urgency,
)
from app.services.decision.base import (
    DecisionContext,
    DecisionEngine,
    ensure_allowed_code,
    match_taxonomy_option,
    truncate_for_decision,
    validate_taxonomy_options,
)
from jev.engine import JevEngine

_JEV_TYPE_TO_INTENT: dict[str, InquiryIntent] = {
    "rfq_quote": InquiryIntent.RFQ_QUOTE,
    "technical_question": InquiryIntent.TECHNICAL_INQUIRY,
    "partnership_or_vendor_pitch": InquiryIntent.SUPPLIER_PARTNERSHIP,
    "support": InquiryIntent.AFTER_SALES_SUPPORT,
    "spam": InquiryIntent.SPAM_OR_IRRELEVANT,
    "other": InquiryIntent.OTHER,
}

_JEV_URGENCY_MAP: dict[str, Urgency] = {
    "high": Urgency.HIGH,
    "medium": Urgency.MEDIUM,
    "low": Urgency.LOW,
}

_JEV_ICP_MAP: dict[str, IsIcp] = {
    "yes": IsIcp.YES,
    "no": IsIcp.NO,
    "unknown": IsIcp.UNKNOWN,
}


class LocalJevV01Adapter(DecisionEngine):
    """复用当前仓库的 JevEngine(backend="heuristic") 并叠加动态类目关键词映射。"""

    engine_name = "local_jev_v01"
    model_version = "heuristic-v0.1"

    def __init__(self) -> None:
        self._jev = JevEngine(backend="heuristic")

    def classify(self, ctx: DecisionContext) -> ClassificationResult:
        validate_taxonomy_options(ctx.industry_options, kind="industry")
        validate_taxonomy_options(ctx.product_category_options, kind="product_category")
        subject, body, was_truncated = truncate_for_decision(ctx.subject, ctx.body_text)

        jev_envelope = self._jev.decide(
            "inquiry_triage",
            {
                "subject": subject,
                "body": body,
                "sender_email": ctx.sender_email,
                "company": ctx.company_name or "",
            },
        )
        decision = jev_envelope.get("decision", {})
        jev_conf = float(jev_envelope.get("confidence", 0.7))
        reason_codes = list(jev_envelope.get("reason_codes", []))
        if was_truncated:
            reason_codes.append("TEXT_TRUNCATED_FOR_CONTEXT")

        combined = f"{subject}\n{body}".lower()
        intent = _JEV_TYPE_TO_INTENT.get(decision.get("inquiry_type", "other"), InquiryIntent.OTHER)
        if intent == InquiryIntent.OTHER and any(k in combined for k in ("sample", "prototype", "打样", "样品")):
            intent = InquiryIntent.SAMPLE_REQUEST

        urgency = _JEV_URGENCY_MAP.get(decision.get("urgency", "low"), Urgency.LOW)
        is_icp = _JEV_ICP_MAP.get(decision.get("is_icp", "unknown"), IsIcp.UNKNOWN)
        worth_follow_up = bool(decision.get("worth_follow_up", False))
        intent_level = decision.get("intent_level", "low")

        industry_code, ind_conf = match_taxonomy_option(combined, ctx.industry_options, "unknown")
        product_code, prod_conf = match_taxonomy_option(combined, ctx.product_category_options, "unknown")
        industry_code = ensure_allowed_code(industry_code, ctx.industry_options)
        product_code = ensure_allowed_code(product_code, ctx.product_category_options)

        if intent == InquiryIntent.SPAM_OR_IRRELEVANT:
            buying_stage = BuyingStage.NOT_APPLICABLE
            customer_type = CustomerType.COMPETITOR_OR_VENDOR
        else:
            if intent_level == "high" and urgency == Urgency.HIGH:
                buying_stage = BuyingStage.READY_TO_BUY
            elif intent in {InquiryIntent.RFQ_QUOTE, InquiryIntent.SAMPLE_REQUEST} or intent_level == "high":
                buying_stage = BuyingStage.QUOTING_RFQ
            elif intent == InquiryIntent.TECHNICAL_INQUIRY or intent_level == "medium":
                buying_stage = BuyingStage.EVALUATING_OPTIONS
            else:
                buying_stage = BuyingStage.EARLY_RESEARCH

            if intent == InquiryIntent.SUPPLIER_PARTNERSHIP:
                customer_type = CustomerType.DISTRIBUTOR_OR_TRADER
            elif any(k in combined for k in ("engineer", "drawing", "tolerance", "图纸", "工程师")):
                customer_type = CustomerType.ENGINEERING_BUYER
            elif not ctx.is_free_email:
                customer_type = CustomerType.OEM_MANUFACTURER
            else:
                customer_type = CustomerType.UNKNOWN

        field_confidences = {
            "inquiry_intent": round(jev_conf, 4),
            "customer_type": round(max(0.5, jev_conf - 0.08), 4),
            "industry": ind_conf,
            "product_category": prod_conf,
            "buying_stage": round(max(0.5, jev_conf - 0.05), 4),
            "urgency": round(jev_conf, 4),
        }
        overall = round(sum(field_confidences.values()) / len(field_confidences), 4)

        return ClassificationResult(
            inquiry_intent=intent,
            customer_type=customer_type,
            industry=industry_code,
            product_category=product_code,
            buying_stage=buying_stage,
            urgency=urgency,
            is_icp=is_icp,
            worth_follow_up=worth_follow_up,
            field_confidences=field_confidences,
            overall_confidence=overall,
            reason_codes=reason_codes,
            engine_name=self.engine_name,
            model_version=self.model_version,
            is_simulation=True,
            evaluation_status="unevaluated",
            raw_output={
                "jev_envelope": jev_envelope,
                "was_truncated": was_truncated,
            },
        )
