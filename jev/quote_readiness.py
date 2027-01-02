"""What is missing before an inquiry can be quoted, and what to ask the buyer.

The product category picks the required fields (``quote_rules``). They are looked for in the email,
the CRM notes, and the attachment extractions together. The result holds field names, codes, and
fixed texts only, never a value from the message or an attachment: classifications are append-only
and outlive a deleted inquiry.

Rules only. They have not been evaluated against a labeled dataset.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .attachments.fields import FieldCollector, extract_from_lines
from .backends.heuristic import _flatten_text, _normalize_inquiry_payload
from .categories import GENERIC_KEYWORDS, PRODUCT_KEYWORDS, requested_text
from .inquiry_classification import _looks_auto_or_bounce, classify_inquiry, find_categories
from .quote_questions import buyer_language, suggested_question, why_it_matters, without_own_questions
from .quote_rules import QUOTE_FIELDS, RECOMMENDED_POINTS, REQUIRED_POINTS, RULES

_MAX_TEXT = 60_000
_MAX_VALUES = 50
_MAX_LINE_ITEMS = 2_000

# Extraction field -> quote field. Drawings, certifications, and specifications need a closer look.
_SIMPLE_FIELDS = {
    "part_names": "product", "part_numbers": "part_number", "materials": "material", "quantities": "quantity",
    "tolerances": "tolerance", "surface_finishes": "surface_finish", "delivery_dates": "delivery_date",
    "destinations": "destination", "incoterms": "incoterm",
}
_SPECIFICATION_KINDS = {
    "model": ("machine_model", "specification"), "parameter": ("specification",),
    "dimension": ("specification", "drawing"), "power_supply": ("power_supply",), "thickness": ("thickness",),
    "steering_side": ("steering_side",), "tooling": ("tooling",),
}
_LINE_ITEM_FIELDS = {
    "part_name": "product", "part_number": "part_number", "material": "material", "quantity": "quantity",
    "tolerance": "tolerance", "surface_finish": "surface_finish", "delivery_date": "delivery_date",
    "specification": "specification",
}
# A field that another one already answers.
_COVERED_BY = {
    "product": ("part_number", "drawing"),
    "specification": ("part_number", "machine_model"),
    "part_number": ("drawing",),
    "machine_model": ("drawing",),
}
_ON_A_2D_DRAWING = ("tolerance", "surface_finish", "thickness")
_SELLER_SIDE_TERMS = frozenset({"EXW", "FCA", "FAS", "FOB"})
_EMISSION_RE = re.compile(r"\b(?:EPA|Tier|Stage|Euro)\b|[国欧][三四五六]", re.IGNORECASE)

_MODEL_FILE_RE = re.compile(r"\.(?:step|stp|igs|iges|x_t|x_b|sldprt|sldasm|prt|ipt|iam|stl|3mf|sat|jt|catpart)$", re.I)
_DRAWING_FILE_RE = re.compile(r"\.(?:dwg|dxf|slddrw|idw)$", re.IGNORECASE)
_PAPER_FILE_RE = re.compile(r"\.(?:pdf|png|jpe?g|tiff?|bmp|webp)$", re.IGNORECASE)
_DRAWING_NAME_RE = re.compile(r"draw(?:ing)?|dwg|drw|sketch|blueprint|图|plano|dibujo|desenho|dessin|zeichnung|черт", re.I)
_DECORATION_RE = re.compile(
    r"^(?:image\d+|logo|signature|icon|banner|facebook|linkedin|twitter|instagram|whatsapp|outlook-)[\w\- ]*\.(?:png|jpe?g|gif|bmp)$",
    re.IGNORECASE,
)
_DECORATION_PIXELS = 120_000

_ATTACHED = (
    r"(?:\battached\b|\benclosed\b|\bin (?:the )?attachments?\b|\bsee attachments?\b|\badjunt\w+|\banex\w+|\bci-joints?\b"
    r"|\bpi[èe]ces? jointes?\b|\banbei\b|\bim anhang\b|\bbeigef[üu]gt\w*|\bangeh[äa]ngt\w*|прилож\w+|прилага\w+|во вложении"
    r"|见附件|附件中|附件里|附件是|附件为|附上|随附|如附件|附图)"
)
_DRAWING_WORD = (
    r"(?:\bdrawings?\b|\bdwgs?\b|\bdxf\b|\bcad\b|\bsketch(?:es)?\b|\bprints?\b|\bplanos?\b|\bdibujos?\b|\bdesenhos?\b|\bplans?\b"
    r"|\bdessins?\b|\bzeichnung\w*|черт[её]ж\w*|图纸|图档|工程图|图)"
)
_MODEL_WORD = r"(?:\bstep\b|\bstp\b|\biges\b|\bigs\b|\b3d\b)"
_GAP = r"[^.;。；\n]{0,60}?"
_DRAWING_ATTACHED_RE = re.compile(f"{_DRAWING_WORD}{_GAP}{_ATTACHED}|{_ATTACHED}{_GAP}{_DRAWING_WORD}", re.IGNORECASE)
_MODEL_ATTACHED_RE = re.compile(f"{_MODEL_WORD}{_GAP}{_ATTACHED}|{_ATTACHED}{_GAP}{_MODEL_WORD}", re.IGNORECASE)
_ATTACHED_RE = re.compile(_ATTACHED, re.IGNORECASE)
_NOT_YET_RE = re.compile(
    r"\b(?:no|not|without|will|later|soon|once|after|cannot|can't|unable|sin|sem|sans|ohne|kein\w*|nicht)\b|n't\b|没有|未|稍后|之后|无法|无图|без|\bне\b",
    re.IGNORECASE,
)

_PARTS_TO_ORDER_RE = re.compile(
    r"\b(?:machined|turned|milled|custom|customi[sz]ed|stamped|cast|forged|welded|molded|moulded)\s+(?:\w+\s+)?(?:parts?|components?)\b"
    r"|\bmachining (?:service|parts|of)\b|\b(?:per|to|according to|as per|based on)\s+(?:our |the |your |attached |enclosed |customer )*drawings?\b"
    r"|加工件|零件|按图|来图|来样|定制件|代加工|外协",
    re.IGNORECASE,
)
_MACHINE_TOOL_RE = re.compile(
    r"\blathes?\b|\bmachining cent(?:er|re)s?\b|\bmilling machines?\b|\bturning cent(?:er|re)s?\b|\bcnc (?:machines?|routers?|mills?)\b"
    r"|\b(?:grinding|drilling|boring) machines?\b|\bmachine tools?\b|车床|铣床|加工中心|机床|磨床|镗床|钻床",
    re.IGNORECASE,
)

# The buyer already has a quote or an order, so the details are in the earlier messages.
_EXISTING_QUOTE_RE = re.compile(
    r"\b(?:accept|confirm|approve|agree (?:to|with))\s+(?:your|the)\s+(?:\w+\s+)?(?:quot\w+|offer|price)\b"
    r"|\byour\s+(?:price|quot\w+|offer)\s+is\s+(?:\w+\s+){0,2}(?:high|expensive)\b"
    r"|\b(?:purchase order|po)\s+(?:is\s+)?(?:attached|enclosed)\b|\battached\s+(?:is\s+)?(?:our\s+|the\s+)?(?:purchase order|po)\b"
    r"|接受(?:贵司|贵公司|你们|您)?的?报价|(?:报价|价格)(?:有点|有些|太|偏|过)高|(?:附上|随附|附件[是为]?)\S{0,6}(?:采购订单|订单|合同)",
    re.IGNORECASE,
)
_CLAIM_RE = re.compile(r"\b(?:warranty claim|refund|complain\w*|compensation|return the)\b|投诉|退款|索赔|退货", re.IGNORECASE)
_TONS_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:tons?|tonnes?|mt)\b|\d+(?:[.,]\d+)?\s*吨", re.IGNORECASE)
# A thickness is counted only when the text says it is a thickness. A bare "2 mm" may be a
# length or a tolerance, so it is left unread. Metric and imperial units are both accepted
# as written. Nothing is converted from one system to the other.
_THICKNESS_UNIT = r"(?:mm|cm|毫米|inch|inches|in|英寸|吋|\")"
_THICKNESS_RE = re.compile(
    rf"(?:thickness|thick|板厚|厚度)\s*[:：]?\s*\d+(?:[.,]\d+)?\s*{_THICKNESS_UNIT}?"
    rf"|\d+(?:[.,]\d+)?\s*{_THICKNESS_UNIT}\s*(?:thick|板厚|厚度)",
    re.IGNORECASE,
)
QUOTE_HINT_FIELDS = ("thickness", "tooling", "power_supply", "specification", "machine_model")
_READABLE_EXTRACTION = frozenset({"ok", "partial"})


def _extraction_was_read(result: Mapping[str, Any]) -> bool:
    """Trust a result only when its status and error agree that the file was read."""
    return result.get("status") in _READABLE_EXTRACTION and not result.get("error")
_MODEL_RE = re.compile(
    r"\b(?:model|type|型号)\s*[:#]?\s*[A-Z0-9][\w\-./]{1,24}\b"
    r"|\b(?:CAT|Caterpillar|Komatsu|Volvo|Hitachi|Sany|XCMG|LiuGong|Doosan|Hyundai)\s*[A-Z]{0,3}\s*\d{2,4}[A-Z]?\b",
    re.IGNORECASE,
)
_TOOLING_RE = re.compile(r"\b(?:mold|mould|tooling)\b|开模|模具|模仁", re.IGNORECASE)
_POWER_RE = re.compile(r"\b\d{2,4}\s*(?:V|VAC|VDC|volt)\b|\b(?:single|three)[\s\-]?phase\b|电压|三相|单相", re.IGNORECASE)
_SPEC_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kw|hp|kva|ton|tons|tonne|tonnes|t)\b|\d+(?:[.,]\d+)?\s*(?:千瓦|马力|吨)",
    re.IGNORECASE,
)
_DESTINATION_LABEL_RE = re.compile(
    r"(?:\bdestination\b|\bship(?:ping)?\s+to\b|\bdeliver(?:y)?\s+to\b|目的地|目的港|发往|运往)\s*[:：]?\s*"
    r"(?:the\s+)?(?:port\s+of\s+)?([A-Z][A-Za-z\-]+(?:\s+[A-Z][A-Za-z\-]+)?|[\u4e00-\u9fff]{2,10})",
    re.IGNORECASE,
)
_WANTED_RE = re.compile(
    r"\b(?:needs?|looking for|wants?|requires?|buy|purchas\w+|prices?|costs?|quot\w+|interested in|supply|order|"
    r"necesit\w+|precios?|comprar|cotiza\w*|presupuesto|precis\w+|pre[çc]os?|cota\w+|or[çc]amento|besoin|prix|acheter|devis|"
    r"ben[öo]tig\w+|brauch\w+|preise?|angebot|anfrage)\b"
    r"|求购|需要|采购|想买|购买|订购|价格|多少钱|报价|询价|нужн?[аоы]?\w*|цен[ауы]|купить|стоимость",
    re.IGNORECASE,
)
_GENERIC_NAME_RE = re.compile(
    r"(?:cnc|machined|spare|metal|plastic|custom|machinery|industrial|replacement|wear)?\s*"
    r"(?:parts?|components?|products?|items?|goods|equipment|machines?|machinery|services?)|配件|零件|产品|设备|机械|备件|货物|机器",
    re.IGNORECASE,
)
_ARTICLE = r"\b(?:an?|one|single|un|una|um|uma|une|ein|eine|einen|einem)\s+((?:[\w\-/.,]+\s+){0,6}?)"
_NOT_THE_ITEM_RE = re.compile(
    r"\b(?:quot\w*|prices?|offers?|lists?|suppliers?|manufacturers?|compan\w+|dealers?|distributors?|catalog\w*|for|of|to)\b", re.I
)


class _Evidence:
    """Which quote fields are answered, and where."""

    def __init__(self) -> None:
        self.sources: Dict[str, Set[str]] = {}
        self.has_2d_drawing = False
        self.counted_as_machines = False  # "3 units", "两台": not how parts are counted
        self.drawing_references: Set[str] = set()
        self.seller_side_term = False

    def add(self, field: str, source: str) -> None:
        self.sources.setdefault(field, set()).add(source)

    def has(self, field: str) -> bool:
        return field in self.sources

    def add_values(self, fields: Mapping[str, Any], source: str) -> None:
        """Values in the format of an attachment extraction, from a file or from the email text."""
        for name, field in _SIMPLE_FIELDS.items():
            values = fields.get(name) or ()
            if name == "part_names":
                values = [v for v in values if not _GENERIC_NAME_RE.fullmatch(v["value"].strip())]
            if values:
                self.add(field, source)
        for value in fields.get("quantities") or ():
            if value.get("period"):
                self.add("annual_volume", source)
            if value.get("unit") == "unit":
                self.counted_as_machines = True
        for value in fields.get("incoterms") or ():
            self.seller_side_term |= value.get("term") in _SELLER_SIDE_TERMS
        for value in fields.get("certifications") or ():
            self.add("emission_standard" if _EMISSION_RE.search(value["value"]) else "certification", source)
        for value in fields.get("specifications") or ():
            for field in _SPECIFICATION_KINDS.get(value.get("kind"), ()):
                self.add(field, source)
        drawings = fields.get("drawings") or ()
        self.drawing_references.update(_reference_key(v["value"]) for v in drawings)
        if drawings:
            self.add("drawing", source)

    def add_line_items(self, items: Sequence[Mapping[str, Any]]) -> None:
        for item in items:
            for name, field in _LINE_ITEM_FIELDS.items():
                if item.get(name) is not None:
                    self.add(field, "attachment")
            if item.get("drawing"):
                self.drawing_references.add(_reference_key(str(item["drawing"])))
            if item.get("quantity_period"):
                self.add("annual_volume", "attachment")
            self.counted_as_machines |= item.get("unit") == "unit"

    def add_drawing(self, source: str, *, is_2d: bool) -> None:
        self.add("drawing", source)
        self.has_2d_drawing |= is_2d

    def settle(self) -> None:
        """Add what one answer says about other fields."""
        if self.has_2d_drawing:
            for field in _ON_A_2D_DRAWING:
                if not self.has(field):
                    self.add(field, "drawing")
        if self.drawing_references:
            self.add("drawing", next(iter(self.sources.get("drawing") or {"email"})))
        if self.drawing_references and not self.has("product"):
            self.sources["product"] = set(self.sources.get("drawing") or {"email"})
        for field, others in _COVERED_BY.items():
            for other in others:
                if not self.has(field) and self.has(other):
                    self.sources[field] = set(self.sources[other])


def _reference_key(text: str) -> str:
    return re.sub(r"rev\.?\s?[a-z0-9]{1,3}$|[^a-z0-9\u4e00-\u9fff]", "", text.lower())


def _read_text(lines: Iterable[Tuple[str, str]]) -> FieldCollector:
    collector = FieldCollector(_MAX_VALUES)
    extract_from_lines(lines, collector)
    return collector


def _attachment_names(email: Mapping[str, Any]) -> List[str]:
    names = email.get("attachments")
    if isinstance(names, str):
        names = [names]
    return [n.strip() for n in names or () if isinstance(n, str) and n.strip()]


def _is_decoration(name: str, result: Optional[Mapping[str, Any]]) -> bool:
    """A logo or an icon from the sender's signature."""
    size = (result or {}).get("metadata") or {}
    width, height = size.get("width"), size.get("height")
    if isinstance(width, int) and isinstance(height, int):
        return width * height < _DECORATION_PIXELS and not _DRAWING_NAME_RE.search(name)
    return bool(_DECORATION_RE.match(name))


def hints_from_text(text: str) -> Dict[str, bool]:
    """Quote facts that the attachment field rules do not store, read only when the text says them."""
    hints = {field: False for field in QUOTE_HINT_FIELDS}
    if not text:
        return hints
    if _THICKNESS_RE.search(text):
        hints["thickness"] = True
    for match in _TOOLING_RE.finditer(text):
        window = text[max(0, match.start() - 25):match.end() + 15]
        if not _NOT_YET_RE.search(window):
            hints["tooling"] = True
            break
    if _POWER_RE.search(text):
        hints["power_supply"] = True
    if _SPEC_RE.search(text):
        hints["specification"] = True
    if _MODEL_RE.search(text):
        hints["machine_model"] = True
    return hints


def _extraction_text(result: Mapping[str, Any]) -> str:
    """Text already extracted from a file. Used when an older result has no quote hints."""
    parts: List[str] = []
    for values in (result.get("fields") or {}).values():
        if isinstance(values, list):
            parts.extend(str(item.get("value", "")) for item in values if isinstance(item, dict))
    for item in result.get("line_items") or ():
        if isinstance(item, dict):
            parts.extend(str(value) for key, value in item.items() if key != "location" and value not in (None, ""))
    return "\n".join(parts)


def _read_attachments(email: Mapping[str, Any], evidence: _Evidence) -> Tuple[bool, bool, List[Mapping[str, Any]]]:
    """Returns (any file came with the message, a file was not fully read, rows of the parts lists)."""
    results = {str(r["filename"]).casefold(): r for r in email.get("attachment_extractions") or ()}
    names = {n.rsplit("/", 1)[-1].casefold(): n for n in _attachment_names(email)}
    names.update({key: str(r["filename"]) for key, r in results.items()})
    items: List[Mapping[str, Any]] = []
    unread = False
    files = {key: name for key, name in names.items() if not _is_decoration(name, results.get(key))}
    for result in results.values():
        # A scan, a locked file, or a failed read must not fill quote fields.
        if not _extraction_was_read(result):
            continue
        evidence.add_values(result["fields"], "attachment")
        items.extend(result["line_items"][:_MAX_LINE_ITEMS])
        hints = result.get("quote_hints")
        if not isinstance(hints, dict):
            hints = hints_from_text(_extraction_text(result))
        for field in QUOTE_HINT_FIELDS:
            if hints.get(field) is True:
                evidence.add(field, "attachment")
    items = items[:_MAX_LINE_ITEMS]
    evidence.add_line_items(items)
    for key, name in files.items():
        result = results.get(key)
        readable = result is not None and _extraction_was_read(result)
        is_model, is_drawing = bool(_MODEL_FILE_RE.search(name)), bool(_DRAWING_FILE_RE.search(name))
        if result is not None:
            is_model |= result["kind"] in ("step", "iges")
            is_drawing |= result["kind"] in ("dwg", "dxf")
        on_paper = bool(_PAPER_FILE_RE.search(name)) or (result is not None and result["kind"] in ("pdf", "image"))
        if on_paper:
            stem = _reference_key(re.sub(r"\.[a-z]{3,4}$", "", key))
            is_drawing |= bool(_DRAWING_NAME_RE.search(name)) or any(
                len(ref) >= 4 and ref in stem for ref in evidence.drawing_references
            )
        if is_model or is_drawing:
            # The file name can show that a drawing was attached. Tolerance, finish, and
            # thickness are taken from that drawing only when the file was fully read.
            evidence.add_drawing("attachment", is_2d=bool(is_drawing and readable and result.get("status") == "ok"))
        if not readable or result.get("status") != "ok":
            unread = True
    return bool(files), unread, items


def _read_message(text: str, lowered: str, hits: Mapping[str, List[str]], evidence: _Evidence, source: str) -> None:
    """What the field rules cannot see: claims about attachments, the kind of product, "a crane"."""
    for pattern, is_2d in ((_DRAWING_ATTACHED_RE, True), (_MODEL_ATTACHED_RE, False)):
        for m in pattern.finditer(text):
            if not _NOT_YET_RE.search(text[max(0, m.start() - 25):m.end() + 15]):
                # The message says a drawing was sent. That answers "drawing". It does not
                # show that tolerance or thickness was read from the file.
                evidence.add_drawing(source, is_2d=False)
    specific = [k for keywords in hits.values() for k in keywords if k not in GENERIC_KEYWORDS]
    if specific:
        evidence.add("product", source)
    if not evidence.has("quantity"):
        for keyword in specific:
            if not keyword.isascii():
                continue
            m = re.search(rf"{_ARTICLE}{re.escape(keyword)}\b(?!s\b)", lowered)
            if m and not _NOT_THE_ITEM_RE.search(m.group(1)):
                evidence.add("quantity", source)
                break
    if not evidence.has("quantity") and _TONS_RE.search(text):
        evidence.add("quantity", source)
    if _THICKNESS_RE.search(text):
        evidence.add("thickness", source)
    if _MODEL_RE.search(text):
        evidence.add("machine_model", source)
    if _TOOLING_RE.search(text) and not _NOT_YET_RE.search(text):
        evidence.add("tooling", source)
    if _POWER_RE.search(text):
        evidence.add("power_supply", source)
    if not evidence.has("destination"):
        place = _DESTINATION_LABEL_RE.search(text)
        if place:
            evidence.add("destination", source)
    if _SPEC_RE.search(text):
        evidence.add("specification", source)


def _select_rules(category: str, requested: str, evidence: _Evidence) -> str:
    made_to_order = bool(_PARTS_TO_ORDER_RE.search(requested))
    if category == "cnc_machinery":
        return "cnc_machinery" if _MACHINE_TOOL_RE.search(requested) and not made_to_order else "cnc_machined_parts"
    if category in ("sheet_metal", "metal_fabrication", "injection_molding", "spare_parts", "tools"):
        return category
    if category in RULES:
        # "200 pump housings, HT250, per drawing": a part of a pump, not a pump.
        is_part = evidence.has("drawing") and evidence.has("material") and not evidence.counted_as_machines
        return "custom_parts" if is_part or (made_to_order and (evidence.has("drawing") or evidence.has("material"))) else category
    part_like = made_to_order or any(
        evidence.has(f) for f in ("drawing", "material", "tolerance", "surface_finish")
    ) or bool(evidence.drawing_references)
    return "custom_parts" if part_like else "general"


def _why_not_quotable(
    inquiry_type: str, category: str, email: Dict[str, Any], text: str, evidence: _Evidence, has_message: bool
) -> Optional[str]:
    if inquiry_type == "spam":
        return "SPAM"
    if _looks_auto_or_bounce(email):
        return "AUTOMATIC_MESSAGE"
    if inquiry_type in ("marketing", "partnership"):
        return "MARKETING_OR_PARTNERSHIP"
    if inquiry_type in ("quote_follow_up", "order_status", "delivery_inquiry") or _EXISTING_QUOTE_RE.search(text):
        return "EXISTING_QUOTE_OR_ORDER"
    if inquiry_type == "technical_support" and (category != "spare_parts" or _CLAIM_RE.search(text)):
        return "SUPPORT_REQUEST"
    named = any(evidence.has(f) for f in ("product", "part_number", "material", "drawing"))
    wanted = evidence.has("quantity") or bool(_WANTED_RE.search(text))
    if inquiry_type in ("other", "unknown") and not (has_message and named and wanted):
        return "NO_PRODUCT_REQUEST"
    # A subject of "RFQ" alone is not a product request.
    if inquiry_type in ("rfq", "rfq_quote") and not named and not _WANTED_RE.search(text):
        return "NO_PRODUCT_REQUEST"
    return None


def _incomplete_rows(field: str, items: Sequence[Mapping[str, Any]], evidence: _Evidence) -> int:
    """Rows without the value, if other rows have it and the message does not give it for all."""
    if field not in ("quantity", "material") or "email" in evidence.sources.get(field, ()):
        return 0
    with_value = sum(1 for item in items if item.get(field) is not None)
    return len(items) - with_value if with_value else 0


def assess_quote(
    payload: Mapping[str, Any], *, inquiry_type: str, product_category: str
) -> Dict[str, Any]:
    """``missing_fields`` and ``quote_readiness`` of one inquiry."""
    email, crm = _normalize_inquiry_payload(dict(payload))
    subject = _flatten_text(email.get("subject"))[:1_000]
    body = without_own_questions(_flatten_text(email.get("body"))[:_MAX_TEXT])
    notes = _flatten_text(crm.get("notes"))[:_MAX_TEXT]
    language, readable = buyer_language(payload, subject, body or notes)

    evidence = _Evidence()
    any_file, unread, items = _read_attachments(email, evidence)
    for source, text in (("email", f"{subject}\n{body}"), ("crm", notes)):
        if not text.strip():
            continue
        evidence.add_values(_read_text((source, line) for line in text.splitlines()).values, source)
        lowered = text.lower()
        _read_message(text, lowered, find_categories(requested_text(lowered), PRODUCT_KEYWORDS), evidence, source)
    message = f"{subject}\n{body}\n{notes}"

    reason = _why_not_quotable(inquiry_type, product_category, email, message, evidence, bool((subject + body).strip()))
    if reason:
        return _result("not_quotable", 0, [reason], None, [], [], language)

    rule_set = _select_rules(product_category, requested_text(message.lower()), evidence)
    rules = RULES[rule_set]
    evidence.settle()
    if evidence.seller_side_term and "destination" in rules.recommended and not evidence.has("destination"):
        evidence.add("destination", "email")  # the price ends at the seller's port

    missing: List[Dict[str, Any]] = []
    provided: List[str] = []

    def ask(field: str, importance: str, incomplete_rows: int = 0) -> None:
        entry = {
            "field": field,
            "importance": importance,
            "why_it_matters": why_it_matters(field, language),
            "suggested_question": suggested_question(field, language, incomplete_rows=bool(incomplete_rows)),
        }
        if incomplete_rows:
            entry["incomplete_rows"] = incomplete_rows
        missing.append(entry)

    complete = 0
    also_recommended: List[str] = []
    rows_incomplete = False
    for requirement in rules.required:
        options = (requirement,) if isinstance(requirement, str) else requirement
        present = [f for f in options if evidence.has(f)]
        provided.extend(present)
        if not present:
            for field in options:
                ask(field, "required")
            continue
        also_recommended.extend(f for f in options if f not in present)
        rows = _incomplete_rows(options[0], items, evidence)
        if rows:
            rows_incomplete = True
            ask(options[0], "required", rows)
        else:
            complete += 1
    recommended = also_recommended + list(rules.recommended)
    for field in recommended:
        if evidence.has(field):
            provided.append(field)
        else:
            ask(field, "recommended")

    ready = complete == len(rules.required)
    have_recommended = sum(1 for f in recommended if evidence.has(f))
    score = round(REQUIRED_POINTS * complete / len(rules.required) + RECOMMENDED_POINTS * have_recommended / len(recommended))
    reasons = ["REQUIRED_INFO_COMPLETE" if ready else "REQUIRED_INFO_MISSING"]
    if have_recommended < len(recommended):
        reasons.append("RECOMMENDED_INFO_MISSING")
    if rows_incomplete:
        reasons.append("PARTS_LIST_ROWS_INCOMPLETE")
    if unread:
        reasons.append("ATTACHMENT_NOT_FULLY_READ")
    if not any_file and _ATTACHED_RE.search(message):
        reasons.append("MENTIONED_ATTACHMENT_NOT_SEEN")
    if not readable:
        reasons.append("LANGUAGE_NOT_SUPPORTED")
    if not ready:
        score = min(score, REQUIRED_POINTS - 1)
    sources = [
        {"field": f, "sources": sorted(evidence.sources[f])} for f in QUOTE_FIELDS if f in provided
    ]
    return _result("ready" if ready else "needs_info", score, reasons, rule_set, missing, sources, language)


def _result(
    status: str, score: int, reasons: List[str], rule_set: Optional[str], missing: List[Dict[str, Any]],
    provided: List[Dict[str, Any]], language: str,
) -> Dict[str, Any]:
    return {
        "missing_fields": missing,
        "quote_readiness": {
            "status": status,
            "score": score,
            "reasons": reasons,
            "rule_set": rule_set,
            "provided_fields": provided,
            "question_language": language,
        },
    }


# inquiry_triage has coarser types. Where its answer rules out a quote, it wins over the rules.
_TRIAGE_TYPES = {"spam": "spam", "partnership_or_vendor_pitch": "partnership", "support": "technical_support"}


def quote_fields_for(scenario: str, payload: Mapping[str, Any], decision: Mapping[str, Any]) -> Dict[str, Any]:
    """The rule-computed decision fields that go with a backend's decision."""
    if scenario == "inquiry_classification":
        inquiry_type = "spam" if decision["is_spam"] else decision["inquiry_type"]
        category = decision["product_category"]
        if category in ("other", "unknown"):
            category = classify_inquiry(dict(payload))["product_category"]
    else:
        rules = classify_inquiry(dict(payload))
        category = rules["product_category"]
        inquiry_type = _TRIAGE_TYPES.get(decision["inquiry_type"], rules["inquiry_type"])
        if decision["inquiry_type"] == "other":
            inquiry_type = "other"
        if decision["inquiry_type"] == "rfq_quote" and inquiry_type in ("other", "unknown"):
            inquiry_type = "rfq"
    return assess_quote(payload, inquiry_type=inquiry_type, product_category=category)
