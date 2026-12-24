"""Mock 确定性决策后端（Stage 3，零外部调用）。"""

from __future__ import annotations

import re

from app.schemas.classification import (
    BuyingStage,
    ClassificationResult,
    CustomerType,
    DEFAULT_SIMULATION_CONFIDENCE,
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

_SPAM_KW = ("unsubscribe", "seo service", "backlink", "crypto", "casino", "lottery", "guest post", "推广", "代开票")
_RFQ_KW = ("rfq", "quote", "quotation", "pricing", "unit price", "fob", "cif", "报价", "询价", "询盘")
_SAMPLE_KW = ("sample", "prototype", "trial order", "试产", "打样", "样品")
_TECH_KW = ("tolerance", "drawing", "step file", "cad", "spec", "material", "图纸", "公差", "技术参数", "材质")
_PARTNER_KW = ("distributor", "agent", "reseller", "partnership", "代理", "经销", "合作")
_SUPPORT_KW = ("warranty", "repair", "broken", "after-sales", "complaint", "售后", "维修", "故障")
_URGENT_KW = ("urgent", "asap", "immediately", "rush", "today", "this week", "加急", "紧急", "尽快")
_READY_KW = ("po ready", "purchase order", "ready to order", "confirm order", "下单", "正式订单", "立即采购")
_QTY_RE = re.compile(r"\b\d{2,6}\s*(?:pcs|pieces|units|sets|kg|tons|件|套|台)\b", re.IGNORECASE)


class MockDecisionEngine(DecisionEngine):
    engine_name = "mock"
    model_version = "mock-deterministic-v1"

    def classify(self, ctx: DecisionContext) -> ClassificationResult:
        validate_taxonomy_options(ctx.industry_options, kind="industry")
        validate_taxonomy_options(ctx.product_category_options, kind="product_category")
        subject, body, was_truncated = truncate_for_decision(ctx.subject, ctx.body_text)
        combined = f"{subject}\n{body}".lower()
        reason_codes: list[str] = []
        if was_truncated:
            reason_codes.append("TEXT_TRUNCATED_FOR_CONTEXT")
        if ctx.is_free_email:
            reason_codes.append("FREE_EMAIL_DOMAIN")
        else:
            reason_codes.append("BUSINESS_EMAIL_DOMAIN")

        if any(k in combined for k in _SPAM_KW):
            intent = InquiryIntent.SPAM_OR_IRRELEVANT
            reason_codes.append("SPAM_KEYWORD_DETECTED")
        elif any(k in combined for k in _RFQ_KW):
            intent = InquiryIntent.RFQ_QUOTE
            reason_codes.append("RFQ_SIGNAL")
        elif any(k in combined for k in _SAMPLE_KW):
            intent = InquiryIntent.SAMPLE_REQUEST
            reason_codes.append("SAMPLE_SIGNAL")
        elif any(k in combined for k in _TECH_KW):
            intent = InquiryIntent.TECHNICAL_INQUIRY
            reason_codes.append("TECHNICAL_SIGNAL")
        elif any(k in combined for k in _PARTNER_KW):
            intent = InquiryIntent.SUPPLIER_PARTNERSHIP
            reason_codes.append("PARTNERSHIP_SIGNAL")
        elif any(k in combined for k in _SUPPORT_KW):
            intent = InquiryIntent.AFTER_SALES_SUPPORT
            reason_codes.append("SUPPORT_SIGNAL")
        else:
            intent = InquiryIntent.OTHER

        if any(k in combined for k in ("drawing", "step", "cad", "3d", "图纸")):
            reason_codes.append("HAS_DRAWING_MENTION")
        if _QTY_RE.search(combined):
            reason_codes.append("HAS_QUANTITY_MENTION")

        industry_code, ind_conf = match_taxonomy_option(combined, ctx.industry_options, "unknown")
        product_code, prod_conf = match_taxonomy_option(combined, ctx.product_category_options, "unknown")
        industry_code = ensure_allowed_code(industry_code, ctx.industry_options)
        product_code = ensure_allowed_code(product_code, ctx.product_category_options)

        if intent == InquiryIntent.SPAM_OR_IRRELEVANT:
            customer_type = CustomerType.COMPETITOR_OR_VENDOR
        elif any(k in combined for k in ("oem", "manufacturer", "factory", "制造", "主机厂")):
            customer_type = CustomerType.OEM_MANUFACTURER
        elif any(k in combined for k in _PARTNER_KW):
            customer_type = CustomerType.DISTRIBUTOR_OR_TRADER
        elif any(k in combined for k in ("engineer", "engineering", "r&d", "工程师", "研发")):
            customer_type = CustomerType.ENGINEERING_BUYER
        elif not ctx.is_free_email:
            customer_type = CustomerType.OEM_MANUFACTURER
        else:
            customer_type = CustomerType.UNKNOWN

        if intent == InquiryIntent.SPAM_OR_IRRELEVANT:
            buying_stage = BuyingStage.NOT_APPLICABLE
        elif any(k in combined for k in _READY_KW):
            buying_stage = BuyingStage.READY_TO_BUY
        elif intent in {InquiryIntent.RFQ_QUOTE, InquiryIntent.SAMPLE_REQUEST}:
            buying_stage = BuyingStage.QUOTING_RFQ
        elif intent == InquiryIntent.TECHNICAL_INQUIRY:
            buying_stage = BuyingStage.EVALUATING_OPTIONS
        else:
            buying_stage = BuyingStage.EARLY_RESEARCH

        if any(k in combined for k in _URGENT_KW):
            urgency = Urgency.HIGH
            reason_codes.append("URGENT_TIMELINE")
        elif intent in {InquiryIntent.RFQ_QUOTE, InquiryIntent.SAMPLE_REQUEST}:
            urgency = Urgency.MEDIUM
        else:
            urgency = Urgency.LOW

        if intent == InquiryIntent.SPAM_OR_IRRELEVANT:
            is_icp = IsIcp.NO
            worth_follow_up = False
        elif product_code not in {"unknown", "other"} or industry_code not in {"unknown", "other"}:
            is_icp = IsIcp.YES
            worth_follow_up = True
        elif intent in {InquiryIntent.RFQ_QUOTE, InquiryIntent.SAMPLE_REQUEST, InquiryIntent.TECHNICAL_INQUIRY}:
            is_icp = IsIcp.YES if not ctx.is_free_email else IsIcp.UNKNOWN
            worth_follow_up = True
        else:
            is_icp = IsIcp.UNKNOWN
            worth_follow_up = False

        field_confidences = {
            "inquiry_intent": DEFAULT_SIMULATION_CONFIDENCE,
            "customer_type": 0.78,
            "industry": ind_conf,
            "product_category": prod_conf,
            "buying_stage": 0.80,
            "urgency": 0.82,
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
                "mode": "mock_simulation",
                "note": "Simulation confidence only; not evaluated on real labeled RFQs.",
                "was_truncated": was_truncated,
            },
        )
