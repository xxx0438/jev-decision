"""Labeled fictional demo inquiries for InquiryOS (no real customer data)."""

from __future__ import annotations

from typing import Any, Dict, List

DEMO_LABEL = "DEMO / 虚构演示数据：所有公司、联系人和邮箱均为虚构，不对应真实客户。"

_TEMPLATES = [
    # (language, subject, body, company, industry, stage, sender_local)
    ("en", "RFQ: 200 pcs aluminum housings", "Hello, please quote 200 pcs aluminum housings, material 6061, FOB Shanghai. Lead time?", "Example CNC Works", "CNC machining", "", "buyer"),
    ("zh", "询价：数控车床 50 台", "您好，我们是一家贸易公司，需要采购50台数控车床，请报价并告知交期。", "示例贸易有限公司", "机械", "", "caigou"),
    ("en", "Order status PO-2231", "Hi, could you tell me the status of our order PO-2231? When will it ship?", "Sample Auto Parts GmbH", "automotive", "customer", "purchasing"),
    ("zh", "订单进度查询", "请问我们的订单现在到哪里了？什么时候发货？", "示例汽配公司", "汽车零部件", "customer", "order"),
    ("en", "Delivery date for spare parts", "When will the spare parts be delivered to our warehouse? Please share the tracking number.", "Demo Packaging Ltd", "packaging", "customer", "logistics"),
    ("en", "Re: Quotation for hydraulic press", "Following up on the quotation you sent last week. Any update?", "Fictional Press Co", "industrial machinery", "", "info"),
    ("en", "CNC lathe models", "Do you sell CNC lathes? What models do you have? Please send your catalog.", "Example Machine Dealer", "machinery distributor", "", "sales"),
    ("zh", "产品咨询", "您好，想了解一下贵司的加工中心有哪些型号？请发产品目录。", "示例经销商", "机械", "", "jingxiao"),
    ("en", "Machine not working", "The CNC machine we bought is not working, error code E12. We need technical support under warranty.", "Demo Electronics Factory", "electronics", "customer", "maintenance"),
    ("zh", "售后故障", "我们购买的设备出现故障，无法启动，请安排售后维修。", "示例电子厂", "电子", "customer", "shouhou"),
    ("en", "Distributor partnership", "We are a distributor in Poland and would like to become your distributor for CNC machines.", "Fictional Tools Distribution", "machinery", "", "partner"),
    ("zh", "代理合作", "我们是一家贸易公司，希望成为贵司在东南亚的代理，洽谈代理合作。", "示例东南亚贸易", "", "", "hezuo"),
    ("en", "SEO services", "We are a marketing agency offering SEO services and backlinks. We can boost your website.", "Sample Marketing Agency", "", "", "growth"),
    ("en", "You won", "Congratulations! You won a lottery. Click here to claim free money.", "", "", "", "promo"),
    ("en", "Comparing suppliers for presses", "We are comparing suppliers for hydraulic presses. Please send catalog and price.", "Example Construction Supply", "construction", "", "sourcing"),
    ("en", "Ready to order", "We accept your quotation. Please send the proforma invoice, we are ready to place the order.", "Demo Energy Systems", "energy", "", "procure"),
    ("zh", "价格协商", "报价收到，但价格太高，能否给一些折扣？我们的目标价是每台 8000 美元。", "示例机械制造", "机械制造", "negotiation", "buyer"),
    ("en", "Automatic reply: Out of office", "I am out of the office until January 5.", "", "", "", "person"),
    ("en", "Undeliverable: RFQ for CNC parts", "Delivery has failed to these recipients.", "", "", "", "mailer-daemon"),
    ("en", "Sheet metal brackets quote", "Please quote 500 units of stainless steel sheet metal brackets, with drawings attached.", "Fictional Metal Fab", "sheet metal", "", "rfq"),
]

_COUNTRIES = ["Germany", "Poland", "USA", "China", "Brazil", "Vietnam", "Mexico", "Turkey"]


def demo_inquiries(count: int = 100) -> List[Dict[str, Any]]:
    """Return ``count`` fictional demo inquiry payloads, cycling through templates."""
    items: List[Dict[str, Any]] = []
    for i in range(count):
        lang, subject, body, company, industry, stage, local = _TEMPLATES[i % len(_TEMPLATES)]
        n = i + 1
        suffix = f" #{n:03d}"
        crm: Dict[str, Any] = {}
        if company:
            crm["company"] = f"{company} {n:03d}"
        if industry:
            crm["industry"] = industry
        if stage:
            crm["stage"] = stage
        crm["country"] = _COUNTRIES[i % len(_COUNTRIES)]
        items.append(
            {
                "example": True,
                "note": DEMO_LABEL,
                "language": lang,
                "email": {
                    "subject": subject + suffix,
                    "body": body,
                    "sender": f"{local}{n:03d}@example.com",
                    "received_at": f"2026-12-{(i % 23) + 1:02d}T09:00:00Z",
                },
                "crm": crm,
            }
        )
    return items
