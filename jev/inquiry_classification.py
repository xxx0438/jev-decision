"""InquiryOS classification dimensions for industrial inquiries (English + Chinese).

This module maps one inquiry (email and/or CRM record, the same input as
``inquiry_triage``) onto the InquiryOS dimensions:

- inquiry_type, customer_type, industry, product_category, buying_stage
- purchase_intent_score (1-5), urgency_score (1-5), is_spam

It is deterministic offline keyword logic built on the existing ``inquiry_triage``
signals. It does not call any external API, and it never invents missing RFQ facts:
fields that the text does not support are returned as ``unknown``.

The offline rules have not been evaluated against a labeled dataset.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from .backends.heuristic import (
    HeuristicBackend,
    _contains_any_words,
    _find_keyword_spans,
    _flatten_text,
    _has_rfq_signal,
    _has_unnegated_urgent_signal,
    _normalize_inquiry_payload,
)
from .categories import (
    INDUSTRIES,
    INDUSTRY_KEYWORDS,
    PRODUCT_CATEGORIES,
    PRODUCT_KEYWORDS,
    KeywordTable,
    asks_for_parts,
    best_label,
    keyword_hits,
    requested_text,
)

INQUIRY_TYPES = (
    "rfq", "product_inquiry", "quote_follow_up", "order_status", "delivery_inquiry",
    "technical_support", "partnership", "marketing", "spam", "other", "unknown",
)
CUSTOMER_TYPES = (
    "manufacturer", "distributor", "trading_company", "end_user", "procurement_agent",
    "service_provider", "other", "unknown",
)
BUYING_STAGES = (
    "early_research", "comparing_suppliers", "requesting_quotation", "negotiation",
    "ready_to_order", "existing_order", "after_sales", "unknown",
)

QUOTE_FOLLOW_UP = (
    "following up on the quotation", "following up on your quotation", "follow up on the quote",
    "following up on the quote", "following up on your quote", "any update on the quotation",
    "any update on the quote", "update on our quotation", "status of our quotation",
    "status of the quote", "quotation you sent", "quote you sent", "quoted price",
    "received your quotation", "received your quote", "following up on",
    "跟进报价", "报价跟进", "报价有更新", "报价进展", "之前的报价", "上次的报价",
)
ORDER_STATUS = (
    "order status", "status of our order", "status of my order", "status of the order",
    "order confirmation", "purchase order status", "po status", "when will it ship",
    "has our order shipped", "订单状态", "订单进度", "订单现在", "什么时候发货", "何时发货",
)
DELIVERY = (
    "delivery date", "delivery time", "delivery schedule", "when will the", "delivered to",
    "tracking number", "shipment", "shipping status", "delivery status", "estimated delivery",
    "物流", "发货了吗", "到货", "交货日期", "交付日期", "快递单号", "运单号",
)
PRODUCT_INQUIRY = (
    "do you sell", "do you supply", "do you offer", "do you manufacture", "do you have",
    "what models", "which models", "product catalog", "catalogue", "catalog", "brochure",
    "product information", "more information about", "specifications of", "datasheet",
    "interested in your", "是否有", "有没有", "产品目录", "产品资料", "了解一下", "介绍一下",
    "想了解", "型号",
)
TECHNICAL = (
    "technical support", "troubleshoot", "not working", "broken", "fault", "error code",
    "installation", "manual", "does it support", "compatible", "compatibility", "tolerance",
    "drawing", "specification", "技术支持", "故障", "安装", "说明书", "是否支持", "兼容", "图纸", "参数",
)
AFTER_SALES = (
    "warranty", "broken", "defect", "damaged", "replacement", "repair", "not working",
    "complaint", "refund", "售后", "保修", "故障", "损坏", "维修", "投诉", "退款",
)
PARTNERSHIP = (
    "partnership", "partner with", "distributor for", "become your distributor",
    "become your agent", "distribution agreement", "cooperation", "cooperate", "joint venture",
    "代理合作", "合作", "成为贵司", "经销合作", "代理商",
)
MARKETING = (
    "seo", "seo agency", "backlinks", "guest post", "marketing agency", "lead generation",
    "boost your website", "advertising", "sponsor", "promotion services", "cold email",
    "推广", "营销服务", "代运营", "搜索引擎优化", "外链", "广告投放",
)

CUSTOMER_TYPE_KEYWORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("procurement_agent", ("sourcing agent", "procurement agent", "purchasing agent", "buying office", "采购代理", "代采")),
    ("trading_company", ("trading company", "trading co", "import and export", "import & export", "importer", "贸易公司", "进出口", "外贸公司")),
    ("distributor", ("distributor", "dealer", "reseller", "wholesaler", "经销商", "分销商")),
    ("service_provider", ("service provider", "maintenance company", "repair service", "marketing agency", "seo agency", "服务商", "维修公司")),
    ("manufacturer", ("manufacturer", "factory", "we manufacture", "oem", "manufacturing company", "制造商", "生产厂家", "工厂", "制造企业")),
    ("end_user", ("end user", "end-user", "for our own use", "our workshop", "our plant", "our factory uses", "终端用户", "自用", "我们车间", "我们工厂使用")),
)

# "Please quote 50 pumps, delivery date 1 May, warranty 2 years" asks for a quote. Without this, the
# delivery date or the warranty would decide the inquiry type.
_QUOTE_REQUEST_RE = re.compile(
    r"\brfq\b|\brequest(?:ing)? (?:for )?(?:an? |your )?(?:quote|quotation|price)\b"
    r"|\b(?:please|pls|kindly|could you|can you|would you|we would like to)\s+(?:\w+\s+){0,3}?quot(?:e|ation)\b"
    r"|\bquote (?:us|me)\b|\b(?:need|want|require|looking for|send|give|provide)\s+(?:\w+\s+){0,4}?(?:quote|quotation|pricing)\b"
    r"|询价|请.{0,8}报价|求报价|报价并|报个价|报一下价"
)

STAGE_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "ready_to_order": (
        "ready to order", "ready to place", "place the order", "place an order", "accept your quotation",
        "we accept", "proforma invoice", "pro forma invoice", "send the pi", "purchase order attached",
        "下单", "准备订购", "接受报价", "形式发票", "attached our purchase order",
    "please find attached our po", "our purchase order",
) + (
    "附上采购订单", "附上订单", "随附采购订单",
    ),
    "negotiation": (
        "discount", "best price", "better price", "negotiate", "negotiation", "lower the price",
        "price is too high", "target price", "counter offer", "counteroffer", "payment terms",
        "折扣", "优惠", "便宜一点", "价格太高", "目标价", "议价", "还价", "付款条件",
    ),
    "comparing_suppliers": (
        "comparing suppliers", "compare suppliers", "comparing quotes", "other suppliers",
        "several suppliers", "shortlist", "comparing", "对比", "比较供应商", "多家供应商", "比价",
    ),
    "early_research": (
        "early stage", "just researching", "researching", "preliminary", "for future", "budget planning",
        "general information", "初步了解", "前期了解", "以后可能", "先了解",
    ),
}


def find_categories(text: str, table: KeywordTable) -> Dict[str, List[str]]:
    """Keywords of lower-case ``text`` per category."""
    return keyword_hits(table, lambda keyword: _find_keyword_spans(text, (keyword,)))


def match_product_category(subject: str, message: str, everything: str) -> str:
    """What the buyer asks for. Its application and the CRM fields only count if nothing else matches."""
    in_subject = find_categories(requested_text(subject), PRODUCT_KEYWORDS)
    if asks_for_parts(message):
        return "spare_parts"
    for text in (requested_text(message), message, everything):
        label = best_label(PRODUCT_KEYWORDS, find_categories(text, PRODUCT_KEYWORDS), preferred=in_subject)
        if label != "unknown":
            return label
    return "unknown"


def _contains_phrase(text: str, phrases: Tuple[str, ...]) -> bool:
    return _contains_any_words(text, phrases)


def classify_inquiry(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return the InquiryOS dimension values for one inquiry payload."""
    triage = HeuristicBackend()._decide_inquiry_triage(payload).decision
    email, crm = _normalize_inquiry_payload(payload)
    email_text = _flatten_text([email.get("subject", ""), email.get("body", "")]).lower()
    notes_text = _flatten_text(crm.get("notes", "")).lower()
    crm_text = _flatten_text(
        [crm.get("company", ""), crm.get("industry", ""), crm.get("stage", ""), notes_text, crm.get("website", "")]
    ).lower()
    signal_text = f"{email_text} {notes_text}".strip()
    combined = f"{email_text} {crm_text}".strip()
    stage_text = str(crm.get("stage", "")).lower()

    base_type = triage["inquiry_type"]
    auto_or_bounce = triage["next_branch"] == "human_review" and base_type == "other" and not triage["worth_follow_up"] and (
        triage["intent_level"] in ("none", "low")
    ) and _looks_auto_or_bounce(email)
    asks_for_quote = base_type == "rfq_quote" and bool(_QUOTE_REQUEST_RE.search(signal_text))

    # ---- inquiry_type ----
    if not combined:
        inquiry_type = "unknown"
    elif auto_or_bounce:
        inquiry_type = "other"
    elif base_type == "spam":
        inquiry_type = "spam"
    elif _contains_phrase(signal_text, MARKETING) and not _has_rfq_signal(signal_text):
        inquiry_type = "marketing"
    elif base_type == "partnership_or_vendor_pitch" or (
        _contains_phrase(signal_text, PARTNERSHIP) and not _has_rfq_signal(signal_text)
    ):
        inquiry_type = "partnership"
    elif _contains_phrase(signal_text, QUOTE_FOLLOW_UP):
        inquiry_type = "quote_follow_up"
    elif _contains_phrase(signal_text, ORDER_STATUS):
        inquiry_type = "order_status"
    elif asks_for_quote:
        inquiry_type = "rfq"
    elif _contains_phrase(signal_text, DELIVERY) and not _contains_phrase(signal_text, AFTER_SALES):
        inquiry_type = "delivery_inquiry"
    elif base_type == "support" or _contains_phrase(signal_text, AFTER_SALES):
        inquiry_type = "technical_support"
    elif base_type == "rfq_quote":
        inquiry_type = "rfq"
    elif base_type == "technical_question" or _contains_phrase(signal_text, TECHNICAL):
        inquiry_type = "technical_support" if _contains_phrase(signal_text, ("technical support", "技术支持", "troubleshoot")) else "product_inquiry"
    elif _contains_phrase(signal_text, PRODUCT_INQUIRY):
        inquiry_type = "product_inquiry"
    elif _contains_phrase(signal_text, ("want to know if", "would like to know", "just want to know", "只想了解", "想知道")):
        inquiry_type = "product_inquiry"
    elif base_type == "other":
        inquiry_type = "other"
    else:
        inquiry_type = "unknown"

    is_spam = inquiry_type == "spam"

    # ---- customer_type: prefer self-description in the message/notes, then CRM fields ----
    customer_type = "unknown"
    for label, kws in CUSTOMER_TYPE_KEYWORDS:
        if _contains_phrase(signal_text, kws):
            customer_type = label
            break
    if customer_type == "unknown":
        for label, kws in CUSTOMER_TYPE_KEYWORDS:
            if _contains_phrase(crm_text, kws):
                customer_type = label
                break
    if inquiry_type == "marketing" and customer_type == "unknown":
        customer_type = "service_provider"

    industry = best_label(INDUSTRY_KEYWORDS, find_categories(combined, INDUSTRY_KEYWORDS))
    if industry == "unknown" and triage["is_icp"] == "no":
        industry = "other"
    product_category = match_product_category(_flatten_text(email.get("subject", "")).lower(), signal_text, combined)

    # ---- buying_stage ----
    if is_spam or inquiry_type in ("marketing",) or auto_or_bounce:
        buying_stage = "unknown"
    elif inquiry_type in ("technical_support",) and _contains_phrase(signal_text, AFTER_SALES):
        buying_stage = "after_sales"
    elif inquiry_type in ("order_status", "delivery_inquiry") or any(
        k in stage_text for k in ("customer", "closed won", "won")
    ) and inquiry_type not in ("rfq", "quote_follow_up"):
        buying_stage = "existing_order"
    elif _contains_phrase(signal_text, STAGE_KEYWORDS["ready_to_order"]):
        buying_stage = "ready_to_order"
    elif _contains_phrase(signal_text, STAGE_KEYWORDS["negotiation"]) or "negotiation" in stage_text:
        buying_stage = "negotiation"
    elif _contains_phrase(signal_text, STAGE_KEYWORDS["comparing_suppliers"]):
        buying_stage = "comparing_suppliers"
    elif inquiry_type in ("rfq", "quote_follow_up"):
        buying_stage = "requesting_quotation"
    elif _contains_phrase(signal_text, STAGE_KEYWORDS["early_research"]) or inquiry_type == "product_inquiry":
        buying_stage = "early_research"
    elif inquiry_type == "technical_support":
        buying_stage = "after_sales"
    else:
        buying_stage = "unknown"

    # ---- purchase_intent_score 1-5 (rule score, not a probability) ----
    if is_spam or auto_or_bounce:
        intent = 1
    elif inquiry_type == "marketing":
        intent = 1
    elif inquiry_type == "partnership":
        intent = 2
    elif buying_stage == "ready_to_order":
        intent = 5
    elif inquiry_type in ("rfq", "quote_follow_up"):
        intent = 4 if (buying_stage == "negotiation" or triage["intent_level"] == "high") else 3
    elif inquiry_type == "product_inquiry":
        intent = 3 if buying_stage == "comparing_suppliers" else 2
    elif inquiry_type in ("order_status", "delivery_inquiry", "technical_support"):
        intent = 2
    else:
        intent = 2 if triage["is_icp"] == "yes" else 1
    if any(k in stage_text for k in ("closed lost", "closed-lost", "unsubscribed", "do not contact", "已退订")):
        intent = min(intent, 1)

    # ---- urgency_score 1-5 (rule score, not a probability) ----
    urgent = _has_unnegated_urgent_signal(combined)
    line_down = _contains_phrase(combined, ("line down", "production stop", "production stopped", "停线", "停产"))
    if is_spam or auto_or_bounce:
        urgency = 1
    elif urgent and line_down:
        urgency = 5
    elif urgent:
        urgency = 4
    elif triage["urgency"] == "medium" or inquiry_type in ("order_status", "delivery_inquiry", "technical_support"):
        urgency = 3
    elif inquiry_type in ("marketing", "partnership"):
        urgency = 1
    else:
        urgency = 2

    return {
        "inquiry_type": inquiry_type,
        "customer_type": customer_type,
        "industry": industry,
        "product_category": product_category,
        "buying_stage": buying_stage,
        "purchase_intent_score": int(intent),
        "urgency_score": int(urgency),
        "is_spam": bool(is_spam),
        "probabilities_available": False,
        "triage_inquiry_type": base_type,
        "triage_next_branch": triage["next_branch"],
        "triage_priority": triage["priority"],
    }


def _looks_auto_or_bounce(email: Dict[str, Any]) -> bool:
    from .backends.heuristic import AUTO_REPLY_OR_BOUNCE_SENDERS, AUTO_REPLY_OR_BOUNCE_SUBJECTS

    subject = _flatten_text(email.get("subject", "")).lower().strip()
    sender = _flatten_text(email.get("sender", "")).lower()
    return any(k in subject for k in AUTO_REPLY_OR_BOUNCE_SUBJECTS) or any(
        k in sender for k in AUTO_REPLY_OR_BOUNCE_SENDERS
    )


def classification_reason_codes(decision: Dict[str, Any]) -> List[str]:
    reasons = ["INQUIRYOS_RULE_CLASSIFICATION", "PROBABILITIES_UNAVAILABLE"]
    if decision["is_spam"]:
        reasons.append("SPAM_SIGNAL_DETECTED")
    for field in ("customer_type", "industry", "product_category", "buying_stage"):
        if decision[field] == "unknown":
            reasons.append("INQUIRYOS_DIMENSION_UNKNOWN")
            break
    return reasons
