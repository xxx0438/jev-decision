"""Rule-based RFQ field extraction (English and Chinese) from text lines and tables.

Deterministic patterns only. A field that the text does not support stays empty; nothing is
guessed. The rules have not been evaluated against a labeled dataset.

Input text is untrusted. Every pattern is linear on a bounded line length, and every returned
value has hidden characters removed and a bounded length.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from .model import FIELD_NAMES, LINE_ITEM_FIELDS, Table
from .safety import strip_invisible

_MAX_LINE = 2_000
_MAX_VALUE = 200

IsFree = Callable[[str, "re.Match[str]"], bool]

# ---------------------------------------------------------------------------
# Vocabulary: labels in running text and column headers in tables
# ---------------------------------------------------------------------------

_LABELS: Dict[str, Tuple[str, ...]] = {
    "part_names": (
        "part name", "part description", "item name", "item description", "product name", "product description",
        "component name", "description of goods", "goods description", "equipment name", "machine name",
        "commodity", "component", "product", "part",
        "零件名称", "产品名称", "部件名称", "物料名称", "货物名称", "商品名称", "设备名称", "配件名称", "品名", "名称",
    ),
    "part_numbers": (
        "part no", "part number", "part #", "p/n", "oem no", "oem number", "oem part number", "item code",
        "article no", "article number", "material no", "material number", "sku",
        "零件号", "配件号", "件号", "料号", "物料编码", "物料编号", "物料号", "产品编号", "零件编号",
    ),
    "materials": (
        "material grade", "material specification", "material spec", "raw material", "material",
        "材料牌号", "材质要求", "原材料", "材质", "材料", "牌号",
    ),
    "quantities": (
        "estimated annual usage", "annual quantity", "annual volume", "annual usage", "annual demand", "order quantity",
        "monthly quantity", "monthly volume", "monthly usage", "monthly demand", "月用量", "月需求量", "每月数量",
        "order qty", "quantity required", "required quantity", "required qty", "total quantity", "total qty",
        "batch size", "lot size", "quantity", "qty", "q'ty", "eau",
        "采购数量", "订购数量", "需求数量", "订单数量", "年需求量", "年用量", "需求量", "数量", "批量",
    ),
    "tolerances": (
        "general tolerance", "dimensional tolerance", "tolerance",
        "未注公差", "尺寸公差", "公差要求", "一般公差", "公差",
    ),
    "surface_finishes": (
        "surface finish", "surface treatment", "surface roughness", "surface coating", "surface", "finishing",
        "finish", "roughness", "coating",
        "表面处理要求", "表面处理", "表面粗糙度", "表面要求", "粗糙度", "涂层",
    ),
    "drawings": (
        "drawing no", "drawing number", "drawing ref", "drawing reference", "reference drawing", "drawing",
        "dwg no", "dwg number", "dwg", "drg no",
        "零件图号", "产品图号", "图纸编号", "图纸号", "图号", "图纸",
    ),
    "delivery_dates": (
        "required delivery date", "requested delivery date", "target delivery date", "delivery date",
        "delivery time", "delivery required", "delivery deadline", "required by", "needed by", "need by",
        "deliver by", "ship by", "ship date", "shipment date", "required date", "target date of delivery",
        "required lead time", "lead time", "eta", "delivery",
        "要求交货日期", "交货日期", "交付日期", "要求交期", "交货时间", "交货期", "到货日期", "到货时间",
        "需求日期", "发货日期", "交期",
    ),
    "destinations": (
        "final destination", "destination port", "port of destination", "port of discharge", "discharge port",
        "destination country", "destination", "place of delivery", "delivery address", "delivery location",
        "delivery place", "ship to", "deliver to", "shipping address", "port",
        "目的港", "目的国", "目的地", "卸货港", "交货地点", "交货地址", "收货地址", "送货地址", "到货地",
    ),
    "incoterms": (
        "incoterms", "incoterm", "trade terms", "trade term", "delivery terms", "terms of delivery",
        "price terms", "price term", "shipping terms",
        "贸易术语", "贸易条款", "贸易方式", "价格条款", "价格术语", "交货条款",
    ),
    "certifications": (
        "required certificates", "required certifications", "certification required", "certifications",
        "certification", "certificates", "certificate", "quality standard", "compliance",
        "认证要求", "质量认证", "体系认证", "资质证书", "认证", "证书",
    ),
}

# Table headers only. "ignore" columns are recognized so they are not mistaken for data columns.
_HEADER_ONLY: Dict[str, Tuple[str, ...]] = {
    "part_name": ("name", "description", "item", "items", "products", "parts", "goods", "equipment", "machine",
                  "零件", "产品", "物料描述", "描述", "设备", "货物", "部件", "配件"),
    "part_number": ("part", "part no.", "item no", "item number", "model", "model no", "code", "型号", "编码", "编号"),
    "unit": ("unit", "uom", "units", "u/m", "单位", "计量单位"),
    "specification": ("specification", "specifications", "spec", "size", "dimension", "dimensions", "dim",
                      "规格", "规格型号", "尺寸", "外形尺寸", "技术参数", "参数"),
    "quantity": ("quantities", "pcs", "件数", "台数", "采购量", "总数量", "总数", "合计数量"),
    "drawing": ("drawings", "drawing file", "cad file", "图纸文件"),
    "ignore": ("no", "#", "s/n", "sn", "s no", "sr no", "sl no", "line no", "serial no", "order no", "po no", "pos", "position", "line", "index", "序号", "项次", "行号",
               "unit price", "price", "total price", "amount", "total", "currency", "target price", "目标价",
               "单价", "总价", "金额", "价格", "remark", "remarks", "note", "notes", "comment", "comments",
               "备注", "说明", "weight", "重量", "单重", "总重", "rev", "revision", "版本", "picture", "photo",
               "图片", "hs code", "海关编码", "brand", "品牌"),
}
_LABEL_TO_COLUMN = {
    "part_names": "part_name", "part_numbers": "part_number", "materials": "material",
    "quantities": "quantity", "tolerances": "tolerance", "surface_finishes": "surface_finish",
    "drawings": "drawing", "delivery_dates": "delivery_date", "destinations": "destination",
    "incoterms": "ignore", "certifications": "ignore",
}
_COLUMN_TO_LABEL = {
    "part_name": "part_names", "part_number": "part_numbers", "material": "materials",
    "tolerance": "tolerances", "surface_finish": "surface_finishes", "drawing": "drawings",
    "delivery_date": "delivery_dates", "destination": "destinations",
}
# A table is a parts list only if one of these columns is present.
_ITEM_COLUMNS = {"part_name", "part_number", "drawing", "material"}


def _header_map() -> Dict[str, str]:
    table: Dict[str, str] = {}
    for column, words in _HEADER_ONLY.items():
        for word in words:
            table[_header_key(word)] = column
    for label, words in _LABELS.items():
        for word in words:
            table.setdefault(_header_key(word), _LABEL_TO_COLUMN[label])
    return table


def _header_key(text: str) -> str:
    text = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text.lower())
    text = re.sub(r"[.:*_\-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_HEADERS = _header_map()

# Values that say "not given here".
_PLACEHOLDER_RE = re.compile(
    r"^(?:n\.?/?a\.?|nil|none|tbd|tbc|tba|to be (?:confirmed|advised|determined|discussed)|unknown|-+|/+|\?+|x+|"
    r"(?:as |see |per |according to |refer to )+(?:the )?(?:attached |attachment|drawings?|dwg|spec|bom|below|above).{0,40}|"
    r"attached|your (?:best|standard).{0,40}|please (?:advise|confirm|quote|suggest|recommend).{0,60}|"
    r"what|which|how .{0,40}|what .{0,40}|"
    r"无|待定|待确认|未定|见图(?:纸)?|详见图纸|按图(?:纸)?(?:要求)?|见附件|如图|什么.{0,10}|多少.{0,10}|请.{0,20})\s*[?.!]?$",
    re.IGNORECASE,
)
_UNTICKED_RE = re.compile(r"(?:\[\s?\]|[☐□])\s?$")
# "ISO 9001 is not required"
_NEGATION_AFTER_RE = re.compile(
    r"\s?(?:(?:is|are|was)\s)?(?:not|n't|no longer)\s(?:\w+\s)?(?:required|needed|necessary|requested)|\s?(?:不需要|不要求|不用|无需|非必须)", re.I
)
_NEGATION_BEFORE_RE = re.compile(
    r"(?:(?<!part\s)(?<!item\s)(?<!drawing\s)(?<!order\s)(?<!serial\s)(?<!material\s)\b(?:no|not|without|never)\s+(?:\w+\s+){0,2}"
    r"|n't\s+(?:\w+\s+){0,2}|不需要?|无需|无|不要|不用|未|\[\s?\]\s?|[☐□]\s?)$",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_UNIT_WORDS: Dict[str, Tuple[str, ...]] = {
    "pcs": ("pcs", "pc", "pieces", "piece", "ea", "each", "nos", "件", "个", "只", "支", "根", "片", "块", "条", "枚"),
    "set": ("sets", "set", "kits", "kit", "套", "副"),
    "unit": ("units", "unit", "台", "辆", "部"),
    "pair": ("pairs", "pair", "对", "双"),
    "lot": ("lots", "lot", "batches", "batch"),
    "roll": ("rolls", "roll", "卷"),
    "kg": ("kgs", "kg", "公斤", "千克"),
    "lb": ("lbs", "lb", "磅"),
    "t": ("tonnes", "tonne", "tons", "ton", "mt", "t", "吨"),
    "m": ("meters", "metres", "meter", "metre", "m", "米"),
    "in": ("inches", "inch", "英寸", "吋"),
    "m2": ("sqm", "m2", "平方米"),
}
_UNIT_OF = {word: unit for unit, words in _UNIT_WORDS.items() for word in words}
_MAX_QUANTITY = 1_000_000_000  # a longer number is an order or part number
# In running text a weight or a length is usually a dimension, and "2 lots" is usually a shipping plan.
_COUNT_UNITS = [w for unit in ("pcs", "set", "unit", "pair", "roll") for w in _UNIT_WORDS[unit]]
_MEASURED_UNITS = frozenset({"kg", "lb", "t", "m", "in", "m2"})  # "1.000 kg" may be one kilogram or one thousand
# A parenthetical or slash conversion is the same quantity in the other unit system, not a second order.
_CONVERSION_PAIR = frozenset({
    frozenset({"lb", "kg"}), frozenset({"lb", "t"}),
    frozenset({"in", "m"}), frozenset({"in", "m2"}),
})
_CONVERSION_GAP_RE = re.compile(r"^\s*(?:\(|/|约|approx\.?|approximately)\s*$", re.IGNORECASE)


def _alternatives(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=lambda w: (-len(w), w)))


# "1.000 pcs" is one thousand pieces in most of Europe, and nobody orders a thousandth of a piece.
_MULTIPLIER = r"k\b|thousand\b|million\b|mio\b|hundred\b|dozens?\b|[千万]"
_MULTIPLIERS = {"万": 10_000, "million": 1_000_000, "mio": 1_000_000, "hundred": 100, "dozen": 12, "dozens": 12}
# "1.234,56" and "1,234.56" are one number. A thousands group is not read when a decimal part follows.
_COUNT_NUMBER = (
    r"\d{1,3}(?:\.\d{3})+,\d+"
    r"|\d{1,3}(?:,\d{3})+\.\d+"
    r"|\d{1,3}(?:[,.]\d{3})+(?![,.\d])"
    r"|\d+(?:\.\d+|,\d{1,2}(?!\d))?"
)
_COUNT_UNIT = (
    rf"(?:(?:{_alternatives(w for w in _COUNT_UNITS if w.isascii())})(?![A-Za-z0-9])"
    # "2个月" is two months, and "2个20尺柜" is two containers.
    rf"|(?:{_alternatives(w for w in _COUNT_UNITS if not w.isascii())})"
    r"(?!月|工作日|小时|星期|周|人|国|分|门|型号|规格|问题|项目|方面|(?:螺纹|螺栓|螺丝|通|沉|盲|圆|安装|定位|腰)?孔|槽|齿|\s?\d{2}\s?(?:尺|呎|英尺|HQ|GP|')))"
)
_COUNT_RE = re.compile(
    rf"(?<![A-Za-z0-9_.,/#\-])(?:(?P<low>{_COUNT_NUMBER})\s?(?:[\-–—~至到]|to)\s?)?"
    rf"(?P<num>{_COUNT_NUMBER})\s*(?P<k>{_MULTIPLIER})?\s*(?P<unit>{_COUNT_UNIT})",
    re.IGNORECASE,
)
# "20 pcs per carton" describes the packing, not the order.
_PACKING_RE = re.compile(r"\s*(?:/|per|in (?:a|each|one|every))\s*(?:carton|ctn|box|pallet|bag|package|pkg|pack|case|crate|container|箱|托|包|盒|袋)", re.I)
# "MOQ 1000 pcs" is the seller's minimum, "USD 12 each" a price, "每箱20件" packing, "3 x 500 pcs" a product.
_NOT_ORDERED_RE = re.compile(
    r"(?:\bmoq|minimum(?:\s+order)?(?:\s+quantity|\s+qty)?|\bmin\.?|起订量|起订)\s?(?:is|of|:|为|是)?\s*$"
    r"|(?:\b(?:usd|eur|rmb|cny|gbp)|us\$|[$€¥£])\s*$|每[箱托包盒袋桶捆]\s*(?:装)?\s*$|\d\s?[x×*]\s?$", re.IGNORECASE
)
_CJK_COUNT_RE = re.compile(
    r"(?<![零〇一二两三四五六七八九十百千万\d每这那第任某同])(?:(?P<num>[零〇一二两三四五六七八九十百千万]{1,9})(?P<unit>台|套|辆|件)"
    r"|(?P<large>[零〇一二两三四五六七八九]?[十百千万][零〇一二两三四五六七八九十百千万]{0,7})(?P<piece>个|只|支|根|片|块|条)(?!月|型号|问题))"
)
_CJK_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
_CJK_POWERS = {"十": 10, "百": 100, "千": 1_000, "万": 10_000}
_ANY_QUANTITY_RE = re.compile(
    rf"(?P<num>{_COUNT_NUMBER})\s*(?P<k>{_MULTIPLIER})?\s*(?P<unit>{_alternatives(_UNIT_OF)})?(?![A-Za-z0-9])", re.IGNORECASE
)
_ABOUT_RE = re.compile(r"(?:about|approx\.?|approximately|around|ca\.?|circa|total|[~≈]|大约|约|共|合计)\s*:?\s*", re.IGNORECASE)
_NOT_A_COUNT_RE = re.compile(
    r"\s*(?:weeks?|days?|months?|years?|hours?|hrs?|percent|%|mm|cm|inch|kw|hp|hz|bar|usd|eur|rmb|containers?|pallets?|boxes|cartons?|crates?|fcl"
    r"|[$€¥°\"]|[x×*]\s?\d|周|天|个?月|年|小时|毫米|元|柜|托|箱)", re.IGNORECASE
)
_RANGE_END_RE = re.compile(
    rf"\s?(?:[\-–—~至到]|to)\s?(?:{_COUNT_NUMBER})\s*(?P<unit>{_alternatives(_UNIT_OF)})(?![A-Za-z0-9])", re.IGNORECASE
)
_QTY_WORD_RE = re.compile(
    r"(?<![A-Za-z])(?:qty|q'ty|quantity)\.?\s+(?P<list>\d[\d./ *×x~–\-]{0,40}(?:,\d{3})*\s*[A-Za-z]{0,7})",
    re.IGNORECASE,
)
_MOQ_AFTER_RE = re.compile(r"\s*\(?\s*(?:moq|minimum|min\.?)\b(?!\s*\d)", re.IGNORECASE)
_MOQ_BEFORE_RE = re.compile(
    r"\b(?:moq|minimum|min\.?|at least|less than|not less than|no less than)\b|起订|至少|不少于",
    re.IGNORECASE,
)
_PACK_QTY_BEFORE_RE = re.compile(
    r"\b(?:pack(?:age|aging)?|spq|mpq|carton|case|inner|outer|master|sales\s+unit|unit\s+pack|per\s+carton)\b|包装",
    re.IGNORECASE,
)
# "3 x 500 pcs", "3*500 pcs", "5 boxes x 100 pcs": a pack, not an order quantity.
_PACK_TIMES_RE = re.compile(
    r"(?<![A-Za-z0-9])\d[\d,.]*\s*(?:(?:boxes|box|cartons|carton|ctns?|cases|case|bags|bag|packs|pack|crates|crate|pallets|pallet|skids|skid)\s+)?"
    r"(?:[x×*]|@)\s*\d[\d,.]*",
    re.IGNORECASE,
)
_PACK_SIZE_BEFORE_RE = re.compile(
    r"(?:boxes|box|cartons|carton|ctns?|cases|case|bags|bag|packs|pack|crates|crate|pallets|pallet|skids|skid)\s*(?:of|@|[x×*])\s*$",
    re.IGNORECASE,
)
_CONTAINER_NOUNS = frozenset(
    "box boxes carton cartons ctn ctns case cases bag bags pack packs crate crates pallet pallets skid skids".split()
)
# "Pack size 50 pcs", "Inner: 10 pcs", "Case pack 24 ea": packaging, not the order.
_PACK_CONTEXT_RE = re.compile(
    r"(?:pack(?:ing)?\s*size|case\s*pack|inner(?:\s*pack)?|outer(?:\s*pack)?|qty\s*per\s*set|per\s*set)\s*:?\s*$",
    re.IGNORECASE,
)
_PER_SET_AFTER_RE = re.compile(r"\s*(?:/|per)\s*(?:set|assy|assembly|machine)\b|\s*每套", re.IGNORECASE)
_LATER_QTY_RE = re.compile(
    r"(?:qty|quantity)\.?\s*:?\s*(?P<num>\d[\d,.]*)\s*(?P<unit>pcs|pc|pieces|sets|set|units|unit)?",
    re.IGNORECASE,
)
# "need 10 000 pcs". Without the word before it, "10 500 pcs" may be item 10 of a list, 500 pieces.
_SPACED_THOUSANDS_RE = re.compile(
    r"(?P<before>^|\b(?:needs?|requires?|wants?|quote|orders?|ordering|buy|purchase|about|approx\.?|around|of|for|supply|total|qty|quantity)\s*:?\s)"
    r"(?P<num>\d{1,3}(?:\s\d{3})+)(?!\d)(?=\s?(?P<unit>[^\W\d_]{1,6}))",
    re.IGNORECASE,
)
_SPACE_BEFORE_COUNT_RE = re.compile(r"(?<![\w.,])\d{1,3}(?:\s\d{3})*\s$")
_SIZE_OR_ITEM_RE = re.compile(
    r"(?:(?<![A-Za-z])(?:x|item|pos|position|no|nr|line|size|length|len|l|z|teeth|od|id)\.?|[×*ØøφΦ=#])\s?[:#=]?\s?\d{1,3}\s$", re.IGNORECASE
)
# Price breaks: "1000/5000/10000 pcs"
_QUANTITY_LIST_RE = re.compile(
    rf"(?P<list>\d[\d,]{{0,12}}(?:\s?/\s?\d[\d,]{{0,12}}){{1,9}})\s?(?P<unit>{_alternatives(_UNIT_OF)})?(?![A-Za-z0-9])", re.IGNORECASE
)
_PRICE_BREAKS_RE = re.compile(
    rf"(?<![\w./\-])(?P<list>\d[\d,]{{0,12}}(?:\s?/\s?\d[\d,]{{0,12}}){{1,9}})\s?(?P<unit>{_COUNT_UNIT})", re.IGNORECASE
)
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), start=1)} | {"twenty": 20, "fifty": 50}
# "need 3 crawler excavators": a request verb, a number, and a noun phrase without a counting unit.
_REQUEST_COUNT_RE = re.compile(
    r"\b(?:need|needs|require|requires|want|buy|purchase|order|quote|supply|quotation for|price for|offer for|"
    r"looking for|interested in)\s+(?:(?:a|your)\s+(?:quote|quotation|price|offer)\s+for\s+)?(?:about\s+|around\s+)?"
    rf"(?P<num>{_NUMBER}|{_alternatives(_NUMBER_WORDS)})\s+"
    r"(?:\d+(?:\.\d+)?[\s\-]?(?:tons?|tonnes?|t|kw|hp|kva|mm|cm|m|m3|cbm|l|liters?|inch)\s+)?(?P<rest>[A-Za-z][^\n,.;:()]{2,80})",
    re.IGNORECASE,
)
# "4140 steel shafts": a grade, not a quantity.
_GRADE_NUMBERS = frozenset(
    "201 202 301 302 303 304 305 309 310 316 317 321 347 403 409 410 416 420 430 431 440 630 904 "
    "1018 1020 1040 1045 1050 1060 1070 1095 1100 1117 1144 1215 2011 2014 2017 2024 3003 4130 4140 4142 4150 4340 "
    "5052 5083 5086 5140 5160 5754 6005 6060 6061 6063 6082 6150 7005 7050 7075 8620 9310 52100".split()
)
_GRADE_NOUN_RE = re.compile(
    r"\s*(?:-?T\d|stainless|steel|alloy|alumin|series|grade|bar|plate|sheet|tub|pipe|rod|round|coil|ss\b)", re.IGNORECASE
)
_BEARING_RE = re.compile(r"\d{4,5}\s(?:\w+\s)?bearings?\b", re.IGNORECASE)
# "Tel: +49 40 1234 pcs" and "Our stock is 200 pcs" are not order quantities.
_PHONE_BEFORE_RE = re.compile(
    r"(?:\b(?:tel|phone|fax|mobile|cell)\b|电话|手机|传真)\s*[:：.]?\s*[+\d\s().\-]{0,40}"
    r"(?:\s*(?:ext|extension|x)\.?\s*\d{0,6})?\s*$", re.IGNORECASE
)
_STOCK_BEFORE_RE = re.compile(r"\b(?:stock|inventory|on hand|in stock)\b|库存|现货", re.IGNORECASE)
_REQUEST_VERB_RE = re.compile(
    r"\b(?:need|quote|order|buy|purchase|require|want|supply)\b|请报|需要|采购|订购", re.IGNORECASE
)
_MEASURE_WORDS = frozenset(
    "micron microns foot watt watts gsm mesh gallon gallons liter liters litre litres psi degree degrees ohm amp amps cc "
    "mm cm m km inch inches in ft feet kg kgs g lb lbs t ton tons tonne tonnes hp kw v volt hz rpm bar mpa day days "
    "week weeks month months year years hour hours minute minutes percent axis phase more other different of".split()
)

_PHRASE_STOP = frozenset(
    "for with in to at per by from as and or please on of made material which that is are will we our your "
    "fob cif cfr exw ddp dap fca cpt cip delivery including need needed required according within before "
    "the a an using used total monthly annually yearly each sent attached enclosed shown listed mentioned described based "
    "delivered shipped ordered requested quoted asap urgently immediately today now if when can could would should have has "
    "do does but because since so then also not no i they it this these those there here packed".split()
)
_GENERIC_NOUNS = frozenset(
    "part parts item items piece pieces product products unit units sample samples order orders set sets lot lots "
    "quantity more only first trial batch goods same following below above attached new quote price".split()
)
_CJK_PHRASE_END_RE = re.compile(
    r"请|用于|需要|要求|材质|材料|报价|的价格|的报价|价格|交货|交期|数量|采用|包括|以及|规格|图纸|，|。|FOB|CIF|EXW|DDP|CFR"
)

_MATERIAL_RE = re.compile(
    r"""(?<![A-Za-z0-9.\-/])(?:
      (?:A[lL](?:uminum|uminium)?[\s\-]?)?(?:2024|5052|5083|5754|6060|6061|6063|6082|7050|7075)[\s\-]?T\d{1,4}
    | A[lL][\s\-]?(?:10[567]0|1100|2024|3003|5052|5083|5754|6060|6061|6063|6082|7075)
    | (?:AISI|SAE|ASTM|SUS|SS)[\s\-]?(?:A\s?)?\d{2,4}[A-Z]{0,2}
    | (?:304|316|321|303|310S|409L?|410|420|430|440C|201|202)L?\s?(?:stainless(?:\ssteel)?|不锈钢)
    | 304L|316L|316Ti
    | Q(?:195|215|235|245|345|355|390|420|460|500|550|690)[A-E]?
    | S(?:185|235|275|355|420|450|460|500|550|690|700|890|960)(?:JR|J0|J2|K2|MC|ML|NL|QL1?|[MNQ])?(?:\+[A-Z]{1,2})?
    | (?:20|35|40|45|50|65)\s?(?:\#\s?钢?|号钢)
    | (?:20|35|40|42)Cr(?:Mn)?(?:Mo|Ti|Ni)*(?:4|A)?
    | GCr15|65Mn|60Si2Mn|Cr12(?:MoV)?|38CrMoAl|SPCC|SPCD|SPHC|SECC|SGCC|DC0[1-6]|CK45|C45E?
    | 1\.4[0-9]{3}
    | HT\s?(?:150|200|250|300|350)|QT\s?\d{3}-\d{1,2}|ZG\s?\d{3}(?:-\d{3})?
    | (?:EN-)?GJ[LS]-\d{3}(?:-\d{1,2})?|GGG-?\d{2}
    | ADC\s?(?:10|12)|A3(?:56|80|83)|AlSi\d{1,2}Mg(?:Cu)?|ZL\s?10\d|Zamak\s?\d
    | H(?:59|62|65|68)|HPb59-1|CuZn\d{2}(?:Pb\d)?|C(?:11000|26000|36000|93200)
    | Ti-?6Al-?4V|TC4|17-4\s?PH|Inconel\s?\d{3}|Hastelloy\s?[A-Z]-?\d{1,3}
    | NM\s?(?:360|400|450|500)|Hardox\s?\d{3}|SKD\s?\d{2}|NAK80|S136
    | PA\s?(?:6T|66|46|12|6)(?:\s?[\-+/]?\s?(?:GF|CF)\s?\d{1,2}%?)?
    | PC/ABS|ABS(?:/PC)?|POM(?:-[CH])?|PEEK|PMMA|PBT(?:\s?[\-+]?\s?GF\s?\d{2})?|PTFE|PPS|PVDF|UHMW-?(?:PE)?
    | HDPE|LDPE|TPE|TPU|TPV|EPDM|NBR|FKM
    )(?![A-Za-z0-9])""",
    re.VERBOSE,
)
_MATERIAL_WORD_RE = re.compile(
    r"""(?<![A-Za-z])(?:
      (?:(?:AISI|grade)\s?)?(?:\d{3}L?\s)?stainless[\s\-]steel(?:\s(?:AISI\s?|SUS\s?|grade\s)?\d{3}L?(?![\d\w]))?
    | (?:carbon|mild|alloy|tool|spring|cast|galvani[sz]ed|structural|high[\s\-]tensile|manganese|wear[\s\-]resistant|cold[\s\-]rolled|hot[\s\-]rolled)\ssteel
    | (?:\d{4}(?:-?T\d{1,3})?\s)?alumin(?:i)?um(?:\salloy)?(?:\s\d{4}(?:[\s\-]?T\d{1,3})?)?
    | (?:AISI\s?|SAE\s?)?(?:1018|1020|1045|4130|4140|4142|4150|4340|8620)\s(?:steel|alloy)
    | (?:ductile|gr[ae]y|nodular|malleable|cast)\s(?:cast\s)?iron
    | brass|bronze|copper|titanium(?:\salloy)?|zinc\salloy|magnesium\salloy
    | polypropylene|polycarbonate|polyethylene|polyamide|nylon(?:\s?\d{1,2})?|acetal|delrin|acrylic|teflon|silicone(?:\srubber)?
    )(?![A-Za-z])""",
    re.VERBOSE | re.IGNORECASE,
)
_MATERIAL_CJK_RE = re.compile(
    r"(?:\d{3}L?)?不锈钢(?:\s?(?:SUS)?\d{3}L?)?|碳素?钢|合金钢|铸钢|球墨铸铁|灰铸铁|铸铁|(?:\d{4})?铝合金(?:\s?\d{4}(?:-?T\d{1,3})?)?|"
    r"铝型材|铝板|黄铜|紫铜|青铜|钛合金|锌合金|镀锌板|冷轧板|热轧板|弹簧钢|工具钢|高锰钢|耐磨钢|"
    r"尼龙(?:\s?\d{1,2})?|亚克力|聚丙烯|聚碳酸酯|橡胶|硅胶"
)

_FINISH_RE = re.compile(
    r"""(?<![A-Za-z])(?:
      (?:(?:hard|black|clear|natural|type\s(?:II|III))\s){0,2}anodi[sz](?:ed|ing|e)(?:\s(?:black|clear|natural|silver|red|blue))?
    | powder[\s\-]coat(?:ed|ing)?|e-?coat(?:ed|ing)?|electrophoresis
    | (?:hot[\s\-]dip(?:ped)?\s)?galvani[sz](?:ed|ing)
    | (?:(?:electroless|zinc|nickel|chrome|tin|silver|gold|hard\schrome|zinc[\s\-]nickel)[\s\-])plat(?:ed|ing)
    | black[\s\-]oxide|phosphat(?:ed|ing)|passivat(?:ed|ion)
    | (?:mirror[\s\-]|electro[\s\-]?)?polish(?:ed|ing)|brushed
    | (?:sand|bead|shot)[\s\-]?blast(?:ed|ing)|painted|painting|primer
    | RAL\s?\d{4}|VDI\s?\d{2}|SPI[\s\-][ABCD]-?\d|MT-?\d{5}
    | R[az]\s?[<≤]?\s?\d{1,3}(?:[.,]\d{1,2})?(?!\d|\.\d|,\d)(?:\s?(?:μm|um|µm))?
    )(?![A-Za-z0-9])""",
    re.VERBOSE | re.IGNORECASE,
)
_FINISH_CJK_RE = re.compile(
    r"(?:黑色|本色|银色|硬质)?阳极氧化|粉末喷涂|静电喷涂|喷粉|喷塑|烤漆|喷漆|电泳|热镀锌|热浸锌|电镀锌|镀锌(?!板)|镀镍|镀铬|化学镍|电镀|"
    r"发黑|发蓝|钝化|镜面抛光|抛光|拉丝|喷砂|喷丸|抛丸|磷化"
)

_TOLERANCE_RE = re.compile(
    r"""(?:
      (?:±|\+\s?/\s?-)\s?\d{1,3}(?:[.,]\d{1,4})?(?!\d|\.\d|,\d|\s?(?:%|°?[CF]\b|kg|g\b|bar|V\b|MPa|Hz|rpm|days?\b|pcs|件|天))
        (?:\s?(?:mm|cm|μm|um|inch|in\b|"|°))?
    | (?<![\w.,+\-])(?:[+\-]\s?\d{1,2}(?:[.,]\d{1,4})?|0)\s?/\s?(?:[+\-]\s?\d{1,2}(?:[.,]\d{1,4})?|0)(?![\w.,]*\d)(?:\s?mm)?
    | (?:DIN\s?)?ISO\s?2768(?:[\s\-]{0,3}[fmcv][HKL]?\b)?
    | GB/?T\s?1804(?:[\s\-]{0,3}[fmcv]\b)?
    | DIN\s?(?:16742|16901)(?:[\s\-]{0,3}TG\s?\d)?
    | (?<![A-Za-z0-9])IT\s?(?:[5-9]|1[0-8])(?![A-Za-z0-9])
    | (?<![A-Za-z0-9])[A-Z]{1,2}\d{1,2}/[a-z]{1,2}\d{1,2}(?![A-Za-z0-9])
    )""",
    re.VERBOSE,
)

_CAD_FILE_RE = re.compile(
    r"(?<![\w\-./])[\w\-\u4e00-\u9fff][\w\-.\u4e00-\u9fff]{0,80}\.(?:step|stp|igs|iges|dxf|dwg|sldprt|sldasm|x_t|prt|ipt|pdf)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_DRAWING_WORD_RE = re.compile(r"draw(?:ing)?|dwg|drw|sketch|图", re.IGNORECASE)
_DRAWING_REF_RE = re.compile(
    r"(?:\b(?:drawing|dwg|drg)s?\.?\s*(?:no|number|ref)?\.?\s*[:#]?\s*|图(?:纸|号)\s*[:#]?\s*)"
    r"(?P<ref>(?=[A-Za-z0-9\-_./]{0,40}\d)[A-Za-z0-9][A-Za-z0-9\-_./]{2,40}(?:\s?(?:rev\.?\s?[A-Z0-9]{1,3}))?)",
    re.IGNORECASE,
)
_PART_NUMBER_RE = re.compile(
    r"(?:\b(?:part|oem|article|item code)\s?(?:no\b\.?|numbers?|nr\b\.?|#)?\s?[:#]?\s*|(?:零件号|配件号|件号|料号|OEM号)\s*[:#]?\s*)"
    r"(?P<ref>(?=[A-Za-z0-9\-_./]{0,30}\d{2})[A-Za-z0-9][A-Za-z0-9\-_./]{4,30})",
    re.IGNORECASE,
)
_REFERENCE_RE = re.compile(r"(?=[A-Za-z0-9\-_./]{0,60}\d)[A-Za-z0-9][A-Za-z0-9\-_./]{1,60}(?:\s?rev\.?\s?[A-Z0-9]{1,3})?", re.I)

_INCOTERM_RE = re.compile(
    r"(?<![A-Za-z])(?P<term>EXW|FCA|FAS|FOB|CFR|CNF|C&F|CIF|CPT|CIP|DAP|DPU|DAT|DDP|DDU|(?i:fob|cif|exw|ddp|ddu|cfr))(?![A-Za-z])"
    r"(?!\s?(?:Part\b|§|\d{2,3}[.\s])|\s(?i:clean\w*|system|skid|station|unit|process))"  # "21 CFR Part 177", "CIP cleaning"
)
# Under C and D terms the named place is the buyer's side. Under E and F terms it is the seller's.
_DESTINATION_TERMS = frozenset({"CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DAT", "DDP", "DDU"})
_PLACE = (
    r"(?:St\.\s)?[A-Z][A-Za-z']{2,}(?:[ \-](?:(?:de|da|do|del|la|es|el|al|of|am|sur)\s){0,2}[A-Z][A-Za-z']+){0,3}"
    r"(?:,\s?[A-Z][A-Za-z']+(?:\s[A-Z][A-Za-z']+)?)?"
)
_PLACE_RE = re.compile(rf"\s*[:\-]?\s*(?P<place>{_PLACE}|[\u4e00-\u9fff]{{2,8}}?(?=港|报价|价|交|的|[\s,。;:()/.]|$))")
_NOT_PLACES = frozenset(
    "price prices quotation quote terms term incoterms basis port and or including please delivery value cost "
    "价格 报价 条款 价 报 条件".split()
)
_DESTINATION_PHRASE_RE = re.compile(
    r"(?:(?:\b(?i:ship(?:ped|ping|ment)?|deliver(?:ed|y)?|export|dhl|fedex|ups|courier|freight|transport)\s*:?|,)"
    r"\s+to\s+(?i:the\s+)?(?i:port\s+of\s+)?(?!Whom\b|Mr\b|Mrs\b|Ms\b|Dear\b)"
    rf"(?P<en>{_PLACE})"
    r"|(?:发往|运往|运至|运到|出口到|交货到|目的港|目的地|目的国|卸货港)(?:为|是)?\s?(?P<zh>[\u4e00-\u9fff]{2,10}?)(?=[\s,。;:().]|的|港|$))"
)
_AFTER_PLACE_RE = re.compile(
    r"\s(?:by|before|on|within|until|no later than|not later than|latest)\b|\s?\(|\d{4}[\-/.年]"
    r"|,?\s(?:EXW|FCA|FAS|FOB|CFR|CNF|CIF|CPT|CIP|DAP|DPU|DAT|DDP|DDU)\b", re.I
)

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_RE = re.compile(
    rf"""(?<!\d)(?:
      (?P<y1>20\d{{2}})\s?[\-/.年]\s?(?P<m1>\d{{1,2}})\s?[\-/.月]\s?(?P<d1>\d{{1,2}})\s?日?
    | (?P<a2>\d{{1,2}})[\-/.](?P<b2>\d{{1,2}})[\-/.](?P<y2>20\d{{2}})
    | (?P<d3>\d{{1,2}})(?:st|nd|rd|th)?[\s\-]+(?P<m3>{_MONTH})\.?,?[\s\-]+(?P<y3>20\d{{2}})
    | (?P<m4>{_MONTH})\.?\s+(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y4>20\d{{2}})
    | (?P<m5>{_MONTH})\.?\s+(?P<y5>20\d{{2}})
    | (?P<y6>20\d{{2}})\s?年\s?(?P<m6>\d{{1,2}})\s?月(?:\s?(?:底|初|中旬|上旬|下旬))?
    )(?!\d)""",
    re.VERBOSE | re.IGNORECASE,
)
_DURATION_RE = re.compile(
    r"(?<![\w.])\d{1,3}(?:\s?(?:-|to|~|至)\s?\d{1,3})?\s?(?:(?:working|business|calendar)\s)?(?:days?|weeks?|months?)(?![A-Za-z])"
    r"|\d{1,3}(?:\s?[\-~至]\s?\d{1,3})?\s?(?:个)?(?:工作日|天|周|星期|月)(?!\d)",
    re.IGNORECASE,
)
_DELIVERY_CONTEXT_RE = re.compile(
    r"\b(?:deliver(?:y|ed)?|ship(?:ment|ped)?|arriv(?:e|al)|needed|required|lead[\s\-]time)\b"
    r"|\bneed(?:\s(?:it|them|these|this|the parts))?(?=\s(?:by|before)\b)|交期|交货|交付|到货|发货", re.I
)
# "30 days" next to these words is a payment, warranty, or validity period.
_OTHER_PERIOD_RE = re.compile(r"\b(?:payment|pay|net|warranty|valid\w*|deposit)\b|付款|月结|账期|质保|保修|有效", re.I)
# "Quotation required by 20 January" is a deadline for the offer, not for the goods.
_QUOTE_CONTEXT_RE = re.compile(r"\b(?:quot\w*|offers?|rfq|bids?|tenders?|reply|respond|response|prices?)\b|报价|投标|回复", re.I)

_CERTIFICATION_RE = re.compile(
    r"""(?<![A-Za-z0-9])(?:
      ISO\s?/?\s?(?:9001|14001|45001|13485|22000|3834)(?::\s?\d{4})?
    | (?:ISO/?\s?)?(?:IATF|TS)\s?16949(?::\s?\d{4})? | AS\s?9100[A-D]? | EN\s?9100 | NADCAP
    | EN\s?1090(?:-\d)?|EN\s?10204(?:[\s\-]{0,3}(?:type\s?)?[23]\.[12])?
    | RoHS|REACH|ATEX|IECEx|EAC|GOST(?:-R)?|T[ÜU]V|SGS|CCC|SONCAP|SASO|PVoC|INMETRO
    | (?:EPA\s)?Tier\s?[1-5](?:\s(?:Final|Interim|[Ii]))?(?!\s(?:supplier|automotive|customer|manufacturer|vendor|compan|cit))|(?:EU\s)?Stage\s(?:V|IV|IIIA|IIIB)|Euro\s?(?:VI|V|IV|[3-6])
    | PPAP(?:\s[Ll]evel\s?\d)?|FAI
    )(?![A-Za-z0-9])
    | (?:国|欧)[三四五六](?:排放)?
    | 材质证明|材质报告|质保书|第三方检测|出厂检验报告""",
    re.VERBOSE,
)
_CERTIFICATE_WORD_RE = re.compile(
    r"\b(?:mill\s(?:test\s)?certificates?|material\s(?:test\s)?certificates?|certificates?\sof\s(?:origin|conformity|compliance))\b",
    re.IGNORECASE,
)
# Short marks are only certifications next to a word that says so.
_MARK_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<mark>CE|UL|CSA|ETL|FDA|EPA|3C)(?![A-Za-z0-9])\s?"
    r"(?P<after>certif\w*|mark\w*|approv\w*|complian\w*|listed|listing|declaration|认证|标志|证书)?",
)
_MARK_BEFORE_RE = re.compile(r"(?:certif\w*|approv\w*|complian\w*|comply\w*|认证|证书)[^.;\n]{0,25}$", re.I)


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


# NFKC alone would turn "1½" into "11/2", "①100" into "1100", and "10²" into "102".
_KEEP_MEANING_RE = re.compile("([\u2460-\u249b\u24ea-\u24ff\u2776-\u2793])|([\u00bc-\u00be\u2150-\u215e\u2189])|([\u00b2\u00b3\u00b9\u2070-\u2079]+)|[™®©℠]")


def _keep_meaning(m: "re.Match[str]") -> str:
    before = m.string[m.start() - 1] if m.start() else ""
    if m.group(1):  # circled and bracketed list numbers
        number = unicodedata.numeric(m.group(1), None)
        return f" ({int(number)}) " if number is not None else " "
    if m.group(2):
        fraction = unicodedata.normalize("NFKC", m.group(2)).replace("\u2044", "/")
        return f" {fraction}" if before.isdigit() else fraction
    if m.group(3) and before.isdigit():
        return "^" + unicodedata.normalize("NFKC", m.group(3))
    return m.group(3) or ""


def normalize_text(text: str) -> str:
    """NFKC-normalize (full-width to half-width) and drop hidden characters."""
    text = re.sub(r"(?<=\d)，(?=\d{3}(?!\d))", ",", text)  # "1，000"
    text = text.replace("，", ", ").replace("；", "; ").replace("、", ", ")
    return strip_invisible(unicodedata.normalize("NFKC", _KEEP_MEANING_RE.sub(_keep_meaning, text)))


def _clean_value(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" \t,;:|/*•·。").rstrip("-")
    text = re.sub(r"^[-\s]+(?![\d.])", "", text)  # a list dash, but not the sign of "-0.05"
    if text.endswith(".") and not re.search(r"\b(?:No|Ltd|Co|Inc)\.$", text):
        text = text[:-1]
    return text[:_MAX_VALUE].strip()


def _plain_number(raw: str) -> str:
    """"1.234,56" -> "1234.56", "1,234.56" -> "1234.56", "2,5" -> "2.5", "2,500" -> "2500"."""
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d+", raw):
        return raw.replace(".", "").replace(",", ".")
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d+", raw):
        return raw.replace(",", "")
    return re.sub(r",(\d{1,2})$", r".\1", raw).replace(",", "")


def _to_number(raw: str, multiplier: Optional[str] = None) -> Any:
    """"1,200" -> 1200, ("10", "k") -> 10000, ("2", "万") -> 20000, "1.234,56" -> 1234.56."""
    factor = _MULTIPLIERS.get(multiplier.lower(), 1_000) if multiplier else 1
    value = round(float(_plain_number(raw)) * factor, 4)
    return int(value) if value == int(value) else value


def _to_count(raw: str, multiplier: Optional[str] = None) -> Any:
    """A number of pieces. 0 if it cannot be one: "12.50 each" is a price, "03/2027" a date.

    "2,5 pcs" is two and a half. "1.234,56 pcs" is not a whole number of pieces, so it is not a count.
    """
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        raw = raw.replace(".", "")
    number = _to_number(raw, multiplier)
    if re.match(r"0\d", raw):
        return 0
    if isinstance(number, int):
        return number
    if isinstance(number, float) and re.fullmatch(r"\d+,\d{1,2}", raw):
        return number
    return 0


def _join_spaced_thousands(text: str, *, at_start: bool) -> str:
    def join(m: "re.Match[str]") -> str:
        if (not m.group("before") and not at_start) or m.group("unit").lower() not in _UNIT_OF:
            return m.group(0)
        return m.group("before") + re.sub(r"\s", "", m.group("num"))

    return _SPACED_THOUSANDS_RE.sub(join, text)


def _cjk_number(raw: str) -> Optional[int]:
    """"一百二十" -> 120, "一万二千" -> 12000, "三千五" -> 3500. None for "三五" (three to five)."""
    total = section = 0
    digit: Optional[int] = None
    power = 1
    for ch in raw:
        if ch in _CJK_DIGITS:
            if digit:
                return None
            if ch in "零〇":
                power = 1
            digit = _CJK_DIGITS[ch] or None
        elif ch == "万":
            total += (section + (digit or 0) or 1) * 10_000
            section, digit, power = 0, None, 10_000
        else:
            power = _CJK_POWERS[ch]
            section += (1 if digit is None else digit) * power
            digit = None
    if digit and power >= 100:
        digit *= power // 10  # "三千五"
    return total + section + (digit or 0)


def parse_date(text: str) -> Optional[Tuple[str, Optional[str]]]:
    """Return ``(matched text, ISO date or None)``. None means the date is incomplete or ambiguous."""
    m = _DATE_RE.search(text)
    if not m:
        return None
    g = m.groupdict()
    parts: Optional[Tuple[int, int, int]] = None
    if g["y1"]:
        parts = (int(g["y1"]), int(g["m1"]), int(g["d1"]))
    elif g["y2"]:
        a, b = int(g["a2"]), int(g["b2"])
        if a > 12 >= b:
            parts = (int(g["y2"]), b, a)
        elif b > 12 >= a:
            parts = (int(g["y2"]), a, b)
        elif a == b:
            parts = (int(g["y2"]), a, b)
        # Otherwise day and month cannot be told apart.
    elif g["y3"]:
        parts = (int(g["y3"]), _MONTHS[g["m3"][:3].lower()], int(g["d3"]))
    elif g["y4"]:
        parts = (int(g["y4"]), _MONTHS[g["m4"][:3].lower()], int(g["d4"]))
    iso = None
    if parts is not None:
        try:
            iso = date(*parts).isoformat()
        except ValueError:
            return None
    return m.group(0).strip(), iso


# ---------------------------------------------------------------------------
# Collecting values
# ---------------------------------------------------------------------------


class FieldCollector:
    """Ordered, de-duplicated, bounded values per field."""

    def __init__(self, max_values: int) -> None:
        self.values: Dict[str, List[Dict[str, Any]]] = {name: [] for name in FIELD_NAMES}
        self.truncated = False
        self.notes: Set[str] = set()  # warning codes
        self._seen: Dict[str, Set[str]] = {name: set() for name in FIELD_NAMES}
        self._max = max_values

    def add(self, field: str, value: str, location: str, **extra: Any) -> None:
        value = _clean_value(value)
        if not value or _PLACEHOLDER_RE.match(value):
            return
        if "quantity" in extra:  # "2,000 pcs" and "2000 pieces" are the same quantity
            key = f"{extra['quantity']}|{extra['unit']}|{extra['period']}"
        else:
            key = re.sub(r"\s+", "", value).casefold()
        if key in self._seen[field]:
            return
        if len(self.values[field]) >= self._max:
            self.truncated = True
            return
        self._seen[field].add(key)
        self.values[field].append({"value": value, **extra, "location": location})


class _Span(NamedTuple):
    field: str
    begin: int
    end: int


_LABEL_RE = re.compile(
    "(?P<label>" + "|".join(
        (r"(?<![A-Za-z])" if w.isascii() else r"(?<![\u4e00-\u9fff])" if w == "名称" else "")  # not "公司名称"
        + r"[\s_\-]{0,3}".join(re.escape(part) for part in w.split(" "))
        + (r"s?\.?" if w.isascii() else "")
        for w in sorted({w for words in _LABELS.values() for w in words}, key=lambda w: (-len(w), w))
    ) + r")(?:\s(?:required|requirements?|needed))?(?:\s?\([^()]{0,40}\))?"
    r"\s*(?::|=|#\s*:?|(?P<verb>\s(?:is|are|should be|shall be|must be|will be)\s|为|是))\s*",
    re.IGNORECASE,
)


def _label_key(text: str) -> str:
    return re.sub(r"[\s_\-.]", "", text).lower()


_LABEL_FIELD: Dict[str, str] = {}
for _field, _words in _LABELS.items():
    for _word in _words:
        for _form in (_word, _word + "s"):
            _LABEL_FIELD.setdefault(_label_key(_form), _field)

# "Quantity is 500" gives a value; "the part is used in pumps" does not. These fields check the value.
_VERB_FIELDS = frozenset({"quantities", "delivery_dates", "destinations", "tolerances"})
_VALUE_END_RE = re.compile(
    r"[;|\t\n。?]|\s{3,}|\s+(?=[A-Za-z\u4e00-\u9fff]{1,15}\s?:)|(?<!\bNo)\.\s+(?=[A-Z\u4e00-\u9fff])"
)


def _labeled_values(line: str) -> List[Tuple[str, str, int, int]]:
    """Find ``label: value`` pairs, several per line if needed. Returns (field, label text, begin, end) of values."""
    matches = list(_LABEL_RE.finditer(line))
    found: List[Tuple[str, str, int, int]] = []
    for i, m in enumerate(matches):
        field = _LABEL_FIELD.get(_label_key(m.group("label")))
        if field is None or (m.group("verb") and field not in _VERB_FIELDS):
            continue
        limit = matches[i + 1].start() if i + 1 < len(matches) else len(line)
        stop = _VALUE_END_RE.search(line, m.end(), limit)
        end = stop.start() if stop else limit
        if line[m.end():end].strip():
            found.append((field, line[max(0, m.start() - 15):m.end()], m.end(), end))
    return found


def extract_from_lines(lines: Iterable[Tuple[str, str]], out: FieldCollector) -> None:
    pending = ""  # a label on its own line, with the value on the next one
    for location, raw in lines:
        text = normalize_text(raw)
        if pending and ":" not in text:
            text = f"{pending} {text}"
        pending = text.strip() if text.rstrip().endswith(":") and len(text) <= 60 else ""
        begin = 0
        while begin < len(text):
            end = min(begin + _MAX_LINE, len(text))
            if end < len(text):
                space = text.rfind(" ", begin + _MAX_LINE // 2, end)
                end = space if space > 0 else end
            _extract_line(text[begin:end], location, out)
            begin = end


def _extract_line(line: str, location: str, out: FieldCollector) -> None:
    if not line.strip():
        return
    used: List[_Span] = []
    for field, label, begin, end in _labeled_values(line):
        if _add_labeled(field, label, line[begin:end], location, out):
            used.append(_Span(field, begin, end))

    def free(field: str, m: "re.Match[str]") -> bool:
        """Not already covered by a labeled value, and not negated ("no anodizing")."""
        if any(s.field == field and s.begin <= m.start() < s.end for s in used):
            return False
        return not (
            _NEGATION_BEFORE_RE.search(line[max(0, m.start() - 24):m.start()]) or _NEGATION_AFTER_RE.match(line, m.end())
        )

    for pattern in (_MATERIAL_WORD_RE, _MATERIAL_RE, _MATERIAL_CJK_RE):
        for m in pattern.finditer(line):
            if free("materials", m):
                out.add("materials", m.group(0), location)
                used.append(_Span("materials", m.start(), m.end()))
    for pattern in (_FINISH_RE, _FINISH_CJK_RE):
        for m in pattern.finditer(line):
            if free("surface_finishes", m):
                out.add("surface_finishes", m.group(0), location)
    for m in _TOLERANCE_RE.finditer(line):
        if free("tolerances", m):
            out.add("tolerances", m.group(0), location)
    _add_drawings(line, location, out, free)
    for m in _PART_NUMBER_RE.finditer(line):
        if free("part_numbers", m) and not parse_date(m.group("ref")):
            out.add("part_numbers", m.group("ref"), location)
    _add_title(line, location, out)
    _add_quantities(line, location, out, free, [s for s in used if s.field == "materials"])
    _add_incoterms(line, location, out)
    for m in _DESTINATION_PHRASE_RE.finditer(line):
        place = _AFTER_PLACE_RE.split(m.group("en") or m.group("zh"), maxsplit=1)[0]
        if place and free("destinations", m) and place.split()[0].lower() not in _NOT_PLACES:
            out.add("destinations", place, location)
    _add_delivery_phrase(line, location, out, used)
    _add_certifications(line, location, out, free)


def _add_labeled(field: str, label: str, raw: str, location: str, out: FieldCollector) -> bool:
    value = _clean_value(raw)
    if not value or _PLACEHOLDER_RE.match(value):
        return False
    if field == "quantities":
        if re.search(r"per\s*set|/\s*set|pack\s*size|case\s*pack|\binner\b|\bouter\b", label, re.IGNORECASE):
            return False
        if re.search(
            r"\b(?:moq|mpq|spq|minimum|min\.?|pack(?:age|aging)?|carton|case|inner|outer|master|sales\s+unit)\b|起订|包装",
            label,
            re.IGNORECASE,
        ):
            return False  # "Min. order qty" and "Pack qty" are not the order quantity
        if re.search(r"\d\s*(?:pcs|pc|pieces|ea)?\s*\(?\s*(?:minimum|moq|min\.?)\b(?!\s*\d)", raw, re.IGNORECASE):
            return False
        return _add_labeled_quantity(value, location, out, _period_of(label))
    if field == "delivery_dates":
        return _add_delivery(value, location, out)
    if field == "incoterms":
        return _add_incoterms(value, location, out)
    if field == "certifications":
        return _add_labeled_certifications(value, location, out)
    if field in ("drawings", "part_numbers"):
        refs = [m.group(0) for m in _REFERENCE_RE.finditer(value)]
        for ref in refs[:10]:
            out.add(field, ref, location)
        return bool(refs)
    if field == "part_names" and not re.search(r"[A-Za-z]{2}|[\u4e00-\u9fff]", value):
        return False
    if field == "tolerances" and not re.search(r"\d", value):
        return False
    if field == "destinations":
        value = _AFTER_PLACE_RE.split(value, maxsplit=1)[0]
        if re.match(r"[\u4e00-\u9fff]", value):
            value = re.split(r"[,\s]", value)[0]
        value = _clean_value(value)
        if not re.search(r"[A-Za-z]{2}|[\u4e00-\u9fff]{2}", value):
            return False
    if len(value) > 120 and field != "destinations":
        return False  # a sentence, not a value; the patterns below still look at it
    out.add(field, value, location)
    return True


_PERIOD_RE = re.compile(r"^\s*(?:(?:/|per|each|a|every)\s*(?P<en>year|yr|annum|month)|(?P<adv>annually|yearly|monthly)|[/每]\s*(?P<zh>年|月))", re.I)
_PERIODS = {"year": "year", "yr": "year", "annum": "year", "annually": "year", "yearly": "year", "年": "year",
            "month": "month", "monthly": "month", "月": "month"}


_YEARLY_RE = re.compile(r"annual|yearly|\beau\b|per year|/\s?year|年(?:用|需|采购)|/\s?年", re.IGNORECASE)


_MONTHLY_RE = re.compile(r"\bmonthly\b|per month|/\s?month|月(?:用|需|采购)|每月|/\s?月", re.IGNORECASE)


def _period_of(label: str) -> Optional[str]:
    """"Annual usage" -> "year", "Monthly quantity" -> "month"."""
    return "year" if _YEARLY_RE.search(label) else "month" if _MONTHLY_RE.search(label) else None


def _period_after(text: str) -> Optional[str]:
    m = _PERIOD_RE.match(text)
    return _PERIODS[(m.group("en") or m.group("adv") or m.group("zh")).lower()] if m else None


def _add_labeled_quantity(value: str, location: str, out: FieldCollector, period: Optional[str] = None) -> bool:
    if _PACK_TIMES_RE.search(value) or _PACK_CONTEXT_RE.match(value):
        return False  # "4 ctns x 200 pcs" is a pack, not an order of 4 or 200
    value = _join_spaced_thousands(value, at_start=True)
    breaks = _QUANTITY_LIST_RE.match(value)
    if breaks and _add_price_breaks(breaks, location, out, period):
        return True
    counted = _COUNT_RE.match(value)
    if counted and counted.group("low"):
        _add_count(counted, value, location, out, period)
        return True
    found = False
    # A bare number counts only at the start of the value ("same as PO 4500012345" has none there);
    # later numbers need a unit ("500 pcs, then 1000 pcs").
    lead = _ABOUT_RE.match(value)
    start = lead.end() if lead else 0
    previous_unit = None
    previous_end = 0
    for i, m in enumerate(_ANY_QUANTITY_RE.finditer(value)):
        if not m.group("unit") and (m.start() != start or _NOT_A_COUNT_RE.match(value, m.end())):
            continue
        if _NOT_ORDERED_RE.search(value[:m.start()]) or _PACKING_RE.match(value, m.end()):
            continue
        in_range = None if m.group("unit") else _RANGE_END_RE.match(value, m.end())  # "20-25 tons"
        unit = _UNIT_OF.get(((m if in_range is None else in_range).group("unit") or "").lower())
        if (
            previous_unit and unit and frozenset({previous_unit, unit}) in _CONVERSION_PAIR
            and _CONVERSION_GAP_RE.match(value[previous_end:m.start()].rstrip(")"))
        ):
            continue  # "500 lb (227 kg)" is one quantity, written twice
        convert = _to_number if unit in _MEASURED_UNITS else _to_count
        number = convert(m.group("num"), m.group("k"))
        if not 0 < number <= _MAX_QUANTITY:
            continue
        out.add("quantities", m.group(0), location, quantity=number, unit=unit,
                period=_period_after(value[m.end():]) or period)
        previous_unit, previous_end = unit, m.end()
        found = True
        if i >= 9:
            break
    # "Quantity: bolts M12x50, 200". A year at the end is a date, not a count.
    tail = None if found else re.search(r",\s*(\d{1,6})\s*$", value)
    if tail:
        number = _to_count(tail.group(1))
        if 0 < number <= _MAX_QUANTITY and not (len(tail.group(1)) == 4 and 1990 <= number <= 2100):
            out.add("quantities", tail.group(1), location, quantity=number, unit=None, period=period)
            found = True
    # "Drawn qty: 1 pc for approval, production qty 5000"
    for later in _LATER_QTY_RE.finditer(value):
        if later.start() == 0 or _PACK_CONTEXT_RE.search(value[:later.start()]):
            continue
        number = _to_count(later.group("num"))
        if 0 < number <= _MAX_QUANTITY:
            unit = _UNIT_OF.get((later.group("unit") or "").lower())
            out.add("quantities", later.group(0), location, quantity=number, unit=unit, period=period)
            found = True
    return found


def _add_price_breaks(m: "re.Match[str]", location: str, out: FieldCollector, period: Optional[str]) -> bool:
    unit = _UNIT_OF.get((m.group("unit") or "").lower())
    texts = [raw.strip().strip(",") for raw in m.group("list").split("/")]
    numbers = [_to_count(raw) for raw in texts]
    if numbers != sorted(set(numbers)) or not 0 < numbers[0] <= numbers[-1] <= _MAX_QUANTITY or (
        not unit and len(numbers) == 2 and numbers[0] <= 31 and 2000 < numbers[1] < 2100
    ):
        return False
    for raw, number in zip(texts, numbers):
        out.add("quantities", f"{raw} {unit or ''}", location, quantity=number, unit=unit, period=period)
    return True


def _stock_not_ordered(before: str) -> bool:
    """"Our stock is 200 pcs" is not an order. "stock is low, please quote 500 pcs" is."""
    stock = None
    for stock in _STOCK_BEFORE_RE.finditer(before):
        pass
    return stock is not None and not _REQUEST_VERB_RE.search(before[stock.end():])


def _year_not_a_count(raw: str, line: str, rest: str) -> bool:
    """"we need 2027 spare parts" and a year already written as "2027-01" are not quantities."""
    if not (raw.isdigit() and len(raw) == 4 and 1990 <= int(raw) <= 2100):
        return False
    return bool(
        re.search(rf"\b{raw}[-/.]", line)
        or re.search(rf"\b(?:rfq|fy|year)\s*{raw}\b", line, re.IGNORECASE)
        or re.match(r"\s*spare\s+parts?\b", rest, re.IGNORECASE)
    )


def _add_count(m: "re.Match[str]", line: str, location: str, out: FieldCollector, period: Optional[str] = None) -> bool:
    """One counted quantity, or both ends of a range such as "500-1000 pcs"."""
    high = _to_count(m.group("num"), m.group("k"))
    low = _to_count(m.group("low")) if m.group("low") else None
    if not 0 < high <= _MAX_QUANTITY or (low is not None and low >= high):
        return False  # "2027-500 pcs" is a reference, not a range
    unit = _UNIT_OF[m.group("unit").lower()]
    period = _period_after(line[m.end():]) or period or _period_of(line[max(0, m.start() - 30):m.start()])
    text = m.group(0)
    if low is not None and low * 50 < high:  # "item 3 - 500 pcs"
        low, text = None, text[m.start("num") - m.start():]
    if low:
        out.add("quantities", text, location, quantity=low, unit=unit, period=period)
    out.add("quantities", text, location, quantity=high, unit=unit, period=period)
    return True


def _add_quantities(line: str, location: str, out: FieldCollector, free: IsFree, materials: Sequence[_Span]) -> None:
    joined = _join_spaced_thousands(line, at_start=False)
    if joined != line:
        line, materials = joined, ()  # positions have moved
    packed = [(m.start(), m.end()) for m in _PACK_TIMES_RE.finditer(line)]
    for m in _QTY_WORD_RE.finditer(line):
        before_qty = line[max(0, m.start() - 40):m.start()]
        if (
            free("quantities", m) and not any(a <= m.start("list") < b for a, b in packed)
            and not _NOT_ORDERED_RE.search(before_qty)
            and not _MOQ_BEFORE_RE.search(re.split(r"[,;，]", before_qty)[-1])
            and not _PACK_QTY_BEFORE_RE.search(re.split(r"[,;，]", before_qty)[-1])
            and not _MOQ_AFTER_RE.match(line, m.end())
        ):
            _add_labeled_quantity(m.group("list"), location, out, _period_of(line[max(0, m.start() - 30):m.start()]))
    for m in _PRICE_BREAKS_RE.finditer(line):
        if free("quantities", m):
            _add_price_breaks(m, location, out, _period_after(line[m.end():]))
    for m in _COUNT_RE.finditer(line):
        before_count = line[max(0, m.start() - 40):m.start()]
        if (
            not free("quantities", m) or _PACKING_RE.match(line, m.end()) or _NOT_ORDERED_RE.search(before_count)
            or _PHONE_BEFORE_RE.search(before_count) or _stock_not_ordered(before_count)
            or any(a <= m.start() < b or a < m.end() <= b for a, b in packed)
            or _PACK_SIZE_BEFORE_RE.search(before_count) or _PACK_CONTEXT_RE.search(before_count)
            or _PACK_QTY_BEFORE_RE.search(re.split(r"[,;，]", before_count)[-1])
            or _PER_SET_AFTER_RE.match(line, m.end())
            or _MOQ_BEFORE_RE.search(re.split(r"[,;，]", before_count)[-1])
            or _MOQ_AFTER_RE.match(line, m.end())
        ):
            continue
        before, after = line[:m.start()], line[m.end():]
        if (
            m.group("low") is None and re.fullmatch(r"\d{3}", m.group("num"))
            and _SPACE_BEFORE_COUNT_RE.search(before) and not _SIZE_OR_ITEM_RE.search(before)
        ):
            continue  # "1 500 pcs": 1500 pieces, or item 1 and 500 pieces
        if not _add_count(m, line, location, out):
            continue
        if re.search(r"[\u4e00-\u9fff]\s?$", before):  # "数控车床50台, 加工中心20台"
            _add_noun_before(before, location, out) or _add_noun_after(after, location, out)
        else:
            _add_noun_after(after, location, out) or _add_noun_before(before, location, out)
    for m in _CJK_COUNT_RE.finditer(line):
        cjk = _cjk_number(m.group("num") or m.group("large"))
        if cjk and free("quantities", m):
            unit = _UNIT_OF[m.group("unit") or m.group("piece")]
            out.add("quantities", m.group(0), location, quantity=cjk, unit=unit, period=_period_after(line[m.end():]))
            _add_noun_after(line[m.end():], location, out)
    for m in _REQUEST_COUNT_RE.finditer(line):
        words = m.group("rest").split()
        first = words[0].lower().strip("-")
        if first in _MEASURE_WORDS or first in _UNIT_OF or first in _CONTAINER_NOUNS or not free("quantities", m):
            continue
        if any(a <= m.start("num") < b for a, b in packed) or re.match(
            r"\s*(?:(?:boxes|box|cartons|carton|ctns?|cases|case|bags|bag|packs|pack|pallets|pallet)\s+)?(?:[x×*]|@|of)\s*\d",
            m.group("rest"),
            re.IGNORECASE,
        ):
            continue
        raw = m.group("num").lower()
        if any(s.begin <= m.start("num") < s.end for s in materials) or _BEARING_RE.match(line, m.start("num")) or (
            raw in _GRADE_NUMBERS and _GRADE_NOUN_RE.match(line, m.end("num"))
        ) or _year_not_a_count(raw, line, m.group("rest")) or re.match(r"[x×*]\s*\d", m.group("rest"), re.IGNORECASE):
            continue  # "6061 aluminum brackets", "6205 bearings", "2027 spare parts", "3 x 500 pcs"
        number = _NUMBER_WORDS[raw] if raw in _NUMBER_WORDS else _to_count(raw)
        name = _noun_phrase(m.group("rest"))
        if name and number > 0:
            out.add("quantities", f"{m.group('num')} {name}", location, quantity=number, unit=None, period=None)
            out.add("part_names", name, location)


def _noun_phrase(text: str) -> Optional[str]:
    words: List[str] = []
    for token in re.findall(r"[A-Za-z0-9][\w\-/+.']*|[,.;:()|]", text[:120]):
        low = token.lower().rstrip(".")
        if not token[0].isalnum() or len(words) >= 6 or (low in _PHRASE_STOP and not (low == "used" and not words)):
            break
        words.append(token.rstrip("."))
        if token.endswith(".") and len(token) > 3:
            break  # the end of the sentence
    phrase = " ".join(words)
    # "150 pcs black oxide" and "20 pcs stainless steel" name a finish or a material, not a part.
    rest = _MATERIAL_WORD_RE.sub(" ", _MATERIAL_RE.sub(" ", _FINISH_RE.sub(" ", phrase))).split()
    if not any(re.search(r"[A-Za-z]{3}", w) and w.lower() not in _GENERIC_NOUNS for w in rest):
        return None
    return phrase


_CJK_SPEC_RE = re.compile(r"^\d+(?:\.\d+)?\s?(?:吨|[tT](?![A-Za-z])|米|马力|千瓦|kW|立方米?|方)级?的?")
_CJK_NOT_NAMES_RE = re.compile(
    r"需|购|买|订|询|和|及|另|共|约|各|要|数量|每|箱|包|以下|合计|总计|分别|样品|我们|我司|首批|首次|用量|批量|小批|试单|先做|各种|等"
)
# One line of a plain list: "20 O-ring NBR70 500 pcs".
_LIST_LINE_RE = re.compile(r"^\s*(?:\d{1,3}[.)]?\s+)?(?P<name>[A-Za-z][^:;,|]{2,80}?)\s*$")
_QUANTITY_LABEL_RE = re.compile(r"\b(?:annual|yearly|monthly|usage|volume|demand|quantity|qty|total|order|moq|batch|lot)\s*$", re.I)
_SENTENCE_WORD_RE = re.compile(
    r"\b(?:we|you|our|your|please|pls|need|needs|require|requires|quote|want|order|buy|for|per|is|are|of|to|with|in|at)\b", re.I
)


_CJK_TREATMENT_RE = re.compile(r"调质|淬火|渗碳|渗氮|氮化|正火|退火|时效|热处理|处理")


def _add_noun_after(rest: str, location: str, out: FieldCollector) -> bool:
    """The product right after a counted quantity: "200 pcs (of) aluminum housings", "50台数控车床"."""
    rest = re.sub(r"^\s*(?:of\s+|x\s+|×\s*|的)?(?:the\s+|our\s+|your\s+|these\s+)?", "", rest, flags=re.I)
    rest = _CJK_SPEC_RE.sub("", rest)  # "一台20吨挖掘机"
    if re.match(r"(?:[A-Za-z0-9\-/]{1,12}\s?)?[\u4e00-\u9fff]", rest):
        if re.match(r"和|及|与|以及|或|并", rest):  # "装载机3台和...": the noun came before the number
            return False
        phrase = re.match(r"(?:[A-Za-z0-9\-/]{1,12}\s)?[\u4e00-\u9fffA-Za-z0-9\-/]{2,24}", rest)
        name = _CJK_PHRASE_END_RE.split(phrase.group(0), maxsplit=1)[0].strip("的 ") if phrase else ""
        other = _CJK_TREATMENT_RE.sub("", _FINISH_CJK_RE.sub("", _MATERIAL_CJK_RE.sub("", _MATERIAL_RE.sub("", name))))
        if 2 <= len(name) <= 20 and re.search(r"[\u4e00-\u9fff]", other):
            out.add("part_names", name, location)
            return True
        return False
    name_en = _noun_phrase(rest) if re.match(r"[A-Za-z0-9]", rest) else None
    if name_en:
        out.add("part_names", name_en, location)
    return bool(name_en)


def _add_noun_before(before: str, location: str, out: FieldCollector) -> bool:
    """The product right before a counted quantity: "装载机3台", or a list line "Hex bolt M12 2000 pcs"."""
    cjk = re.search(r"[\u4e00-\u9fff]{2,16}\s?$", before)
    if cjk:
        name = _CJK_NOT_NAMES_RE.split(cjk.group(0).strip())[-1]
        if 2 <= len(name) <= 12 and not re.search(r"[的是为有等于在了]$|^用于", name):
            out.add("part_names", name, location)
            return True
        return False
    row = _LIST_LINE_RE.match(before)
    if row and not _SENTENCE_WORD_RE.search(row.group("name")) and not _QUANTITY_LABEL_RE.search(row.group("name")):
        name = row.group("name")
        for m in _MATERIAL_RE.finditer(name):
            if m.end() == len(name):
                name = name[:m.start()].rstrip(" ,")
        words = name.split()
        if any(re.search(r"[A-Za-z]{3}", w) and w.lower() not in _GENERIC_NOUNS for w in words):
            out.add("part_names", name, location)
            return True
    return False


_TITLE_RE = re.compile(
    r"^\s*(?:(?:re|fw|fwd)\s?:\s*)*(?:urgent\s*[:\-]?\s*)?(?:rfq|inquiry|enquiry|quotation request|quote request|"
    r"request for (?:a\s)?(?:quotation|quote|price)|询价单?|询盘|求购)\s*(?:for|on|about|of|:|-)\s*(?P<rest>\S.*)$",
    re.IGNORECASE,
)


def _add_title(line: str, location: str, out: FieldCollector) -> None:
    """The product in a subject or title line: "RFQ: 5-axis machined valve bodies", "询价:数控车床"."""
    m = _TITLE_RE.match(line)
    if not m:
        return
    rest = re.sub(rf"^(?:{_NUMBER})\s*(?:{_alternatives(_COUNT_UNITS)})(?![A-Za-z0-9])\s*", "", m.group("rest"), flags=re.I)
    _add_noun_after(rest, location, out)


def _add_drawings(line: str, location: str, out: FieldCollector, free: IsFree) -> None:
    files = list(_CAD_FILE_RE.finditer(line))
    for m in files:
        # A PDF is a drawing only if its name or the text before it says so ("quotation.pdf" is not).
        if not m.group(0).lower().endswith(".pdf") or _DRAWING_WORD_RE.search(line[:m.end()]):
            out.add("drawings", m.group(0), location)
    for m in _DRAWING_REF_RE.finditer(line):
        inside_file = any(f.start() <= m.start("ref") < f.end() for f in files)
        if not inside_file and free("drawings", m) and not parse_date(m.group("ref")):
            out.add("drawings", m.group("ref"), location)


def _add_incoterms(line: str, location: str, out: FieldCollector) -> bool:
    found = False
    for m in _INCOTERM_RE.finditer(line):
        if _UNTICKED_RE.search(line[max(0, m.start() - 6):m.start()]):
            continue
        term = m.group("term").upper().replace("C&F", "CFR").replace("CNF", "CFR")
        place_match = _PLACE_RE.match(line, m.end())
        place = _AFTER_PLACE_RE.split(place_match.group("place"), maxsplit=1)[0].strip() if place_match else None
        if place and (place.split()[0].lower() in _NOT_PLACES or _INCOTERM_RE.match(place)):
            place = None
        out.add("incoterms", f"{term} {place}" if place else term, location, term=term, place=place)
        if place and term in _DESTINATION_TERMS:
            out.add("destinations", place, location)
        found = True
    return found


def _add_delivery(value: str, location: str, out: FieldCollector) -> bool:
    """A date, or a period such as "30 days". Anything else under a delivery label is not a date."""
    dates = [parsed for m in list(_DATE_RE.finditer(value))[:5] if (parsed := parse_date(m.group(0)))]
    for text, iso in dates:
        out.add("delivery_dates", text, location, date=iso)
    if dates:
        return True
    period = _DURATION_RE.search(value)
    # "交货后30天付款", "payment 30 days after delivery": not a delivery time
    if period and not _OTHER_PERIOD_RE.search(value[:period.start()] + value[period.end():period.end() + 10]) and not (
        re.match(r"\s?(?:after|后)", value)
    ):
        out.add("delivery_dates", period.group(0), location, date=None)
        return True
    return False


def _add_delivery_phrase(line: str, location: str, out: FieldCollector, used: Sequence[_Span]) -> None:
    if any(s.field == "delivery_dates" for s in used):
        return
    for context in _DELIVERY_CONTEXT_RE.finditer(line):
        word = context.group(0).lower()
        before, after = line[max(0, context.start() - 30):context.start()], line[context.end():context.end() + 50]
        after = re.split(r"[;。]|\.\s", after)[0]
        if _OTHER_PERIOD_RE.search(before[-12:]) or re.search(r"\b(?:last|previous|earlier|prior|past)\s$", before, re.I):
            continue  # "Warranty required: 24 months", "your last shipment on ..."
        if word.startswith(("need", "require")):
            # "required by 2027-03-01", but not "certificates required as per drawing dated 2026-11-20"
            after = re.sub(r"^\s*(?:date|by|before|on|until|in|within|no later than|not later than|latest)?\s*[:\-]?\s*", "", after)
            direct = _DATE_RE.match(after) or _DURATION_RE.match(after)
            if direct is None or _QUOTE_CONTEXT_RE.search(before):
                continue
        if word.startswith("lead"):
            # "price and lead time by 20 January": only a period states a lead time.
            period = _DURATION_RE.search(after)
            after = period.group(0) if period else ""
        if _add_delivery(after, location, out):
            return
        # "30天内交货", "before 2027-03-15 delivery"
        if not context.group(0).isascii() and _add_delivery(re.split(r"[;。,]", before)[-1], location, out):
            return


def _add_certifications(line: str, location: str, out: FieldCollector, free: IsFree) -> None:
    for pattern in (_CERTIFICATION_RE, _CERTIFICATE_WORD_RE):
        for m in pattern.finditer(line):
            if free("certifications", m):
                out.add("certifications", m.group(0), location)
    for m in _MARK_RE.finditer(line):
        if (m.group("after") or _MARK_BEFORE_RE.search(line[max(0, m.start() - 40):m.start()])) and free("certifications", m):
            out.add("certifications", m.group("mark"), location)


def _add_labeled_certifications(value: str, location: str, out: FieldCollector) -> bool:
    found = False
    for part in re.split(r"[,/+&]|\band\b|和|及|(?=\[\s?[xX✓✔]?\s?\]|[☐☑☒□■])", value):
        if re.match(r"\s*(?:\[\s?\]|[☐□])", part):
            continue  # a box that is not ticked
        part = re.sub(r"^\s*(?:\[[xX✓✔]\]|[☑☒■])", "", part).strip(" .")
        known = _CERTIFICATION_RE.search(part) or _CERTIFICATE_WORD_RE.search(part) or _MARK_RE.search(part)
        if known:
            out.add("certifications", known.groupdict().get("mark") or known.group(0), location)
            found = True
        elif 2 <= len(part) <= 40 and re.search(r"[A-Z]{2}|[\u4e00-\u9fff]{2}", part):
            out.add("certifications", part, location)
            found = True
    return found


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


# Words that do not change what a header is about: "Order Qty pcs", "Required Material".
_HEADER_FILLERS = frozenset(
    "required req reqd needed requested ordered order total type approx est estimated initial first your our customer "
    "pcs pc ea nos units sets kg mm the".split()
)
# "Qty/Set" is the number of parts in one assembly, not the order quantity.
_PER_ASSEMBLY_RE = re.compile(
    r"(?:/|\bper|\beach)\s?(?:set|unit|assy|assembly|machine|product)\b|每[台套]|单[台套机]", re.IGNORECASE
)


def _column_for(cell: str) -> Optional[str]:
    key = _header_key(cell)
    if not key or len(key) > 60:
        return None
    if _PER_ASSEMBLY_RE.search(cell):
        return "ignore"
    if key in _HEADERS:
        return _HEADERS[key]
    # "数量/件", "Material Grade / 材质", "Part name & description", "品名 Description"
    for side in re.split(r"\s?[/&+,]\s?|\s(?:and|or)\s|(?<=[\u4e00-\u9fff])\s?(?=[a-z])|(?<=[a-z])\s?(?=[\u4e00-\u9fff])", key):
        words = side.split()
        for candidate in (side.strip(), " ".join(w for w in words if w not in _HEADER_FILLERS)):
            if candidate in _HEADERS:
                return _HEADERS[candidate]
    return None


def is_header_row(cells: Sequence[str]) -> bool:
    return _header_columns(cells) is not None


def _header_columns(cells: Sequence[str]) -> Optional[Dict[int, str]]:
    """Map column index to field if this row is the header of a parts list."""
    columns: Dict[int, str] = {}
    for index, cell in enumerate(cells):
        column = _column_for(normalize_text(cell))
        if column:
            columns[index] = column
    known = [c for c in columns.values() if c != "ignore"]
    filled = sum(1 for c in cells if c.strip())
    if len(known) < 2 or not _ITEM_COLUMNS.intersection(known) or len(columns) * 2 < filled:
        return None
    _resolve_ambiguous(columns, cells)
    return columns


def _resolve_ambiguous(columns: Dict[int, str], cells: Sequence[str]) -> None:
    keys = {i: _header_key(normalize_text(cells[i])) for i in columns}
    names = [i for i, c in columns.items() if c == "part_name"]
    # SAP-style lists: "Material" is the material number when "Material Description" is also there.
    if any(keys[i] in ("material description", "物料描述", "物料名称") for i in columns):
        for i in columns:
            if keys[i] in ("material", "物料") and columns[i] == "material":
                columns[i] = "part_number"
    # "Item" next to a real name column is the line number.
    if len(names) > 1:
        for i in names:
            if keys[i] in ("item", "items"):
                columns[i] = "ignore"
    # "Part" next to "Part No." is the name.
    numbers = [i for i, c in columns.items() if c == "part_number"]
    if not any(c == "part_name" for c in columns.values()) and len(numbers) > 1:
        for i in numbers:
            if keys[i] == "part":
                columns[i] = "part_name"
    # "数量/套" next to "总数量": the total is what is ordered.
    amounts = [i for i, c in columns.items() if c == "quantity"]
    totals = [i for i in amounts if re.search(r"total|order|总|合计|订", keys[i])]
    if len(amounts) > 1 and totals:
        for i in amounts:
            if i != totals[0]:
                columns[i] = "ignore"
    # Keep the first column of each kind; a second "Description" is free text.
    seen: Set[str] = set()
    for i in sorted(columns):
        if columns[i] != "ignore" and columns[i] in seen:
            columns[i] = "ignore"
        seen.add(columns[i])


def has_parts_list(rows: Sequence[Tuple[int, List[str]]]) -> bool:
    return any(is_header_row(cells) for _number, cells in rows)


_TOTAL_ROW_RE = re.compile(r"^(?:sub|grand)?\s?-?total|^合计|^总计|^小计", re.IGNORECASE)


def extract_from_tables(
    tables: Iterable[Table], out: FieldCollector, line_items: List[Dict[str, Any]], max_items: int
) -> bool:
    """Read parts lists into ``line_items`` and other rows as text. Returns True if items were cut."""
    cut = False
    for table in tables:
        columns: Optional[Dict[int, str]] = None
        header_unit: Optional[str] = None
        header_period: Optional[str] = None
        empty_rows = 0
        last_row = 0
        for number, cells in table.rows:
            if columns is not None and number - last_row > 3:
                columns = None  # a gap ends the parts list
            last_row = number
            location = f"{table.location} row {number}"
            header = _header_columns(cells)
            if header is not None:
                columns = header
                header_unit, header_period = _quantity_header(cells, header)
                continue
            filled = [c for c in cells if c.strip()]
            if not filled:
                empty_rows += 1
                if empty_rows >= 3:
                    columns = None
                continue
            empty_rows = 0
            if columns is not None and not _TOTAL_ROW_RE.match(re.sub(r"\s", "", filled[0])) and not _is_footer(filled[0]):
                item = _line_item(cells, columns, header_unit, header_period, location, out)
                if item is not None:
                    if len(line_items) >= max_items:
                        cut = True
                    else:
                        line_items.append(item)
                        _add_item_values(item, location, out)
                    continue
            extract_from_lines([(location, _row_as_text(cells))], out)
    return cut


def _is_footer(first_cell: str) -> bool:
    """"Lead time | 4 weeks" below the parts."""
    return _LABEL_FIELD.get(_label_key(normalize_text(first_cell).strip(" :"))) in (
        "delivery_dates", "destinations", "incoterms", "certifications", "quantities"
    )


def _quantity_header(cells: Sequence[str], columns: Dict[int, str]) -> Tuple[Optional[str], Optional[str]]:
    """Unit and period named in the quantity header: "Qty (pcs)", "数量(件)", "Annual usage"."""
    for index, column in columns.items():
        if column == "quantity":
            text = normalize_text(cells[index]).lower()
            units = (_UNIT_OF.get(word) for word in re.findall(r"[a-z]{2,}|[\u4e00-\u9fff]", text))
            return next((u for u in units if u), None), _period_of(text)
    return None, None


def _row_as_text(cells: Sequence[str]) -> str:
    """Join a row for the text rules. A label cell followed by a value cell becomes "label: value"."""
    parts: List[str] = []
    i = 0
    while i < len(cells):
        cell = re.sub(r"\s+", " ", cells[i]).strip()
        following = next((j for j in range(i + 1, len(cells)) if cells[j].strip()), None)
        if cell and following is not None and _label_key(re.sub(r"\([^()]*\)", "", cell).strip(" :：")) in _LABEL_FIELD:
            value = re.sub(r"\s+", " ", cells[following]).strip()
            parts.append(f"{cell.rstrip(' :：')}: {value}")
            i = following + 1
            continue
        if cell:
            parts.append(cell)
        i += 1
    return " | ".join(parts)


def _cell_quantity(value: str, out: FieldCollector) -> Optional[Tuple[Any, Optional[str], Optional[str]]]:
    """(number, unit, period) if the whole cell is one quantity. "4 weeks" and "100/500" are not."""
    lead = _ABOUT_RE.match(value)
    value = _join_spaced_thousands(value[lead.end():] if lead else value, at_start=True)
    if re.fullmatch(r"\d{1,3}(?:\s\d{3})+", value):
        value = value.replace(" ", "")
    m = _ANY_QUANTITY_RE.match(value)
    if not m:
        return None
    rest = value[m.end():].strip()
    period = _period_after(rest)
    if rest and not period and not re.match(r"[(（,;.]", rest):
        return None
    if re.fullmatch(r"\d{1,3}(?:\.000)+", m.group("num")):
        out.notes.add("ambiguous_quantities")  # one thousand, or one with three decimals
        return None
    unit = _UNIT_OF.get((m.group("unit") or "").lower())
    number = (_to_number if unit in _MEASURED_UNITS else _to_count)(m.group("num"), m.group("k"))
    return (number, unit, period) if 0 < number <= _MAX_QUANTITY else None


def _line_item(
    cells: Sequence[str], columns: Dict[int, str], header_unit: Optional[str], header_period: Optional[str],
    location: str, out: FieldCollector,
) -> Optional[Dict[str, Any]]:
    item: Dict[str, Any] = {name: None for name in LINE_ITEM_FIELDS}
    for index, column in columns.items():
        if column == "ignore" or index >= len(cells):
            continue
        value = _clean_value(normalize_text(cells[index]))
        if not value or _PLACEHOLDER_RE.match(value):
            continue
        if column == "quantity":
            quantity = _cell_quantity(value, out)
            if quantity:
                item["quantity"], unit, period = quantity
                item["unit"] = item["unit"] or unit
                item["quantity_period"] = period or header_period
        elif column == "unit":
            item["unit"] = _UNIT_OF.get(value.lower().rstrip("."), value[:20])
        elif column == "destination":
            item["destination"] = value
        elif column != "part_number" or not re.fullmatch(r"\d{1,3}", value):  # "Item No." 10, 20, 30
            item[column] = value
    if item["part_name"] and not re.search(r"[A-Za-z]{2}|[\u4e00-\u9fff]", item["part_name"]):
        item["part_name"] = None  # a line number under an "Item" header
    # One filled column alone is a heading or a note inside the list, not a part.
    if not any(item[k] for k in _ITEM_COLUMNS) or sum(1 for k, v in item.items() if v is not None and k != "unit") < 2:
        return None
    if item["quantity"] is not None and item["unit"] is None:
        item["unit"] = header_unit
    return {"location": location, **item}


def _add_item_values(item: Dict[str, Any], location: str, out: FieldCollector) -> None:
    for column, field in _COLUMN_TO_LABEL.items():
        value = item.get(column)
        if not value:
            continue
        if column == "delivery_date":
            _add_delivery(value, location, out)
        else:
            out.add(field, value, location)
    if item["quantity"] is not None:
        text = f"{item['quantity']} {item['unit']}" if item["unit"] else str(item["quantity"])
        out.add("quantities", text, location, quantity=item["quantity"], unit=item["unit"],
                period=item["quantity_period"])
    item.pop("destination", None)
