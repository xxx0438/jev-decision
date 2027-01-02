"""Reproducible 10,000-run synthetic simulation for InquiryOS classification default confidence.

All generated records are synthetic simulation/demo data (never real customer data).
The resulting score is a synthetic simulation baseline -- NOT real-world accuracy and
NOT a calibrated model probability.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List, Tuple

from .inquiry_classification import classify_inquiry

SIMULATION_LABEL = (
    "SIMULATION / DEMO: synthetic inquiries with generator-assigned intended labels; "
    "not real customer data."
)
DEFAULT_SIMULATION_SEED = 20261224
DEFAULT_SIMULATION_COUNT = 10000
# inquiry_classification default confidence: 0.628.
# Basis: the mean overall confidence (0.6278, shown as 0.628) from a local read-only run over the
# HubSpot company backup (1611 classified records). Those records are company profiles, not labeled
# inquiries, and there are no human labels. So this is NOT real-world accuracy, NOT agreement with
# manual sorting, and NOT a model probability; evaluation status stays unevaluated (未评测).
# Earlier default 0.84 came from 10,000 synthetic runs (seed=20261224, 50,519 / 60,000 exact
# dimension matches = 0.8420); that simulation result is historical and no longer the default.
# (Name kept for compatibility.)
SIMULATION_DEFAULT_CONFIDENCE = 0.628

SCORED_DIMENSIONS: Tuple[str, ...] = (
    "inquiry_type",
    "customer_type",
    "industry",
    "product_category",
    "buying_stage",
    "is_spam",
)

# Synthetic customer phrases (label, en_phrases, zh_phrases)
_CUSTOMERS: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    (
        "manufacturer",
        ("we are a factory in Ohio", "our manufacturing plant", "as an OEM manufacturer"),
        ("我们是一家制造工厂", "我司是生产厂家", "我们工厂主要生产"),
    ),
    (
        "distributor",
        ("we are a regional distributor", "as an authorized dealer", "our wholesale distribution team"),
        ("我们是当地经销商", "我司做代理经销", "作为批发分销商"),
    ),
    (
        "trading_company",
        ("we are an import/export trading company", "our trading firm in Dubai", "export trading company"),
        ("我们是一家外贸公司", "我司是进出口贸易公司", "贸易公司采购"),
    ),
    (
        "end_user",
        ("for our own workshop use", "we are the end user", "for our internal production line"),
        ("我们是终端用户自用", "给自家车间使用", "我们自己工厂使用"),
    ),
    (
        "procurement_agent",
        ("I am a sourcing agent representing a buyer", "purchasing agent for our client", "buying agent"),
        ("我是采购代理", "受客户委托代采购", "采购顾问"),
    ),
    (
        "service_provider",
        ("we are a digital marketing agency", "we provide logistics consulting", "as a service provider"),
        ("我们是营销代理机构", "我们提供咨询服务", "服务商"),
    ),
    (
        "unknown",
        ("please see below", "hoping you can help", ""),
        ("请查看以下内容", "希望能尽快回复", ""),
    ),
)

# Synthetic industry phrases (label, en_phrases, zh_phrases)
_INDUSTRIES: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    (
        "machinery",
        ("industrial machinery", "CNC lathe production", "heavy equipment"),
        ("通用机械设备", "数控机床领域", "机械制造"),
    ),
    (
        "automotive",
        ("automotive engine components", "car chassis parts", "EV powertrain"),
        ("汽车零部件", "新能源汽配", "汽车发动机制造"),
    ),
    (
        "electronics",
        ("PCB assembly", "semiconductor housing", "consumer electronics"),
        ("电子元器件", "电路板装配", "半导体设备"),
    ),
    (
        "metal_fabrication",
        ("sheet metal enclosures", "stainless stamping brackets", "welded metal fabrication"),
        ("钣金机箱加工", "不锈钢冲压件", "金属焊接加工"),
    ),
    (
        "construction",
        ("excavator attachments", "construction crane parts", "earthmoving equipment"),
        ("工程机械配件", "挖掘机属具", "建筑施工设备"),
    ),
    (
        "packaging",
        ("carton packaging line", "bottle filling machine", "food packaging"),
        ("食品包装产线", "灌装包装设备", "纸箱包装机"),
    ),
    (
        "energy",
        ("solar mounting hardware", "wind turbine shafts", "oil and gas valves"),
        ("光伏支架结构", "风电主轴", "新能源储能设备"),
    ),
    (
        "unknown",
        ("our upcoming project", "general industrial use", ""),
        ("我们的新项目", "常规业务需求", ""),
    ),
)

# Synthetic product category phrases (label, en_phrases, zh_phrases)
_PRODUCTS: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    (
        "cnc_machinery",
        ("5-axis CNC machining center", "CNC lathe", "CNC milling machine"),
        ("五轴加工中心", "数控车床", "数控铣床"),
    ),
    (
        "industrial_machinery",
        ("hydraulic press", "rotary screw air compressor", "industrial conveyor"),
        ("液压机", "螺杆空压机", "工业输送设备"),
    ),
    (
        "spare_parts",
        ("replacement wear parts", "spare parts kit", "seals and spare parts"),
        ("易损件备件包", "设备配件", "替换备件"),
    ),
    (
        "tools",
        ("carbide end mills", "CNC tool holders", "cutting inserts"),
        ("硬质合金铣刀", "数控刀柄", "切削刀片"),
    ),
    (
        "industrial_automation",
        ("PLC servo controller", "robotic welding arm", "automation line"),
        ("PLC伺服控制器", "工业机器人", "自动化控制单元"),
    ),
    (
        "electrical_equipment",
        ("variable frequency inverter", "industrial switchgear", "power transformer"),
        ("变频器", "工业开关柜", "电力变压器"),
    ),
    (
        "unknown",
        ("your items", "the units discussed", ""),
        ("贵司产品", "相关型号", ""),
    ),
)

# These phrases belonged to broader labels until the categories were split. Only the expected label
# changes, so a seed still gives the same inquiries as before.
_SPLIT_INDUSTRY_LABELS = {
    "heavy equipment": "heavy_machinery",
    "通用机械设备": "mechanical_equipment",
    "sheet metal enclosures": "sheet_metal",
    "stainless stamping brackets": "sheet_metal",
    "钣金机箱加工": "sheet_metal",
    "不锈钢冲压件": "sheet_metal",
    "excavator attachments": "construction_machinery",
    "construction crane parts": "construction_machinery",
    "earthmoving equipment": "construction_machinery",
    "工程机械配件": "construction_machinery",
    "挖掘机属具": "construction_machinery",
    "建筑施工设备": "construction_machinery",
}
_SPLIT_PRODUCT_LABELS = {
    "rotary screw air compressor": "mechanical_equipment",
    "industrial conveyor": "mechanical_equipment",
    "螺杆空压机": "mechanical_equipment",
    "工业输送设备": "mechanical_equipment",
}

_QUANTITIES = ("50 pcs", "200 units", "10 sets", "1,000 pcs", "5 machines", "300 pcs")
_NOISE_EN = (
    "",
    " Drawings are not ready yet, please advise rough estimate.",
    " Please reply when convenient, not urgent.",
    " Sent from my iPhone. To unsubscribe from internal alerts ignore this footer.",
    " Could you also share MOQ and lead time?",
)
_NOISE_ZH = (
    "",
    " 图纸暂时还没整理好，先给个大概参考价。",
    " 不着急，方便时回复即可。",
    " 请一并告知最小起订量和交期。",
)


def _generate_one(rng: random.Random, index: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    lang = "en" if rng.random() < 0.5 else "zh"

    inquiry_type = rng.choices(
        population=[
            "rfq",
            "product_inquiry",
            "quote_follow_up",
            "order_status",
            "delivery_inquiry",
            "technical_support",
            "partnership",
            "marketing",
            "spam",
            "other",
            "unknown",
        ],
        weights=[24, 15, 9, 8, 7, 8, 7, 6, 7, 5, 4],
        k=1,
    )[0]

    is_spam = inquiry_type == "spam"

    if inquiry_type == "spam":
        cust_label, cust_en, cust_zh = ("unknown", ("",), ("",))
        ind_label, ind_en, ind_zh = ("unknown", ("",), ("",))
        prod_label, prod_en, prod_zh = ("unknown", ("",), ("",))
    elif inquiry_type == "marketing":
        cust_label, cust_en, cust_zh = _CUSTOMERS[5]
        ind_label, ind_en, ind_zh = _INDUSTRIES[-1]
        prod_label, prod_en, prod_zh = _PRODUCTS[-1]
    elif inquiry_type == "partnership":
        cust_label, cust_en, cust_zh = rng.choice([_CUSTOMERS[1], _CUSTOMERS[2]])
        ind_label, ind_en, ind_zh = rng.choice(_INDUSTRIES)
        prod_label, prod_en, prod_zh = rng.choice(_PRODUCTS)
    elif inquiry_type in ("other", "unknown"):
        cust_label, cust_en, cust_zh = rng.choice([_CUSTOMERS[-1], _CUSTOMERS[0], _CUSTOMERS[3]])
        ind_label, ind_en, ind_zh = rng.choice([_INDUSTRIES[-1], _INDUSTRIES[0]])
        prod_label, prod_en, prod_zh = rng.choice([_PRODUCTS[-1], _PRODUCTS[2]])
    else:
        cust_label, cust_en, cust_zh = rng.choice(_CUSTOMERS[:5] + (_CUSTOMERS[-1],))
        ind_label, ind_en, ind_zh = rng.choice(_INDUSTRIES)
        prod_label, prod_en, prod_zh = rng.choice(_PRODUCTS)

    cust_txt = rng.choice(cust_en if lang == "en" else cust_zh)
    ind_txt = rng.choice(ind_en if lang == "en" else ind_zh)
    prod_txt = rng.choice(prod_en if lang == "en" else prod_zh)
    ind_label = _SPLIT_INDUSTRY_LABELS.get(ind_txt, ind_label)
    prod_label = _SPLIT_PRODUCT_LABELS.get(prod_txt, prod_label)
    qty = rng.choice(_QUANTITIES)
    noise = rng.choice(_NOISE_EN if lang == "en" else _NOISE_ZH)

    if inquiry_type == "rfq":
        buying_stage = rng.choices(
            ["requesting_quotation", "comparing_suppliers", "negotiation", "ready_to_order"],
            weights=[55, 18, 15, 12],
            k=1,
        )[0]
        if lang == "en":
            if buying_stage == "ready_to_order":
                subject = f"PO ready for {prod_txt or 'parts'}"
                body = f"Hello, {cust_txt}. We accept your quotation and are ready to place the order for {qty} of {prod_txt} ({ind_txt}). Please send proforma invoice.{noise}"
            elif buying_stage == "negotiation":
                subject = f"Target price discussion: {prod_txt or 'RFQ'}"
                body = f"Hi, {cust_txt}. Thanks for the RFQ response on {prod_txt} for {ind_txt}. Your price is high, can you give a discount for {qty}?{noise}"
            elif buying_stage == "comparing_suppliers":
                subject = f"RFQ comparison - {prod_txt or 'equipment'}"
                body = f"Hello, {cust_txt}. We are comparing suppliers for {qty} of {prod_txt} in {ind_txt}. Please quote FOB price and lead time.{noise}"
            else:
                subject = f"RFQ: {qty} {prod_txt or 'industrial parts'}"
                body = f"Hello, {cust_txt}. Please quote {qty} of {prod_txt} for {ind_txt}, FOB Shanghai.{noise}"
        else:
            if buying_stage == "ready_to_order":
                subject = f"确认下单：{prod_txt or '设备'}"
                body = f"您好，{cust_txt}。我们接受报价并准备下单采购 {qty} {prod_txt}（{ind_txt}），请发形式发票。{noise}"
            elif buying_stage == "negotiation":
                subject = f"价格协商：{prod_txt or '询价'}"
                body = f"您好，{cust_txt}。关于 {ind_txt} 用的 {prod_txt}，需要 {qty}，但报价偏高，能否给一些折扣？{noise}"
            elif buying_stage == "comparing_suppliers":
                subject = f"供应商比价询价：{prod_txt or '产品'}"
                body = f"您好，{cust_txt}。我们正在对比几家供应商，需要采购 {qty} {prod_txt}（{ind_txt}），请报价。{noise}"
            else:
                subject = f"询价：{prod_txt or '工业配件'} {qty}"
                body = f"您好，{cust_txt}。需要采购 {qty} {prod_txt}，用于 {ind_txt}，请报价并告知交期。{noise}"
    elif inquiry_type == "product_inquiry":
        buying_stage = rng.choices(["early_research", "comparing_suppliers"], weights=[75, 25], k=1)[0]
        if lang == "en":
            subject = f"Information about {prod_txt or 'your machines'}"
            cmp_phrase = "We are comparing suppliers. " if buying_stage == "comparing_suppliers" else ""
            body = f"Hi, {cust_txt}. {cmp_phrase}Do you supply {prod_txt} for {ind_txt}? Could you send your product catalog and specifications?{noise}"
        else:
            subject = f"产品咨询：{prod_txt or '型号资料'}"
            cmp_phrase = "目前在比价选型。" if buying_stage == "comparing_suppliers" else ""
            body = f"您好，{cust_txt}。{cmp_phrase}想了解一下贵司是否有适用于 {ind_txt} 的 {prod_txt}？请发产品目录和参数。{noise}"
    elif inquiry_type == "quote_follow_up":
        buying_stage = rng.choices(["requesting_quotation", "negotiation"], weights=[65, 35], k=1)[0]
        if lang == "en":
            subject = f"Re: Quotation for {prod_txt or 'parts'}"
            neg_phrase = " Can we discuss a better discount on unit price?" if buying_stage == "negotiation" else ""
            body = f"Hi, {cust_txt}. Following up on the quotation we requested last week for {prod_txt} ({ind_txt}). Any update?{neg_phrase}"
        else:
            subject = f"回复：报价跟进 {prod_txt or ''}"
            neg_phrase = " 另外价格上还能否再优惠一点？" if buying_stage == "negotiation" else ""
            body = f"您好，{cust_txt}。跟进一下上周关于 {ind_txt} {prod_txt} 的报价单，请问有更新吗？{neg_phrase}"
    elif inquiry_type == "order_status":
        buying_stage = "existing_order"
        if lang == "en":
            subject = f"Order status PO-{1000 + index}"
            body = f"Hi, {cust_txt}. Could you share the current production status of our order PO-{1000 + index} for {prod_txt} ({ind_txt})?"
        else:
            subject = f"订单进度查询 PO-{1000 + index}"
            body = f"您好，{cust_txt}。请问我们订购的 {ind_txt} {prod_txt} 订单 PO-{1000 + index} 现在生产到哪里了？"
    elif inquiry_type == "delivery_inquiry":
        buying_stage = "existing_order"
        if lang == "en":
            subject = f"Shipment tracking for {prod_txt or 'order'}"
            body = f"Hello, {cust_txt}. Please send the tracking number and estimated delivery date for our shipment of {prod_txt} ({ind_txt})."
        else:
            subject = f"发货物流查询：{prod_txt or '货物'}"
            body = f"您好，{cust_txt}。请告知我们那批 {ind_txt} {prod_txt} 的快递单号和预计到货时间。"
    elif inquiry_type == "technical_support":
        buying_stage = "existing_order"
        if lang == "en":
            subject = f"Technical support needed: {prod_txt or 'machine'}"
            body = f"Hi, {cust_txt}. The {prod_txt} we bought for {ind_txt} is showing error code E14 and not working properly. We need warranty troubleshooting."
        else:
            subject = f"设备售后故障：{prod_txt or '机器'}"
            body = f"您好，{cust_txt}。我们购买用于 {ind_txt} 的 {prod_txt} 出现故障报警，无法正常启动，请安排技术支持和售后维修。"
    elif inquiry_type == "partnership":
        buying_stage = "early_research"
        if lang == "en":
            subject = f"Distributor partnership for {prod_txt or 'products'}"
            body = f"Hello, {cust_txt}. We would like to become your distributor for {prod_txt} in the {ind_txt} market. Let us discuss agency terms."
        else:
            subject = f"代理合作洽谈：{prod_txt or '设备'}"
            body = f"您好，{cust_txt}。希望成为贵司 {ind_txt} 领域 {prod_txt} 的区域代理，洽谈经销合作。"
    elif inquiry_type == "marketing":
        buying_stage = "unknown"
        if lang == "en":
            subject = "Boost your Google rankings with SEO"
            body = f"Hi, {cust_txt}. We offer SEO services, backlinks, and lead generation packages to grow your website traffic."
        else:
            subject = "谷歌SEO推广与建站服务"
            body = f"您好，{cust_txt}。我们专业提供谷歌SEO优化、外链建设和海外社媒推广服务，助力提升询盘量。"
    elif inquiry_type == "spam":
        buying_stage = "unknown"
        if lang == "en":
            subject = rng.choice(["You won a lottery prize!", "Urgent crypto investment bonus", "Claim free money now"])
            body = "Congratulations! You won a cash reward. Click here to claim free money and double your crypto profits."
        else:
            subject = rng.choice(["恭喜中奖领取现金", "免费领取高收益理财", "点击领取大奖"])
            body = "恭喜您中奖！点击链接免费领取现金大奖，稳赚不赔。"
    elif inquiry_type == "other":
        buying_stage = "unknown"
        if lang == "en":
            subject = rng.choice(["Automatic reply: Out of office", "Invoice copy request", "Address update"])
            body = rng.choice([
                "I am currently out of the office with limited access to email.",
                f"Hi, {cust_txt}. Please update our billing address on file for {ind_txt}.",
            ])
        else:
            subject = rng.choice(["自动回复：休假中", "开票信息变更", "公司地址更新"])
            body = rng.choice([
                "您好，本人目前出差休假中，邮件回复可能会有延迟。",
                f"您好，{cust_txt}。请更新我司的财务开票地址。",
            ])
    else:
        buying_stage = "unknown"
        if lang == "en":
            subject = rng.choice(["Hello", "Quick question", "Following up"])
            body = rng.choice(["Hi there, please call me back.", "Hello, are you available this week?"])
        else:
            subject = rng.choice(["你好", "咨询一下", "联系"])
            body = rng.choice(["你好，方便加个微信沟通吗？", "请问这周方便电话联系吗？"])

    crm: Dict[str, Any] = {}
    if rng.random() < 0.35 and ind_label != "unknown":
        crm["industry"] = ind_txt
    if inquiry_type in ("order_status", "delivery_inquiry", "technical_support") and rng.random() < 0.5:
        crm["stage"] = "customer"

    payload: Dict[str, Any] = {
        "example": True,
        "simulation": True,
        "note": SIMULATION_LABEL,
        "language": lang,
        "email": {
            "subject": subject,
            "body": body,
            "sender": f"sim{index + 1:05d}@example.com",
            "received_at": "2026-12-24T00:00:00Z",
        },
    }
    if crm:
        payload["crm"] = crm

    expected = {
        "inquiry_type": inquiry_type,
        "customer_type": cust_label,
        "industry": ind_label,
        "product_category": prod_label,
        "buying_stage": buying_stage,
        "is_spam": is_spam,
    }
    return payload, expected


def run_simulation(
    count: int = DEFAULT_SIMULATION_COUNT,
    seed: int = DEFAULT_SIMULATION_SEED,
) -> Dict[str, Any]:
    """Run count synthetic labeled inquiry_classification tests and measure exact match rates."""
    if count < 1:
        raise ValueError("count must be at least 1")
    rng = random.Random(seed)

    dim_correct = {d: 0 for d in SCORED_DIMENSIONS}
    exact_all = 0
    by_lang = {
        "en": {"total": 0, "dim_correct": 0, "dim_total": 0, "inquiry_type_correct": 0},
        "zh": {"total": 0, "dim_correct": 0, "dim_total": 0, "inquiry_type_correct": 0},
    }

    for i in range(count):
        payload, expected = _generate_one(rng, i)
        lang = payload["language"]
        decision = classify_inquiry(payload)
        all_ok = True
        by_lang[lang]["total"] += 1
        by_lang[lang]["dim_total"] += len(SCORED_DIMENSIONS)
        for dim in SCORED_DIMENSIONS:
            if decision.get(dim) == expected[dim]:
                dim_correct[dim] += 1
                by_lang[lang]["dim_correct"] += 1
                if dim == "inquiry_type":
                    by_lang[lang]["inquiry_type_correct"] += 1
            else:
                all_ok = False
        if all_ok:
            exact_all += 1

    total_dim_checks = count * len(SCORED_DIMENSIONS)
    total_dim_correct = sum(dim_correct.values())
    mean_dim_acc = total_dim_correct / total_dim_checks

    return {
        "label": SIMULATION_LABEL,
        "is_real_world_evaluation": False,
        "probabilities_available": False,
        "count": count,
        "seed": seed,
        "scored_dimensions": list(SCORED_DIMENSIONS),
        "scoring_rule": (
            "Exact match rate averaged across all 6 generator-labeled dimensions "
            "(inquiry_type, customer_type, industry, product_category, buying_stage, is_spam) "
            "over count * 6 total predictions."
        ),
        "total_dimension_checks": total_dim_checks,
        "total_dimension_correct": total_dim_correct,
        "mean_dimension_accuracy": round(mean_dim_acc, 4),
        "recommended_default_confidence": round(mean_dim_acc, 2),
        "exact_all_dimensions_match_rate": round(exact_all / count, 4),
        "per_dimension_accuracy": {d: round(dim_correct[d] / count, 4) for d in SCORED_DIMENSIONS},
        "by_language": {
            lang: {
                "count": stats["total"],
                "mean_dimension_accuracy": (
                    round(stats["dim_correct"] / stats["dim_total"], 4) if stats["dim_total"] else 0.0
                ),
                "inquiry_type_accuracy": (
                    round(stats["inquiry_type_correct"] / stats["total"], 4) if stats["total"] else 0.0
                ),
            }
            for lang, stats in by_lang.items()
        },
    }
