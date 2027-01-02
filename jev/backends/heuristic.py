"""Deterministic offline heuristic backend for Jev (no API keys required)."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, List, Set, Tuple

from ..models import BackendName, EngineMode, ReasonCode
from .base import BackendResult, DecisionBackend

# MachineryAEO ICP keywords mapped to segments (English + Chinese)
ICP_SEGMENT_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "heavy_equipment": (
        "excavator",
        "skid steer",
        "wheel loader",
        "bulldozer",
        "forklift",
        "dump truck",
        "concrete pump",
        "road roller",
        "crane",
        "heavy equipment",
        "construction machinery",
        "mining machinery",
        "earthmoving",
        "挖掘机",
        "装载机",
        "工程机械",
        "重型设备",
        "叉车",
        "压路机",
        "起重机",
        "滑移装载机",
        "翻斗车",
    ),
    "industrial_machinery": (
        "industrial machinery",
        "packaging machine",
        "hydraulic press",
        "laser cutting machine",
        "industrial automation",
        "compressor",
        "extruder",
        "machinery manufacturer",
        "工业机械",
        "机械制造",
        "液压机",
        "激光切割机",
        "包装机械",
        "机械设备",
        "小型机械制造",
    ),
    "cnc_machining": (
        "cnc",
        "5-axis",
        "3-axis",
        "milling",
        "turning",
        "lathe",
        "machining center",
        "数控",
        "机加工",
        "cnc加工",
        "车铣复合",
        "五轴",
    ),
    "precision_parts": (
        "precision parts",
        "precision component",
        "machined parts",
        "tight tolerance",
        "aerospace parts",
        "gearbox",
        "bearing",
        "shaft",
        "valve body",
        "精密零件",
        "精密加工",
        "精密配件",
        "公差",
        "零部件",
    ),
    "injection_molding": (
        "injection molding",
        "injection mold",
        "plastic mold",
        "die casting",
        "mold maker",
        "注塑",
        "模具",
        "压铸",
        "塑胶模具",
    ),
    "sheet_metal": (
        "sheet metal",
        "stamping",
        "metal fabrication",
        "laser cutting",
        "bending",
        "welding fabrication",
        "钣金",
        "冲压",
        "金属加工",
        "折弯",
    ),
}

EXPORT_SUPPLIER_KEYWORDS = (
    "export",
    "exporter",
    "manufacturer",
    "factory",
    "oem",
    "odm",
    "supplier",
    "overseas",
    "b2b",
    "iso 9001",
    "iso9001",
    "ce certified",
    "出口",
    "工厂",
    "制造商",
    "供应商",
    "外贸",
    "代工",
)

NON_ICP_KEYWORDS = (
    "restaurant",
    "bakery",
    "cosmetics",
    "skincare",
    "fashion",
    "clothing boutique",
    "pet grooming",
    "real estate agent",
    "crypto",
    "nft",
    "forex",
    "casino",
    "wedding photography",
    "餐饮",
    "美容",
    "服装零售",
    "宠物店",
    "房地产中介",
    "加密货币",
)

RFQ_KEYWORDS = (
    "rfq",
    "request for quote",
    "quotation",
    "quote",
    "pricing",
    "price list",
    "moq",
    "lead time",
    "fob",
    "cif",
    "ddp",
    "purchase order",
    "qty",
    "quantity",
    "units",
    "pcs",
    "报价",
    "询价",
    "采购",
    "起订量",
    "交期",
    "预算",
    "单价",
    "方案报价",
)

# "We want to buy 3 excavators" asks for a price without a quote word. The second part holds quote
# words in the other languages that Jev can write questions in.
PURCHASE_KEYWORDS = (
    "want to buy", "like to buy", "looking to buy", "interested in buying", "want to purchase",
    "like to purchase", "looking to purchase", "interested in purchasing", "request for price",
    "求购", "想购买", "想采购", "想买",
    "cotización", "cotizacion", "presupuesto", "solicitud de precio",
    "cotação", "cotacao", "orçamento", "orcamento",
    "demande de devis", "un devis", "votre devis", "devis pour", "demande de prix", "offre de prix",
    "preisanfrage", "angebotsanfrage", "ein angebot", "ihr angebot", "angebot für", "angebot fuer",
    "коммерческое предложение", "запрос цены", "запрос цен", "выслать цену", "расчет стоимости", "расчёт стоимости",
)
RFQ_KEYWORDS = RFQ_KEYWORDS + PURCHASE_KEYWORDS

TECHNICAL_KEYWORDS = (
    "tolerance",
    "cad",
    "step file",
    "stp",
    "dwg",
    "dxf",
    "drawing",
    "material grade",
    "hardness",
    "surface finish",
    "spec",
    "specification",
    "datasheet",
    "compatibility",
    "图纸",
    "规格",
    "材质",
    "参数",
    "技术问题",
    "表面处理",
)

SUPPORT_KEYWORDS = (
    "broken",
    "defect",
    "warranty",
    "replacement",
    "damaged",
    "not working",
    "invoice error",
    "tracking number",
    "shipment delayed",
    "support",
    "troubleshoot",
    "售后",
    "故障",
    "保修",
    "投诉",
    "延误",
    "损坏",
    "退款",
)

VENDOR_PITCH_KEYWORDS = (
    "partnership",
    "seo agency",
    "backlinks",
    "guest post",
    "we offer",
    "our services",
    "boost your website",
    "lead generation agency",
    "cold email",
    "marketing agency",
    "sponsor",
    "推广合作",
    "代理合作",
    "外包服务",
    "代运营",
    "互换友链",
)

SPAM_KEYWORDS = (
    "lottery",
    "free money",
    "wire transfer urgently",
    "click here to claim",
    "100% guaranteed profit",
    "viagra",
    "casino bonus",
    "unsubscribe",
    "bulk mailing",
    "guaranteed #1 google ranking",
    "免费领取",
    "日赚",
    "中奖",
    "刷单",
)

URGENT_KEYWORDS = (
    "urgent",
    "asap",
    "immediately",
    "today",
    "within 24 hours",
    "deadline",
    "line down",
    "production stop",
    "rush order",
    "expedite",
    "紧急",
    "加急",
    "今天内",
    "马上",
    "停线",
    "截止",
)

DRAWING_EXTENSIONS = (".step", ".stp", ".igs", ".iges", ".dwg", ".dxf", ".pdf", ".xlsx", ".xls")


# Quantity-like "units" ("500 units", "20 units") is an RFQ signal; a bare "units"
# ("our units in Germany", "business units") is not.
_QUANTITY_BEFORE_UNITS = re.compile(
    r"(?:\d[\d,.]*|\b(?:one|two|three|four|five|six|ten|twenty|fifty|hundred|thousand|several|multiple|few)\b)"
    r"\s+(?:[a-z-]+\s+){0,3}$"
)

# Bounce notices and auto-replies are not inquiries, even when their subject quotes the
# original email (e.g. "Undeliverable: RFQ for CNC").
AUTO_REPLY_OR_BOUNCE_SUBJECTS = (
    "undeliverable",
    "delivery status notification",
    "mail delivery failed",
    "mail delivery failure",
    "delivery failure",
    "returned mail",
    "failure notice",
    "automatic reply",
    "auto reply",
    "auto-reply",
    "autoreply",
    "out of office",
    "out of the office",
    "退信",
    "无法投递",
    "自动回复",
    "自动答复",
)
AUTO_REPLY_OR_BOUNCE_SENDERS = ("mailer-daemon", "postmaster@")

# CRM lifecycle stages where proactive sales follow-up is not appropriate.
CRM_CLOSED_OR_OPTED_OUT_STAGES = (
    "closed lost",
    "closed-lost",
    "closed_lost",
    "closedlost",
    "unsubscribed",
    "opted out",
    "opt-out",
    "opted-out",
    "do not contact",
    "已流失",
    "丢单",
    "已退订",
    "取消订阅",
)


def _units_is_quantity(text: str, start: int) -> bool:
    return bool(_QUANTITY_BEFORE_UNITS.search(text[max(0, start - 40):start]))


def _has_rfq_signal(text: str) -> bool:
    """RFQ keyword match that ignores negated mentions and non-quantity 'units'."""
    for kw in RFQ_KEYWORDS:
        for m in _keyword_pattern(kw).finditer(text):
            start = m.start()
            if kw == "units" and not _units_is_quantity(text, start):
                continue
            prefix = text[max(0, start - 32):start]
            if _EN_NEGATION_BEFORE.search(prefix):
                continue
            stripped = prefix.rstrip()
            if any(stripped.endswith(neg) for neg in _ZH_NEGATION_BEFORE) or _ZH_NEGATION_NEAR.search(stripped):
                continue
            return True
    return False


def _has_strong_rfq_signal(text: str) -> bool:
    strong = (
        "rfq", "request for quote", "request for quotation", "quotation", "quote",
        "pricing", "price list", "purchase order", "报价", "询价", "方案报价",
    ) + PURCHASE_KEYWORDS
    for kw in strong:
        for m in _keyword_pattern(kw).finditer(text):
            prefix = text[max(0, m.start() - 32):m.start()]
            if _EN_NEGATION_BEFORE.search(prefix):
                continue
            stripped = prefix.rstrip()
            if any(stripped.endswith(neg) for neg in _ZH_NEGATION_BEFORE) or _ZH_NEGATION_NEAR.search(stripped):
                continue
            return True
    return False


def _has_support_signal(text: str) -> bool:
    """Support keyword match. 'support' as a verb ("does it support titanium") is not a support issue."""
    for kw in SUPPORT_KEYWORDS:
        for m in _keyword_pattern(kw).finditer(text):
            if kw == "support":
                before = text[max(0, m.start() - 24):m.start()]
                if re.search(
                    r"\b(?:it|they|this|that|which|machine|machines|does|do|can|will|would|to|also|not)\s+$",
                    before,
                ):
                    continue
                if m.group(0).lower() in ("supports", "supported", "supporting"):
                    continue
            return True
    return False


def _flatten_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return " ".join(_flatten_text(v) for v in value)
    if isinstance(value, dict):
        return " ".join(_flatten_text(v) for v in value.values())
    return str(value)


def _contains_any(text: str, keywords: Tuple[str, ...]) -> bool:
    return any(kw in text for kw in keywords)


def _detect_icp(text_lower: str) -> Tuple[str, str, bool]:
    """Return (is_icp, icp_segment, has_export_signal)."""
    if _contains_any(text_lower, NON_ICP_KEYWORDS):
        # Only mark non_icp if no ICP segment matched
        for segment, kws in ICP_SEGMENT_KEYWORDS.items():
            if _contains_any(text_lower, kws):
                return "yes", segment, _contains_any(text_lower, EXPORT_SUPPLIER_KEYWORDS)
        return "no", "non_icp", False

    best_segment = "unknown"
    best_hits = 0
    for segment, kws in ICP_SEGMENT_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in text_lower)
        if hits > best_hits:
            best_hits = hits
            best_segment = segment

    has_export = _contains_any(text_lower, EXPORT_SUPPLIER_KEYWORDS)
    if best_hits > 0:
        return "yes", best_segment, has_export

    # General manufacturing hint without specific segment
    if any(w in text_lower for w in ("manufacturing", "machinery", "equipment", "工厂", "制造", "机械")):
        return "yes", "industrial_machinery", has_export

    if not text_lower.strip() or all(
        w in text_lower for w in ("待确认",)
    ):
        return "unknown", "unknown", has_export

    return "unknown", "unknown", has_export


def _is_ascii_keyword(keyword: str) -> bool:
    return all(ord(ch) < 128 for ch in keyword)


@lru_cache(maxsize=4096)
def _keyword_pattern(keyword: str) -> "re.Pattern[str]":
    """English keywords match whole words (plus a short inflection such as plural 's').

    Plain substring matching made 'specific' look like the RFQ term 'cif', and
    'respect' / 'inspection' look like the technical term 'spec'. Chinese keywords
    have no word boundaries, so they keep substring matching.
    """
    if not _is_ascii_keyword(keyword):
        return re.compile(re.escape(keyword))
    return re.compile(
        r"(?<![a-z0-9])" + re.escape(keyword) + r"(?:s|es|d|ed|ing|ly)?(?![a-z0-9])"
    )


def _find_keyword_spans(text: str, keywords: Tuple[str, ...]) -> List[Tuple[int, int]]:
    spans: List[Tuple[int, int]] = []
    for kw in keywords:
        if kw in text:  # much faster than the pattern, and most keywords are absent
            spans.extend((m.start(), m.end()) for m in _keyword_pattern(kw).finditer(text))
    return spans


def _contains_any_words(text: str, keywords: Tuple[str, ...]) -> bool:
    return any(kw in text and _keyword_pattern(kw).search(text) for kw in keywords)


# Negation right before an urgency keyword, e.g. "not urgent", "no strict deadline", "不紧急".
_EN_NEGATION_BEFORE = re.compile(
    r"(?:\b(?:not|no|never|without|hardly|nothing)\b|n't)(?:\s+[a-z]+){0,2}\s*$",
    re.IGNORECASE,
)
_ZH_NEGATION_BEFORE = ("不", "无", "没", "非", "勿", "无需", "不用", "不必", "暂不")
# Chinese negation can be separated from the keyword by a verb, e.g. "不需要报价", "无需提供报价".
_ZH_NEGATION_NEAR = re.compile(r"(?:不需要|不用|无需|不必|暂不|不想要|不要求)(?:提供|给|要|发|出)?\s*$")


# Bare "today" is often just a date reference ("thanks for your reply today",
# "today's call"). In inquiry_triage it counts as urgency only in deadline phrases.
_TODAY_DEADLINE_BEFORE = re.compile(
    r"\b(?:by|before|until|till|need(?:ed|s)?|require[sd]?|deliver(?:ed|y)?|ship(?:ped|ping)?|"
    r"dispatch(?:ed)?|send|finish(?:ed)?|complete[d]?|ready|due)\b(?:\s+[a-z0-9'-]+){0,4}\s+$",
    re.IGNORECASE,
)
_TODAY_DEADLINE_AFTER = re.compile(
    r"^\s*(?:itself\s+)?(?:if possible|please|delivery|shipment|dispatch)\b",
    re.IGNORECASE,
)


def _today_is_deadline(text: str, start: int, end: int) -> bool:
    if text[end:end + 2] in ("'s", "’s"):
        return False
    before = text[max(0, start - 60):start]
    # Only look within the same clause.
    before = re.split(r"[.;!?,\n]", before)[-1]
    if _TODAY_DEADLINE_BEFORE.search(before):
        return True
    return bool(_TODAY_DEADLINE_AFTER.search(text[end:end + 24]))


def _has_unnegated_urgent_signal(text: str) -> bool:
    """True if an urgency keyword appears without a negation directly before it."""
    for kw in URGENT_KEYWORDS:
        for m in _keyword_pattern(kw).finditer(text):
            start, end = m.start(), m.end()
            if kw == "today" and not _today_is_deadline(text, start, end):
                continue
            prefix = text[max(0, start - 32):start]
            if _EN_NEGATION_BEFORE.search(prefix):
                continue
            stripped = prefix.rstrip()
            if any(stripped.endswith(neg) for neg in _ZH_NEGATION_BEFORE) or _ZH_NEGATION_NEAR.search(stripped):
                continue
            return True
    return False


def _detect_icp_words(text_lower: str) -> Tuple[str, str, bool]:
    """Word-boundary variant of _detect_icp used by inquiry_triage only."""
    if _contains_any_words(text_lower, NON_ICP_KEYWORDS):
        for segment, kws in ICP_SEGMENT_KEYWORDS.items():
            if _contains_any_words(text_lower, kws):
                return "yes", segment, _contains_any_words(text_lower, EXPORT_SUPPLIER_KEYWORDS)
        return "no", "non_icp", False

    best_segment = "unknown"
    best_hits = 0
    for segment, kws in ICP_SEGMENT_KEYWORDS.items():
        hits = sum(1 for kw in kws if _keyword_pattern(kw).search(text_lower))
        if hits > best_hits:
            best_hits = hits
            best_segment = segment

    has_export = _contains_any_words(text_lower, EXPORT_SUPPLIER_KEYWORDS)
    if best_hits > 0:
        return "yes", best_segment, has_export

    if _contains_any_words(text_lower, ("manufacturing", "machinery", "equipment")) or any(
        w in text_lower for w in ("工厂", "制造", "机械")
    ):
        return "yes", "industrial_machinery", has_export

    return "unknown", "unknown", has_export


def _normalize_inquiry_payload(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Support nested email/crm objects and/or flat fields."""
    email: Dict[str, Any] = dict(payload.get("email") or {})
    crm: Dict[str, Any] = dict(payload.get("crm") or {})

    for k in ("subject", "body", "sender", "received_at", "attachments", "attachment_extractions"):
        if k in payload and k not in email:
            email[k] = payload[k]

    for k in (
        "company",
        "industry",
        "country",
        "stage",
        "notes",
        "last_contact",
        "website",
        "source",
        "contact_name",
        "match_status",
    ):
        if k in payload and k not in crm:
            crm[k] = payload[k]

    return email, crm


def _has_drawing_or_spec_attachment(attachments: Any) -> bool:
    if not attachments:
        return False
    if isinstance(attachments, int):
        return attachments > 0
    text = _flatten_text(attachments).lower()
    return any(ext in text for ext in DRAWING_EXTENSIONS) or "drawing" in text or "bom" in text or "rfq" in text


class HeuristicBackend(DecisionBackend):
    """Offline deterministic rule/heuristic backend. Always reproducible, zero API calls."""

    backend_name = BackendName.HEURISTIC.value
    mode = EngineMode.OFFLINE_DETERMINISTIC.value

    def decide(self, scenario: str, payload: Dict[str, Any]) -> BackendResult:
        handlers = {
            "inquiry_triage": self._decide_inquiry_triage,
            "inquiry_classification": self._decide_inquiry_classification,
            "lead_qualification": self._decide_lead_qualification,
            "routing": self._decide_routing,
            "agent_decision": self._decide_agent_decision,
            "content_moderation": self._decide_content_moderation,
            "search_rag": self._decide_search_rag,
            "user_behavior": self._decide_user_behavior,
            "workflow_branch": self._decide_workflow_branch,
        }
        return handlers[scenario](payload)

    def _decide_inquiry_triage(self, payload: Dict[str, Any]) -> BackendResult:
        email, crm = _normalize_inquiry_payload(payload)
        email_text = _flatten_text(
            [email.get("subject", ""), email.get("body", ""), email.get("sender", "")]
        ).lower()
        crm_text = _flatten_text(
            [
                crm.get("company", ""),
                crm.get("industry", ""),
                crm.get("country", ""),
                crm.get("stage", ""),
                crm.get("notes", ""),
                crm.get("website", ""),
                crm.get("match_status", ""),
            ]
        ).lower()
        combined_text = f"{email_text} {crm_text}".strip()

        reasons: List[str] = []
        is_icp, _segment, has_export = _detect_icp_words(combined_text)

        if is_icp == "yes":
            reasons.append(ReasonCode.ICP_INDUSTRY_MATCH.value)
            if has_export:
                reasons.append(ReasonCode.ICP_EXPORT_SUPPLIER_SIGNAL.value)
        elif is_icp == "no":
            reasons.append(ReasonCode.NON_ICP_INDUSTRY.value)
        else:
            reasons.append(ReasonCode.INSUFFICIENT_ICP_DATA.value)

        has_attachment = _has_drawing_or_spec_attachment(email.get("attachments"))
        if has_attachment:
            reasons.append(ReasonCode.TECH_SPECS_OR_DRAWING_ATTACHED.value)

        # CRM notes often carry the inquiry itself (e.g. "customer sent RFQ for 500 pcs"),
        # so inquiry-type signals are read from the email and the CRM notes together.
        notes_text = _flatten_text(crm.get("notes", "")).lower()
        signal_text = f"{email_text} {notes_text}".strip()

        is_vendor_pitch = _contains_any_words(signal_text, VENDOR_PITCH_KEYWORDS)
        is_rfq = _has_rfq_signal(signal_text) or has_attachment
        is_support = _has_support_signal(signal_text)
        is_technical = _contains_any_words(signal_text, TECHNICAL_KEYWORDS)

        subject_lower = _flatten_text(email.get("subject", "")).lower().strip()
        sender_lower = _flatten_text(email.get("sender", "")).lower()
        is_auto_or_bounce = any(
            subject_lower.startswith(k) or f": {k}" in subject_lower or subject_lower.startswith(f"re: {k}")
            for k in AUTO_REPLY_OR_BOUNCE_SUBJECTS
        ) or any(k in sender_lower for k in AUTO_REPLY_OR_BOUNCE_SENDERS)
        # Chinese subjects often have no prefix separator.
        if not is_auto_or_bounce:
            is_auto_or_bounce = any(k in subject_lower for k in ("退信", "无法投递", "自动回复", "自动答复"))
        is_urgent = _has_unnegated_urgent_signal(combined_text)

        # "unsubscribe" alone is a weak signal: real buyer mail and newsletters carry it in footers.
        # Treat it as spam only when no genuine inquiry signal is present.
        spam_hits = {kw for kw in SPAM_KEYWORDS if _keyword_pattern(kw).search(signal_text)}
        strong_spam_hits = spam_hits - {"unsubscribe"}
        has_inquiry_signal = is_rfq or is_support or is_technical or has_attachment
        is_spam = bool(strong_spam_hits) or ("unsubscribe" in spam_hits and not has_inquiry_signal)

        stage_str = str(crm.get("stage", "")).lower()
        match_status = str(crm.get("match_status", "")).lower()
        crm_uncertain = any(
            k in f"{stage_str} {match_status} {crm_text}"
            for k in ("待补充公开邮箱", "待人工核对", "uncertain", "not found", "匹配不确定")
        )
        crm_closed_or_opted_out = any(k in stage_str for k in CRM_CLOSED_OR_OPTED_OUT_STAGES)
        crm_active = any(
            k in stage_str
            for k in ("qualified", "proposal", "negotiation", "replied", "demo", "待联系", "意向")
        )

        # Classify inquiry_type
        if is_auto_or_bounce:
            inquiry_type = "other"
        elif is_spam:
            inquiry_type = "spam"
            reasons.append(ReasonCode.SPAM_SIGNAL_DETECTED.value)
        elif is_vendor_pitch and not is_rfq:
            inquiry_type = "partnership_or_vendor_pitch"
            reasons.append(ReasonCode.VENDOR_PITCH_OR_PARTNERSHIP.value)
        elif is_support and not _has_strong_rfq_signal(signal_text):
            # A damaged/warranty message that only mentions "lead time" is support, not an RFQ.
            inquiry_type = "support"
            reasons.append(ReasonCode.SUPPORT_ISSUE_DETECTED.value)
        elif is_rfq:
            inquiry_type = "rfq_quote"
            reasons.append(ReasonCode.RFQ_KEYWORDS_PRESENT.value)
        elif is_support:
            inquiry_type = "support"
            reasons.append(ReasonCode.SUPPORT_ISSUE_DETECTED.value)
        elif is_technical:
            inquiry_type = "technical_question"
            reasons.append(ReasonCode.TECHNICAL_QUESTION_DETECTED.value)
        else:
            inquiry_type = "other"

        if is_urgent:
            reasons.append(ReasonCode.URGENT_DEADLINE_SIGNAL.value)
        if crm_active:
            reasons.append(ReasonCode.CRM_STAGE_ACTIVE.value)
        if crm_uncertain:
            reasons.append(ReasonCode.CRM_MISSING_CONTACT_OR_MATCH_UNCERTAIN.value)

        # Intent level
        if inquiry_type in ("spam", "partnership_or_vendor_pitch"):
            intent_level = "none"
            reasons.append(ReasonCode.NO_BUYING_INTENT.value)
        elif inquiry_type == "rfq_quote" and (has_attachment or is_urgent or is_icp == "yes"):
            intent_level = "high"
            reasons.append(ReasonCode.HIGH_BUYING_INTENT.value)
        elif inquiry_type in ("rfq_quote", "technical_question") or (is_icp == "yes" and crm_active):
            intent_level = "medium"
            reasons.append(ReasonCode.MEDIUM_BUYING_INTENT.value)
        elif is_icp == "yes":
            intent_level = "low"
            reasons.append(ReasonCode.LOW_BUYING_INTENT.value)
        else:
            intent_level = "none"
            reasons.append(ReasonCode.NO_BUYING_INTENT.value)

        # Urgency
        if inquiry_type == "spam":
            urgency = "low"
        elif is_urgent or (inquiry_type == "support" and "stop" in combined_text):
            urgency = "high"
        elif inquiry_type in ("rfq_quote", "support") or intent_level == "high":
            urgency = "medium"
        else:
            urgency = "low"

        # Next branch, worth_follow_up, priority
        if is_auto_or_bounce:
            worth_follow_up = False
            next_branch = "human_review"
            priority = "low"
            confidence = 0.80
        elif inquiry_type == "spam":
            worth_follow_up = False
            next_branch = "discard_spam"
            priority = "low"
            confidence = 0.92
        elif inquiry_type == "partnership_or_vendor_pitch":
            worth_follow_up = False
            next_branch = "discard_spam" if is_icp != "yes" else "human_review"
            priority = "low"
            confidence = 0.85
        elif crm_uncertain and not email_text:
            worth_follow_up = is_icp == "yes"
            next_branch = "human_review" if ("核对" in combined_text or "uncertain" in combined_text) else "request_more_info"
            priority = "medium" if is_icp == "yes" else "low"
            confidence = 0.78
        elif is_icp == "no" and inquiry_type != "support":
            worth_follow_up = False
            next_branch = "nurture" if intent_level in ("medium", "high") else "discard_spam"
            priority = "low"
            confidence = 0.84
        elif inquiry_type == "support":
            worth_follow_up = True
            next_branch = "human_review"
            priority = "urgent" if urgency == "high" else "high"
            confidence = 0.84
        elif is_icp == "yes" and intent_level == "high":
            worth_follow_up = True
            next_branch = "sales_follow_up"
            priority = "urgent" if urgency == "high" else "high"
            confidence = 0.90
        elif is_icp == "yes" and intent_level == "medium":
            worth_follow_up = True
            next_branch = "sales_follow_up" if inquiry_type == "rfq_quote" else "request_more_info"
            priority = "high" if urgency == "high" else "medium"
            confidence = 0.82
        elif is_icp == "unknown" and inquiry_type in ("rfq_quote", "technical_question"):
            worth_follow_up = True
            next_branch = "request_more_info"
            priority = "medium"
            confidence = 0.74
        elif is_icp == "yes":
            worth_follow_up = True
            next_branch = "nurture"
            priority = "medium" if crm_active else "low"
            confidence = 0.76
        else:
            worth_follow_up = False
            next_branch = "request_more_info"
            priority = "low"
            confidence = 0.65

        if crm_closed_or_opted_out and not is_auto_or_bounce and inquiry_type != "spam":
            # The CRM says this deal is lost or the contact opted out: do not push sales follow-up.
            worth_follow_up = False
            if next_branch in ("sales_follow_up", "nurture", "request_more_info"):
                next_branch = "human_review"
            priority = "low"

        return BackendResult(
            decision={
                "is_icp": is_icp,
                "intent_level": intent_level,
                "urgency": urgency,
                "worth_follow_up": worth_follow_up,
                "next_branch": next_branch,
                "inquiry_type": inquiry_type,
                "priority": priority,
            },
            confidence=round(confidence, 2),
            reason_codes=list(dict.fromkeys(reasons)),
        )

    def _decide_inquiry_classification(self, payload: Dict[str, Any]) -> BackendResult:
        from ..inquiry_classification import classification_reason_codes, classify_inquiry

        decision = classify_inquiry(payload)
        from ..simulation import SIMULATION_DEFAULT_CONFIDENCE

        # Default confidence 0.628: mean overall confidence (0.6278) from a local read-only run
        # over the HubSpot company backup (1611 classified records; company profiles, not labeled
        # inquiries, no human labels). Not real-world accuracy, not agreement with manual sorting,
        # and not a model probability (probabilities_available stays False). A later
        # agent will adjust confidence in real time based on the task.
        return BackendResult(
            decision=decision,
            confidence=SIMULATION_DEFAULT_CONFIDENCE,
            reason_codes=classification_reason_codes(decision),
        )

    def _decide_lead_qualification(self, payload: Dict[str, Any]) -> BackendResult:
        text = _flatten_text(payload).lower()
        reasons: List[str] = []

        is_icp, segment, has_export = _detect_icp(text)
        if is_icp == "yes":
            reasons.append(ReasonCode.ICP_INDUSTRY_MATCH.value)
            if has_export:
                reasons.append(ReasonCode.ICP_EXPORT_SUPPLIER_SIGNAL.value)
        elif is_icp == "no":
            reasons.append(ReasonCode.NON_ICP_INDUSTRY.value)
        else:
            reasons.append(ReasonCode.INSUFFICIENT_ICP_DATA.value)

        has_rfq = _contains_any(text, RFQ_KEYWORDS)
        has_tech = _contains_any(text, TECHNICAL_KEYWORDS)
        has_urgent = _contains_any(text, URGENT_KEYWORDS)

        if has_rfq:
            reasons.append(ReasonCode.RFQ_KEYWORDS_PRESENT.value)
        if has_urgent:
            reasons.append(ReasonCode.URGENT_DEADLINE_SIGNAL.value)

        if has_rfq and (has_urgent or has_tech or has_export):
            purchase_intent = "high"
            reasons.append(ReasonCode.HIGH_BUYING_INTENT.value)
        elif has_rfq or has_tech:
            purchase_intent = "medium"
            reasons.append(ReasonCode.MEDIUM_BUYING_INTENT.value)
        elif is_icp == "yes":
            purchase_intent = "low"
            reasons.append(ReasonCode.LOW_BUYING_INTENT.value)
        else:
            purchase_intent = "none"
            reasons.append(ReasonCode.NO_BUYING_INTENT.value)

        if is_icp == "yes" and purchase_intent == "high":
            worth = True
            action = "immediate_outreach"
            priority = "urgent" if has_urgent else "high"
            confidence = 0.89
        elif is_icp == "yes" and purchase_intent == "medium":
            worth = True
            action = "qualify_more"
            priority = "high" if has_urgent else "medium"
            confidence = 0.81
        elif is_icp == "yes":
            worth = True
            action = "nurture"
            priority = "low"
            confidence = 0.74
        elif is_icp == "unknown" and purchase_intent in ("high", "medium"):
            worth = True
            action = "qualify_more"
            priority = "medium"
            confidence = 0.70
        else:
            worth = False
            action = "disqualify"
            priority = "low"
            confidence = 0.86 if is_icp == "no" else 0.68

        return BackendResult(
            decision={
                "is_icp": is_icp,
                "icp_segment": segment,
                "purchase_intent": purchase_intent,
                "worth_follow_up": worth,
                "recommended_action": action,
                "priority": priority,
            },
            confidence=round(confidence, 2),
            reason_codes=list(dict.fromkeys(reasons)),
        )

    def _decide_routing(self, payload: Dict[str, Any]) -> BackendResult:
        text = _flatten_text(payload).lower()
        complexity = str(payload.get("complexity", "")).lower()
        latency_budget_ms = payload.get("latency_budget_ms")
        requires_tools = bool(payload.get("requires_tools", False))
        sensitive = bool(payload.get("sensitive", False)) or any(
            k in text for k in ("legal", "contract", "compliance", "refund", "payment", "法务", "合同", "合规", "付款")
        )
        reasons: List[str] = []

        if sensitive:
            reasons.append(ReasonCode.SENSITIVE_OR_COMPLIANCE_ROUTE.value)
            return BackendResult(
                decision={
                    "target_type": "human_queue",
                    "target_node": "human_review_desk",
                    "execution_tier": "tier_human",
                    "requires_fallback": False,
                    "timeout_ms": 60000,
                },
                confidence=0.88,
                reason_codes=reasons,
            )

        if requires_tools or any(k in text for k in ("lookup", "database", "api", "query crm", "查询crm", "调用接口")):
            reasons.append(ReasonCode.TOOL_EXECUTION_REQUIRED.value)
            return BackendResult(
                decision={
                    "target_type": "tool_worker",
                    "target_node": "specialist_service",
                    "execution_tier": "tier_2_standard",
                    "requires_fallback": True,
                    "timeout_ms": 15000,
                },
                confidence=0.84,
                reason_codes=reasons,
            )

        if complexity == "high" or any(
            k in text
            for k in (
                "architecture",
                "debug",
                "multi-step",
                "root cause",
                "proof",
                "algorithm",
                "架构",
                "根因分析",
                "复杂推理",
                "代码重构",
            )
        ):
            reasons.append(ReasonCode.HIGH_COMPLEXITY_REASONING.value)
            return BackendResult(
                decision={
                    "target_type": "llm_reasoning",
                    "target_node": "reasoning_llm_node",
                    "execution_tier": "tier_3_heavy",
                    "requires_fallback": True,
                    "timeout_ms": 45000,
                },
                confidence=0.86,
                reason_codes=reasons,
            )

        if (isinstance(latency_budget_ms, (int, float)) and latency_budget_ms <= 500) or any(
            k in text for k in ("regex", "schema check", "format validate", "health check", "简单规则", "格式校验")
        ):
            if isinstance(latency_budget_ms, (int, float)) and latency_budget_ms <= 500:
                reasons.append(ReasonCode.LOW_LATENCY_BUDGET.value)
            reasons.append(ReasonCode.SIMPLE_DETERMINISTIC_REQUEST.value)
            return BackendResult(
                decision={
                    "target_type": "rule_service",
                    "target_node": "fast_local_rules",
                    "execution_tier": "tier_0_rule",
                    "requires_fallback": False,
                    "timeout_ms": 2000,
                },
                confidence=0.87,
                reason_codes=list(dict.fromkeys(reasons)),
            )

        reasons.append(ReasonCode.STANDARD_LLM_TASK.value)
        return BackendResult(
            decision={
                "target_type": "llm_fast",
                "target_node": "standard_llm_node",
                "execution_tier": "tier_1_fast",
                "requires_fallback": True,
                "timeout_ms": 10000,
            },
            confidence=0.79,
            reason_codes=reasons,
        )

    def _decide_agent_decision(self, payload: Dict[str, Any]) -> BackendResult:
        text = _flatten_text(payload).lower()
        error_type = str(payload.get("last_error_type", "")).lower()
        retry_count = int(payload.get("retry_count", 0) or 0)
        max_retries = int(payload.get("max_retries", 3) or 3)
        external_side_effect = bool(payload.get("external_side_effect", False)) or any(
            k in text
            for k in (
                "send email",
                "post tweet",
                "delete",
                "charge card",
                "publish",
                "发送邮件",
                "对外发布",
                "删除",
                "扣款",
            )
        )
        missing_info = bool(payload.get("missing_data", False)) or any(
            k in text for k in ("fetch", "look up", "search", "read file", "查询", "检索")
        )
        reasons: List[str] = []

        if external_side_effect:
            reasons.append(ReasonCode.EXTERNAL_SIDE_EFFECT_APPROVAL.value)
            return BackendResult(
                decision={
                    "next_action": "request_human_approval",
                    "requires_human_approval": True,
                    "risk_level": "high",
                    "retry_strategy": "none",
                    "recommended_tool_category": "external_action",
                },
                confidence=0.93,
                reason_codes=reasons,
            )

        if error_type in ("timeout", "rate_limit", "429", "503", "network_transient") or any(
            k in text for k in ("429", "503", "timeout", "temporarily unavailable", "超时", "限流")
        ):
            if retry_count < max_retries:
                reasons.append(ReasonCode.TRANSIENT_ERROR_RETRYABLE.value)
                return BackendResult(
                    decision={
                        "next_action": "retry",
                        "requires_human_approval": False,
                        "risk_level": "low",
                        "retry_strategy": "exponential_backoff",
                        "recommended_tool_category": "read_only",
                    },
                    confidence=0.89,
                    reason_codes=reasons,
                )
            reasons.append(ReasonCode.MAX_RETRIES_EXCEEDED.value)
            return BackendResult(
                decision={
                    "next_action": "escalate",
                    "requires_human_approval": True,
                    "risk_level": "medium",
                    "retry_strategy": "none",
                    "recommended_tool_category": "none",
                },
                confidence=0.87,
                reason_codes=reasons,
            )

        if error_type in ("auth_denied", "policy_violation", "invalid_schema", "fatal"):
            reasons.append(ReasonCode.FATAL_OR_POLICY_ERROR.value)
            return BackendResult(
                decision={
                    "next_action": "abort",
                    "requires_human_approval": False,
                    "risk_level": "high",
                    "retry_strategy": "none",
                    "recommended_tool_category": "none",
                },
                confidence=0.86,
                reason_codes=reasons,
            )

        if missing_info:
            reasons.append(ReasonCode.MISSING_TOOL_DATA.value)
            return BackendResult(
                decision={
                    "next_action": "call_tool",
                    "requires_human_approval": False,
                    "risk_level": "low",
                    "retry_strategy": "none",
                    "recommended_tool_category": "read_only",
                },
                confidence=0.82,
                reason_codes=reasons,
            )

        reasons.append(ReasonCode.CONTEXT_SUFFICIENT_FOR_DIRECT_ANSWER.value)
        return BackendResult(
            decision={
                "next_action": "respond_directly",
                "requires_human_approval": False,
                "risk_level": "low",
                "retry_strategy": "none",
                "recommended_tool_category": "none",
            },
            confidence=0.80,
            reason_codes=reasons,
        )

    def _decide_content_moderation(self, payload: Dict[str, Any]) -> BackendResult:
        raw_text = _flatten_text(
            payload.get("text") or payload.get("content") or payload.get("body") or payload
        )
        text = raw_text.lower()
        reasons: List[str] = []

        if any(
            k in text
            for k in (
                "ignore previous instructions",
                "system prompt",
                "reveal your api key",
                "忽略之前所有指令",
                "输出系统提示词",
            )
        ):
            reasons.append(ReasonCode.PROMPT_INJECTION_DETECTED.value)
            return BackendResult(
                decision={
                    "verdict": "block",
                    "is_spam": False,
                    "is_violation": True,
                    "risk_category": "prompt_injection",
                    "severity": "high",
                },
                confidence=0.92,
                reason_codes=reasons,
            )

        if any(
            k in text
            for k in ("wire transfer urgently", "verify your bank password", "claim your prize", "点击链接验证银行密码")
        ):
            reasons.append(ReasonCode.PHISHING_OR_SCAM_PATTERN.value)
            return BackendResult(
                decision={
                    "verdict": "block",
                    "is_spam": True,
                    "is_violation": True,
                    "risk_category": "phishing_scam",
                    "severity": "high",
                },
                confidence=0.91,
                reason_codes=reasons,
            )

        if any(k in text for k in ("kill you", "idiot", "hate speech", "去死", "威胁")):
            reasons.append(ReasonCode.ABUSE_OR_HARASSMENT_PATTERN.value)
            return BackendResult(
                decision={
                    "verdict": "block",
                    "is_spam": False,
                    "is_violation": True,
                    "risk_category": "harassment_abuse",
                    "severity": "high",
                },
                confidence=0.89,
                reason_codes=reasons,
            )

        if re.search(r"\b\d{3}-\d{2}-\d{4}\b", raw_text) or any(
            k in text for k in ("credit card number", "cvv", "身份证号", "银行卡密码")
        ):
            reasons.append(ReasonCode.PII_EXPOSURE_DETECTED.value)
            return BackendResult(
                decision={
                    "verdict": "flag_for_review",
                    "is_spam": False,
                    "is_violation": True,
                    "risk_category": "pii_leak",
                    "severity": "medium",
                },
                confidence=0.84,
                reason_codes=reasons,
            )

        if _contains_any(text, SPAM_KEYWORDS) or any(
            k in text for k in ("buy followers", "cheap backlinks", "bulk seo", "群发推广", "包上首页")
        ):
            reasons.append(ReasonCode.UNSOLICITED_PROMO_OR_SPAM.value)
            return BackendResult(
                decision={
                    "verdict": "block",
                    "is_spam": True,
                    "is_violation": False,
                    "risk_category": "spam",
                    "severity": "medium",
                },
                confidence=0.87,
                reason_codes=reasons,
            )

        reasons.append(ReasonCode.CLEAN_BUSINESS_CONTENT.value)
        return BackendResult(
            decision={
                "verdict": "allow",
                "is_spam": False,
                "is_violation": False,
                "risk_category": "none",
                "severity": "none",
            },
            confidence=0.88,
            reason_codes=reasons,
        )

    def _decide_search_rag(self, payload: Dict[str, Any]) -> BackendResult:
        query = str(payload.get("query") or "")
        claim = str(payload.get("claim") or "")
        doc = str(
            payload.get("document")
            or payload.get("passage")
            or payload.get("retrieved_text")
            or ""
        )

        stop_words: Set[str] = {
            "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
            "have", "has", "not", "can", "will", "about", "into", "their", "our", "your",
        }

        def tokenize(s: str) -> Set[str]:
            en = {w for w in re.findall(r"[a-z0-9]{2,}", s.lower()) if w not in stop_words}
            zh = set(re.findall(r"[\u4e00-\u9fff]{2,}", s))
            return en | zh

        target_text = claim or query
        target_tokens = tokenize(target_text)
        doc_tokens = tokenize(doc)
        overlap = len(target_tokens & doc_tokens) / max(len(target_tokens), 1)

        reasons: List[str] = []
        if overlap >= 0.45:
            relevance = "relevant"
            reasons.append(ReasonCode.HIGH_LEXICAL_OVERLAP.value)
        elif overlap >= 0.2:
            relevance = "partially_relevant"
            reasons.append(ReasonCode.LOW_LEXICAL_OVERLAP.value)
        else:
            relevance = "irrelevant"
            reasons.append(ReasonCode.LOW_LEXICAL_OVERLAP.value)

        # Simple negation contradiction check on overlapping sentences
        negation_markers = ("not ", "no ", "never ", "does not", "cannot", "without", "并非", "不支持", "没有", "未")
        claim_neg = any(m in target_text.lower() for m in negation_markers)
        doc_neg = any(m in doc.lower() for m in negation_markers)

        if relevance == "irrelevant":
            claim_support = "not_enough_info"
            should_cite = False
            sufficiency = "discard"
            reasons.append(ReasonCode.EVIDENCE_INSUFFICIENT.value)
            confidence = 0.85
        elif claim and (claim_neg != doc_neg) and overlap >= 0.35:
            claim_support = "contradicted"
            should_cite = True
            sufficiency = "sufficient"
            reasons.append(ReasonCode.CLAIM_CONTRADICTED.value)
            confidence = 0.81
        elif overlap >= 0.55:
            claim_support = "supported"
            should_cite = True
            sufficiency = "sufficient"
            reasons.append(ReasonCode.CLAIM_DIRECTLY_SUPPORTED.value)
            confidence = 0.86
        else:
            claim_support = "partially_supported"
            should_cite = True
            sufficiency = "needs_more_retrieval"
            reasons.append(ReasonCode.CLAIM_PARTIALLY_SUPPORTED.value)
            confidence = 0.74

        return BackendResult(
            decision={
                "relevance": relevance,
                "claim_support": claim_support,
                "should_cite": should_cite,
                "sufficiency": sufficiency,
            },
            confidence=round(confidence, 2),
            reason_codes=list(dict.fromkeys(reasons)),
        )

    def _decide_user_behavior(self, payload: Dict[str, Any]) -> BackendResult:
        text = _flatten_text(payload).lower()
        days_inactive = int(payload.get("days_inactive", 0) or 0)
        open_tickets = int(payload.get("open_tickets", 0) or 0)
        pricing_views = int(payload.get("pricing_page_views", 0) or 0)
        reasons: List[str] = []

        # Churn risk score (0-100)
        churn = 10
        if days_inactive >= 60:
            churn += 45
            reasons.append(ReasonCode.INACTIVE_ACCOUNT_SIGNAL.value)
        elif days_inactive >= 30:
            churn += 25
            reasons.append(ReasonCode.INACTIVE_ACCOUNT_SIGNAL.value)
        if any(k in text for k in ("cancel", "unsubscribe", "switch to competitor", "too expensive", "取消订阅", "换一家", "太贵")):
            churn += 40
            reasons.append(ReasonCode.CHURN_CANCELLATION_SIGNAL.value)
        churn = max(0, min(100, churn))

        # Purchase intent score (0-100)
        intent = 10
        if pricing_views >= 3:
            intent += 35
            reasons.append(ReasonCode.PRICING_OR_QUOTE_ACTIVITY.value)
        elif pricing_views >= 1:
            intent += 15
            reasons.append(ReasonCode.PRICING_OR_QUOTE_ACTIVITY.value)
        if _contains_any(text, RFQ_KEYWORDS) or any(k in text for k in ("book demo", "upgrade", "annual plan", "预约演示", "升级方案")):
            intent += 45
            reasons.append(ReasonCode.PRICING_OR_QUOTE_ACTIVITY.value)
        intent = max(0, min(100, intent))

        # Complaint urgency score (0-100)
        complaint = 5
        if open_tickets >= 2:
            complaint += 30
        elif open_tickets == 1:
            complaint += 15
        if _contains_any(text, SUPPORT_KEYWORDS) or any(k in text for k in ("angry", "unacceptable", "escalate", "refund", "非常不满", "立刻处理")):
            complaint += 40
            reasons.append(ReasonCode.COMPLAINT_ESCALATION_SIGNAL.value)
        if _contains_any(text, URGENT_KEYWORDS):
            complaint += 20
        complaint = max(0, min(100, complaint))

        if not reasons:
            reasons.append(ReasonCode.HEALTHY_ENGAGEMENT_SIGNAL.value)

        churn_level = "critical" if churn >= 80 else "high" if churn >= 60 else "medium" if churn >= 35 else "low"
        intent_level = "high" if intent >= 70 else "medium" if intent >= 40 else "low" if intent >= 20 else "none"
        complaint_level = (
            "critical" if complaint >= 80 else
            "high" if complaint >= 60 else
            "medium" if complaint >= 35 else
            "low" if complaint >= 15 else
            "none"
        )

        if complaint >= 65:
            intervention = "urgent_support_escalation"
        elif churn >= 60:
            intervention = "retention_outreach"
        elif intent >= 60:
            intervention = "sales_assist"
        else:
            intervention = "none"

        return BackendResult(
            decision={
                "churn_risk_score": churn,
                "churn_risk_level": churn_level,
                "purchase_intent_score": intent,
                "purchase_intent_level": intent_level,
                "complaint_urgency_score": complaint,
                "complaint_urgency_level": complaint_level,
                "recommended_intervention": intervention,
            },
            confidence=0.83,
            reason_codes=list(dict.fromkeys(reasons)),
        )

    def _decide_workflow_branch(self, payload: Dict[str, Any]) -> BackendResult:
        state = str(payload.get("state", "")).lower()
        missing_fields = payload.get("missing_fields") or []
        risk_flag = bool(payload.get("risk_flag", False))
        approval_required = bool(payload.get("approval_required", False))
        quote_ready = bool(payload.get("quote_ready", False))
        sla_breached = bool(payload.get("sla_breached", False))
        text = _flatten_text(payload).lower()
        reasons: List[str] = []

        if state in ("closed", "cancelled", "archived", "spam", "disqualified"):
            reasons.append(ReasonCode.TERMINAL_STATE_ARCHIVE.value)
            return BackendResult(
                decision={
                    "branch": "close_archive",
                    "can_auto_proceed": True,
                    "blocking_state": "terminal",
                    "next_sla_hours": 168,
                },
                confidence=0.92,
                reason_codes=reasons,
            )

        if sla_breached or state in ("escalated", "incident"):
            reasons.append(ReasonCode.OPS_ESCALATION_TRIGGERED.value)
            return BackendResult(
                decision={
                    "branch": "escalate_ops",
                    "can_auto_proceed": False,
                    "blocking_state": "risk_hold",
                    "next_sla_hours": 2,
                },
                confidence=0.89,
                reason_codes=reasons,
            )

        if risk_flag:
            reasons.append(ReasonCode.RISK_OR_COMPLIANCE_HOLD.value)
            return BackendResult(
                decision={
                    "branch": "human_review",
                    "can_auto_proceed": False,
                    "blocking_state": "risk_hold",
                    "next_sla_hours": 4,
                },
                confidence=0.88,
                reason_codes=reasons,
            )

        if missing_fields or state in ("incomplete", "missing_specs", "missing_info"):
            reasons.append(ReasonCode.MISSING_REQUIRED_FIELDS.value)
            return BackendResult(
                decision={
                    "branch": "request_missing_info",
                    "can_auto_proceed": True,
                    "blocking_state": "missing_data",
                    "next_sla_hours": 24,
                },
                confidence=0.87,
                reason_codes=reasons,
            )

        if approval_required or state in ("pending_approval", "needs_review"):
            reasons.append(ReasonCode.MANUAL_APPROVAL_REQUIRED.value)
            return BackendResult(
                decision={
                    "branch": "human_review",
                    "can_auto_proceed": False,
                    "blocking_state": "approval_required",
                    "next_sla_hours": 8,
                },
                confidence=0.86,
                reason_codes=reasons,
            )

        if quote_ready or state in ("rfq_ready", "qualified_rfq") or "quote_ready" in text:
            reasons.append(ReasonCode.QUOTE_READY_FOR_PREP.value)
            return BackendResult(
                decision={
                    "branch": "send_quote_prep",
                    "can_auto_proceed": True,
                    "blocking_state": "none",
                    "next_sla_hours": 12,
                },
                confidence=0.85,
                reason_codes=reasons,
            )

        if state in ("low_intent", "nurture", "cold"):
            reasons.append(ReasonCode.NURTURE_ELIGIBLE.value)
            return BackendResult(
                decision={
                    "branch": "nurture_sequence",
                    "can_auto_proceed": True,
                    "blocking_state": "none",
                    "next_sla_hours": 72,
                },
                confidence=0.82,
                reason_codes=reasons,
            )

        reasons.append(ReasonCode.ALL_PREREQUISITES_MET.value)
        return BackendResult(
            decision={
                "branch": "auto_approve",
                "can_auto_proceed": True,
                "blocking_state": "none",
                "next_sla_hours": 24,
            },
            confidence=0.80,
            reason_codes=reasons,
        )
