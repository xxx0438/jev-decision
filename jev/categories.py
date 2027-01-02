"""Built-in ``industry`` and ``product_category`` values and their English and Chinese keywords.

``product_category`` is what the buyer wants. ``industry`` is the trade the inquiry belongs to. An
excavator filter is ``spare_parts`` in ``construction_machinery``.

Keyword rules only. They have not been evaluated against a labeled dataset.
"""

from __future__ import annotations

import re
from typing import Callable, Container, Dict, FrozenSet, List, Tuple

KeywordTable = Tuple[Tuple[str, Tuple[str, ...]], ...]

INDUSTRIES = (
    "machinery", "automotive", "electronics", "metal_fabrication", "construction",
    "packaging", "energy",
    "injection_molding", "sheet_metal", "heavy_machinery", "construction_machinery",
    "engineering_vehicles", "mechanical_equipment", "transportation_equipment",
    "other", "unknown",
)
PRODUCT_CATEGORIES = (
    "cnc_machinery", "industrial_machinery", "spare_parts", "tools",
    "industrial_automation", "electrical_equipment",
    "injection_molding", "sheet_metal", "metal_fabrication", "heavy_machinery",
    "construction_machinery", "engineering_vehicles", "mechanical_equipment",
    "transportation_equipment",
    "other", "unknown",
)

# Values that were not built in from the start. A stored taxonomy config may already define one of
# them as a custom value; its keywords then add to the built-in ones.
LATER_BUILT_IN: Dict[str, FrozenSet[str]] = {
    "industry": frozenset({
        "injection_molding", "sheet_metal", "heavy_machinery", "construction_machinery",
        "engineering_vehicles", "mechanical_equipment", "transportation_equipment",
    }),
    "product_category": frozenset({
        "injection_molding", "sheet_metal", "metal_fabrication", "heavy_machinery",
        "construction_machinery", "engineering_vehicles", "mechanical_equipment",
        "transportation_equipment",
    }),
}

# Plastic parts and the molds for them. Molding machines are industrial_machinery.
_INJECTION_MOLDING = (
    "injection molding", "injection moulding", "injection molded", "injection moulded",
    "injection mold", "injection mould", "plastic injection", "plastic mold", "plastic mould",
    "plastic molding", "plastic moulding", "molded part", "moulded part", "plastic part",
    "plastic component", "plastic housing", "plastic enclosure", "plastic case", "plastic cap",
    "overmolding", "overmoulding", "insert molding", "insert moulding",
    "注塑", "塑胶件", "塑料件", "塑胶制品", "塑料制品", "塑胶外壳", "塑料外壳", "塑胶模具", "塑料模具",
    # Names buyers use in Spanish, Portuguese, French, German, and Russian
    "inyección de plástico", "moldeo por inyección", "injeção plástica", "injeção de plástico",
    "moldagem por injeção", "injection plastique", "moulage par injection", "spritzguss", "spritzgussteil", "spritzgussteile",
    "литье под давлением", "литьё под давлением",
)
# Cut, bent, and stamped sheet parts. Presses and laser cutters are industrial_machinery.
_SHEET_METAL = (
    "sheet metal", "sheet-metal", "sheetmetal", "stamping", "stamped part", "stamped metal",
    "metal stamped", "laser cutting", "laser cut", "laser-cut", "metal bending", "bent part",
    "metal enclosure", "metal cabinet", "steel cabinet",
    "钣金", "冲压", "折弯", "激光切割", "机箱", "机柜",
    "chapa metálica", "chapa metalica", "tôlerie", "blechteil", "blechteile", "blechbearbeitung", "листовой металл",
)
# Welded structures and other fabricated metal that is not sheet work.
_METAL_FABRICATION = (
    "metal fabrication", "steel fabrication", "fabricated steel", "welding fabrication",
    "welded fabrication", "welded structure", "welded frame", "welded assembly", "welded steel",
    "welded part", "weldment", "steel structure", "structural steel", "steel frame",
    "金属加工", "焊接加工", "焊接件", "焊接结构", "钢结构", "金属结构", "结构件",
)
# Mining, lifting, port, and metallurgical machines, and "heavy equipment" in general.
_HEAVY_MACHINERY = (
    "heavy machinery", "heavy equipment", "heavy machine", "heavy industry equipment",
    "mining machinery", "mining equipment", "mining machine", "mining truck", "mine truck",
    "mining dump truck", "crusher", "crushing plant", "ball mill", "rotary kiln", "vibrating screen",
    "gantry crane", "overhead crane", "bridge crane", "port crane", "port machinery",
    "ship unloader", "tunnel boring machine", "shield machine", "metallurgical equipment",
    "rolling mill",
    "重型机械", "重型设备", "重型装备", "大型机械", "矿山机械", "矿山设备", "矿用卡车", "矿用自卸车", "矿用车", "矿卡",
    "破碎机", "破碎站",
    "球磨机", "回转窑", "振动筛", "龙门吊", "龙门起重机", "门式起重机", "桥式起重机", "港口机械", "港口起重机",
    "盾构机", "冶金设备", "轧机",
)
# Construction machinery, also called engineering machinery (工程机械).
_CONSTRUCTION_MACHINERY = (
    "construction machinery", "construction machine", "construction equipment",
    "engineering machinery", "engineering equipment", "building machinery",
    "earthmoving", "earth moving", "earth-moving", "excavator", "mini digger", "wheel loader",
    "front loader", "front end loader", "backhoe", "backhoe loader", "skid steer", "bulldozer",
    "motor grader", "road roller", "vibratory roller", "asphalt paver", "road paver", "pile driver",
    "piling rig", "drilling rig", "crane", "tower crane", "crawler crane", "concrete pump",
    "concrete mixer", "batching plant", "telehandler", "aerial work platform", "scissor lift",
    "boom lift", "forklift",
    "工程机械", "工程设备", "建筑机械", "建筑设备", "建筑施工设备", "施工机械", "施工设备", "筑路机械", "挖掘机", "挖机", "装载机", "铲车",
    "推土机", "平地机", "压路机", "摊铺机", "旋挖钻机", "打桩机", "钻机", "起重机", "塔吊", "塔机", "履带吊",
    "混凝土泵", "混凝土搅拌机", "搅拌站", "高空作业平台", "升降平台", "叉车", "滑移装载机",
    "excavadora", "retroexcavadora", "escavadeira", "pelle hydraulique", "bagger", "radlader", "экскаватор",
)
# Trucks and special vehicles that do a job (工程车, 专用车).
_ENGINEERING_VEHICLES = (
    "engineering vehicle", "construction vehicle", "special purpose vehicle", "special vehicle",
    "dump truck", "dumper truck", "tipper truck", "tipper", "concrete mixer truck", "mixer truck",
    "transit mixer", "concrete pump truck", "truck crane", "truck mounted crane",
    "truck-mounted crane", "crane truck", "water truck", "sprinkler truck", "street sweeper",
    "road sweeper", "sweeper truck", "garbage truck", "refuse truck", "sewage truck",
    "vacuum truck", "tow truck", "wrecker truck", "fire truck", "fire engine", "bucket truck",
    "aerial platform truck",
    "工程车", "自卸车", "自卸卡车", "翻斗车", "渣土车", "搅拌车", "泵车", "洒水车", "随车吊", "随车起重机",
    "汽车吊", "汽车起重机", "专用车", "专用汽车", "特种车", "扫路车", "清扫车", "垃圾车", "环卫车", "吸污车",
    "清障车", "高空作业车", "消防车",
    "volquete", "caminhão basculante", "camion benne", "kipper", "самосвал",
)
# Vehicles and units that carry goods or people: trailers, trucks, buses, rail cars.
_TRANSPORTATION_EQUIPMENT = (
    "transportation equipment", "transport equipment", "transport vehicle", "semi-trailer",
    "semi trailer", "semitrailer", "trailer", "lowbed", "low bed", "low loader", "flatbed",
    "tank trailer", "tanker trailer", "fuel tanker", "tanker truck", "tractor truck",
    "tractor unit", "truck head", "cargo truck", "heavy truck", "heavy-duty truck",
    "heavy duty truck", "light truck", "electric truck", "lorry", "lorries", "truck body",
    "container chassis", "railway wagon", "rail wagon", "freight wagon", "rail car", "railcar",
    "locomotive", "city bus", "coach bus", "tourist bus", "passenger bus", "electric bus",
    "minibus",
    "运输设备", "运输装备", "运输车", "半挂车", "挂车", "低平板", "罐车", "油罐车", "牵引车", "重卡", "卡车",
    "载货车", "厢式货车", "铁路货车", "轨道车辆", "铁路机车", "内燃机车", "电力机车", "客车",
    "semirremolque", "semirreboque", "semi-remorque", "sattelauflieger", "полуприцеп",
)
# General mechanical equipment of a plant or building: moves fluids, air, heat, or loads.
# Machines that make or pack products are industrial_machinery.
_MECHANICAL_EQUIPMENT = (
    "mechanical equipment", "general machinery", "electromechanical equipment", "pump",
    "compressor", "blower", "industrial fan", "centrifugal fan", "axial fan", "gear reducer",
    "speed reducer", "gear motor", "gearmotor", "ball valve", "gate valve", "butterfly valve",
    "check valve", "globe valve", "control valve", "hydraulic power unit", "hydraulic station",
    "heat exchanger", "cooling tower", "chiller", "boiler", "pressure vessel", "storage tank",
    "hoist", "winch", "elevator", "conveyor", "agitator",
    "机械设备", "通用机械", "通用设备", "机电设备", "泵", "压缩机", "空压机", "风机", "减速机", "减速器",
    "减速电机", "阀门", "球阀", "闸阀", "蝶阀", "液压站", "换热器", "冷却塔", "冷水机", "锅炉", "压力容器",
    "储罐", "卷扬机", "电动葫芦", "升降机", "电梯", "输送机", "输送带", "输送设备",
)
_SPARE_PARTS = (
    "spare part", "spare parts", "spares", "replacement part", "replacement parts", "wear part",
    "wear parts", "consumables", "service part", "repair part", "genuine part", "aftermarket part",
    "undercarriage part", "repair kit", "seal kit", "service kit", "overhaul kit", "filter element",
    "bucket tooth", "bucket teeth", "track shoe", "track link", "track roller", "brake pad",
    "备件", "备品", "配件", "零配件", "易损件", "维修件", "替换件", "原厂件", "副厂件", "维修包", "修理包",
    "密封包", "滤芯", "斗齿", "履带板", "支重轮", "刹车片",
    "repuesto", "recambio", "peças de reposição", "pièces de rechange", "pièces détachées",
    "ersatzteil", "ersatzteile", "запчаст", "запасные части", "запасных частей",
)

INDUSTRY_KEYWORDS: KeywordTable = (
    ("automotive", ("automotive", "automobile", "car parts", "vehicle parts", "auto parts", "汽车", "汽配")),
    ("electronics", ("electronics", "electronic", "pcb", "semiconductor", "circuit board", "电子", "电路板", "半导体")),
    ("injection_molding", _INJECTION_MOLDING),
    ("sheet_metal", _SHEET_METAL),
    ("metal_fabrication", _METAL_FABRICATION),
    ("construction", ("construction", "building material", "building contractor", "建筑", "建材", "施工")),
    ("engineering_vehicles", _ENGINEERING_VEHICLES),
    ("transportation_equipment", _TRANSPORTATION_EQUIPMENT),
    ("construction_machinery", _CONSTRUCTION_MACHINERY),
    ("heavy_machinery", _HEAVY_MACHINERY),
    ("packaging", ("packaging", "packing machine", "filling machine", "包装", "灌装")),
    ("energy", ("energy", "solar", "wind turbine", "oil and gas", "oil & gas", "power plant", "battery storage", "能源", "光伏", "风电", "石油", "储能")),
    ("mechanical_equipment", _MECHANICAL_EQUIPMENT),
    ("machinery", (
        "machinery", "machine", "cnc", "lathe", "milling", "machining", "hydraulic press",
        "injection molding machine", "injection moulding machine", "laser cutting machine",
        "stamping machine", "机械", "机床", "数控", "设备", "注塑机", "激光切割机", "折弯机", "冲床",
    )),
)

PRODUCT_KEYWORDS: KeywordTable = (
    ("spare_parts", _SPARE_PARTS),
    ("injection_molding", _INJECTION_MOLDING),
    ("sheet_metal", _SHEET_METAL),
    ("metal_fabrication", _METAL_FABRICATION),
    ("cnc_machinery", (
        "cnc", "lathe", "machining center", "machining centre", "milling machine", "5-axis", "turning center",
        "machined part", "machined component", "turned part", "milled part", "precision machining",
        "数控", "加工中心", "车床", "铣床", "五轴", "机加工", "精密加工",
    )),
    ("industrial_automation", ("plc", "servo", "robot", "robotic", "automation", "controller", "自动化", "机器人", "伺服", "控制器")),
    ("electrical_equipment", ("electrical", "switchgear", "circuit breaker", "transformer", "motor drive", "inverter", "电气", "开关柜", "断路器", "变压器", "变频器")),
    ("tools", ("cutting tool", "cutting tools", "tool holder", "end mill", "drill bit", "inserts", "tooling", "刀具", "刀柄", "钻头", "刀片")),
    ("engineering_vehicles", _ENGINEERING_VEHICLES),
    ("transportation_equipment", _TRANSPORTATION_EQUIPMENT),
    ("construction_machinery", _CONSTRUCTION_MACHINERY),
    ("heavy_machinery", _HEAVY_MACHINERY),
    ("mechanical_equipment", _MECHANICAL_EQUIPMENT),
    ("industrial_machinery", (
        "machine", "machinery", "press", "hydraulic press", "power press", "press machine", "packaging machine", "packing machine", "filling machine",
        "injection molding machine", "injection moulding machine", "blow molding machine",
        "laser cutting machine", "laser cutter", "bending machine", "press brake", "stamping machine",
        "stamping press", "punching machine", "welding machine", "extruder",
        "机械", "设备", "机床", "注塑机", "吹塑机", "激光切割机", "折弯机", "冲床", "冲压机", "冲压设备", "焊机", "包装机",
        "灌装机", "液压机", "挤出机", "生产线",
    )),
)

# Words that name no product on their own.
GENERIC_KEYWORDS = frozenset({
    "cnc", "machine", "machinery", "press", "automation", "electrical", "tooling", "5-axis", "controller",
    "construction machinery", "construction machine", "construction equipment", "building machinery",
    "engineering machinery", "engineering equipment", "engineering vehicle", "construction vehicle",
    "special vehicle", "special purpose vehicle", "earthmoving", "earth moving", "earth-moving",
    "heavy machinery", "heavy equipment", "heavy machine", "heavy industry equipment", "mining machinery",
    "mining equipment", "mining machine", "port machinery", "metallurgical equipment",
    "transportation equipment", "transport equipment", "transport vehicle", "mechanical equipment",
    "general machinery", "electromechanical equipment",
    "spare part", "spare parts", "spares", "replacement part", "replacement parts", "wear part", "wear parts",
    "consumables", "service part", "repair part", "genuine part", "aftermarket part", "undercarriage part",
    "数控", "五轴", "机械", "设备", "机床", "自动化", "电气", "工程机械", "工程设备", "建筑机械", "建筑设备", "建筑施工设备",
    "施工机械", "施工设备", "筑路机械", "工程车", "专用车", "专用汽车", "特种车", "重型机械", "重型设备", "重型装备", "大型机械", "矿山机械",
    "矿山设备", "港口机械", "冶金设备", "运输设备", "运输装备", "运输车", "机械设备", "通用机械", "通用设备",
    "机电设备", "备件", "备品", "配件", "零配件", "易损件", "维修件", "替换件", "原厂件", "副厂件", "生产线",
    "repuesto", "recambio", "peças de reposição", "pièces de rechange", "pièces détachées", "ersatzteil", "ersatzteile",
    "запчаст", "запасные части", "запасных частей",
})

# Makers whose name next to a model number identifies a machine: "Komatsu PC200-8", "豪沃371".
MACHINE_BRANDS = (
    "caterpillar", "cat", "komatsu", "hitachi", "volvo", "doosan", "develon", "hyundai", "kobelco", "liebherr", "jcb",
    "sany", "xcmg", "zoomlion", "liugong", "sdlg", "lingong", "shantui", "lonking", "bobcat", "case", "john deere",
    "new holland", "kubota", "yanmar", "takeuchi", "terex", "manitou", "sumitomo", "kato", "tadano", "grove", "atlas copco",
    "sandvik", "metso", "epiroc", "sinotruk", "howo", "shacman", "faw", "foton", "dongfeng", "beiben", "jac", "camc", "scania",
    "man", "mercedes-benz", "mercedes", "iveco", "daf", "renault", "isuzu", "hino", "kamaz", "maz", "cummins", "perkins",
    "deutz", "weichai", "yuchai", "toyota", "heli", "hangcha", "linde", "hyster", "yale", "crown", "fanuc", "siemens",
    "mitsubishi", "mazak", "dmg mori", "haas", "okuma", "makino", "trumpf", "amada", "engel", "arburg", "haitian",
    "卡特彼勒", "卡特", "小松", "日立", "沃尔沃", "斗山", "现代", "神钢", "三一", "徐工", "中联重科", "中联", "柳工", "临工",
    "山推", "龙工", "雷沃", "重汽", "豪沃", "陕汽", "德龙", "一汽", "解放", "福田", "欧曼", "东风", "江淮", "红岩",
    "康明斯", "潍柴", "玉柴", "合力", "杭叉", "海天",
)

# "Main pump for Komatsu PC200-8": something for a machine of a known make is a part for it.
_EVERYDAY_WORDS = frozenset({"cat", "case", "man", "crown", "yale", "grove", "jac", "maz", "daf", "faw", "camc", "heli", "hino", "kato", "linde", "engel"})
_FOR_BRAND_RE = re.compile(
    r"\bfor\s+(?:an?\s|the\s|our\s|my\s|your\s|used\s)?(?:"
    + "|".join(re.escape(b) for b in MACHINE_BRANDS if b.isascii() and b not in _EVERYDAY_WORDS)
    + r"|(?:" + "|".join(sorted(_EVERYDAY_WORDS)) + r")\s?-?[a-z]{0,4}\d{2,4}[a-z]?)\b"
)

# "Excavator, loader, and crane spare parts" asks for parts, however many machines it names.
_PARTS_RE = re.compile(
    r"\b(?:spare|replacement|wear|repair|genuine|aftermarket|undercarriage)\s+parts?\b(?!\s+(?:included|free))"
    r"|(?:用|的|(?<!随)机|车|机械|设备)(?:备件|配件|零配件|易损件)"
)
# "A crusher with spare parts for one year": the parts only come along.
_PARTS_ALONG_RE = re.compile(
    r"\b(?:with|including|includes?|incl\.?|plus|(?<!seals )(?<!filters )(?<!bearings )(?<!belts )(?<!tools )and)\s+(?:(?:the|some|all|free|basic|necessary|required|recommended|standard|a set of|one set of)\s+)?"
    r"(?:spare|replacement|wear)\s+parts?\b(?:\s+(?:for|kit)\b[^,.;:?!\n]{0,40})?|\b(?:spare|wear)\s+parts?\s+(?:included|free)\b"
    r"|(?:含|包括|带|配|附|以及|随机)\S{0,4}(?:备件|配件|易损件)"
)


# "Tool holders for sheet metal enclosures": what the product is used for, not the product. "Quotation
# for tool holders" names the product, so a request word before "for" keeps the text.
_FOR_RE = re.compile(r"\b(?:for|used (?:in|on)|use (?:in|on)|suitable for)\s+[^,.;:?!\n()]{1,80}")
_REQUEST_BEFORE_FOR_RE = re.compile(
    r"\b(?:quot\w*|pric\w*|rfq|offers?|inquir\w*|enquir\w*|requests?|looking|search\w*|needs?|costs?|orders?|po|proposals?"
    r"|tenders?|bids?|invoice|suppliers?|manufacturers?|sourc\w*|information|info|catalog\w*|distributors?|partnership|support"
    r"|tracking|comparison|discussion)\s+(?:[\w\-]+\s+)?$"
)
_APPLICATION_RE = re.compile(
    r"\bin (?:the )?[^,.;:?!\n()]{1,50}? (?:market|industry|sector|field|business)\b"
    r"|\([^()]{0,80}\)|（[^（）]{0,80}）"
    r"|(?:适用于|应用于|用于)[^，。；,.;？?！!\n的]{1,30}|关于[^，。；,.;？?！!\n]{1,20}?用的"
    r"|[^，。；,.;？?！!\n\s]{1,15}\s?(?:领域|行业|市场)"
)


def requested_text(text: str) -> str:
    """The lower-case text without the phrases that say what the product is for."""
    def drop_application(m: "re.Match[str]") -> str:
        return m.group(0) if _REQUEST_BEFORE_FOR_RE.search(text[max(0, m.start() - 40):m.start()]) else " ; "

    return _APPLICATION_RE.sub(" ; ", _FOR_RE.sub(drop_application, _PARTS_ALONG_RE.sub(" ; ", text)))


def keyword_hits(table: KeywordTable, find: Callable[[str], List[Tuple[int, int]]]) -> Dict[str, List[str]]:
    """Keywords found per label. ``find`` returns the (start, end) matches of one keyword.

    A match inside a longer match of another label does not count: "injection molding machine" is a
    machine, and "工程机械" is not "机械".
    """
    found: List[Tuple[str, str, List[Tuple[int, int]]]] = []
    for label, keywords in table:
        for keyword in keywords:
            spans = find(keyword)
            if spans:
                found.append((label, keyword, spans))
    hits: Dict[str, List[str]] = {}
    for label, keyword, spans in found:
        others = [span for other, _word, o in found if other != label for span in o]
        if any(not any(b <= begin and end <= e and e - b > end - begin for b, e in others) for begin, end in spans):
            hits.setdefault(label, []).append(keyword)
    return hits


def best_label(table: KeywordTable, hits: Dict[str, List[str]], preferred: Container[str] = ()) -> str:
    """The label with the most keywords. In a tie a preferred label wins, then the first in the table."""
    best, best_rank = "unknown", (0, False)
    for label, _keywords in table:
        rank = (len(hits.get(label, ())), label in preferred)
        if rank[0] and rank > best_rank:
            best, best_rank = label, rank
    return best


def asks_for_parts(message: str) -> bool:
    """True for lower-case text that asks for spare parts, whatever machines it names."""
    if _PARTS_RE.search(requested_text(message)):
        return True
    return any(
        not _REQUEST_BEFORE_FOR_RE.search(message[max(0, m.start() - 40):m.start()]) for m in _FOR_BRAND_RE.finditer(message)
    )
