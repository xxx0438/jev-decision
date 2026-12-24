"""把 Jev 同步载荷映射为 HubSpot 可写入的属性（2026-12-24 HubSpot 内测后新增）。

内测发现的问题与处理：
1. 联系人载荷里的 inquiry_intent / product_category / buying_stage / lead_score / priority
   在 HubSpot 联系人上不存在，直接写入会被拒绝或丢失。这里改为写入标准属性 ``message``，
   以一行可读文本保留这些分类结果。
2. 公司 ``industry`` 是 HubSpot 枚举；Jev 的行业代码（如 heavy_equipment）不是合法枚举值。
   这里映射到 HubSpot 枚举；无法映射（unknown/other/自定义）时不写 industry，原代码保留在 description。
3. HubSpot 拒绝 .example 等保留顶级域的邮箱（公司 domain 可以用）。这里提前标出，避免写入时报错。
4. HubSpot 的“Create and associate companies with contacts”设置会按联系人邮箱域名自动建公司；
   当公司 domain 与联系人邮箱域名不一致时，会出现一个无名称的重复公司。这里给出 warning。
5. 空字符串不发送，避免覆盖或写入空值。
"""

from __future__ import annotations

from typing import Any

from app.services.email_parser import is_free_email_domain

TEST_LABEL = "JEV-INTERNAL-TEST"

# Jev 行业代码 -> HubSpot company industry 枚举值
INDUSTRY_TO_HUBSPOT: dict[str, str] = {
    "automotive": "AUTOMOTIVE",
    "heavy_equipment": "MACHINERY",
    "industrial_machinery": "MACHINERY",
    "aerospace": "AVIATION_AEROSPACE",
    "medical_devices": "MEDICAL_DEVICES",
    "electronics": "ELECTRICAL_ELECTRONIC_MANUFACTURING",
    "robotics_automation": "INDUSTRIAL_AUTOMATION",
    "hydraulics_pneumatics": "MACHINERY",
    "pumps_valves": "MACHINERY",
    "rail_transport": "RAILROAD_MANUFACTURE",
    "construction": "CONSTRUCTION",
    "agriculture": "MACHINERY",
    "consumer_products": "CONSUMER_GOODS",
    "plastics": "PLASTICS",
}

# HubSpot 邮箱校验拒绝的保留/测试顶级域
RESERVED_EMAIL_TLDS = frozenset({"example", "invalid", "test", "localhost", "local"})

CONTACT_CLASSIFICATION_FIELDS = (
    "inquiry_intent",
    "product_category",
    "buying_stage",
    "lead_score",
    "priority",
)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _email_domain(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    return email.rsplit("@", 1)[1].strip().lower() or None


def map_industry(code: str | None) -> str | None:
    if not code:
        return None
    return INDUSTRY_TO_HUBSPOT.get(code.strip().lower())


def build_hubspot_write_plan(payload: dict[str, Any], *, test_label: str | None = None) -> dict[str, Any]:
    """返回 {company: {properties}, contact: {properties}, associate, warnings}。

    test_label 非空时给公司名、联系人名字加前缀，并在 description/message 开头标注，
    仅用于内测记录。
    """
    warnings: list[str] = []
    label = _clean(test_label)

    comp = payload.get("company")
    company_props: dict[str, str] | None = None
    company_domain: str | None = None
    if comp:
        company_domain = _clean(comp.get("domain"))
        if company_domain:
            company_domain = company_domain.lower()
        name = _clean(comp.get("name")) or company_domain
        company_props = {}
        if name:
            company_props["name"] = f"{label} {name}" if label and not name.startswith(label) else name
        if company_domain:
            company_props["domain"] = company_domain
        industry_code = _clean(comp.get("industry"))
        mapped = map_industry(industry_code)
        if mapped:
            company_props["industry"] = mapped
        elif industry_code and industry_code.lower() not in {"unknown", "other"}:
            warnings.append(f"industry '{industry_code}' has no HubSpot enum mapping; industry left empty")
        desc_parts = [p for p in (label, f"jev industry: {industry_code}" if industry_code else None) if p]
        if desc_parts:
            company_props["description"] = " | ".join(desc_parts)

    ct = payload.get("contact") or {}
    email = _clean(ct.get("email"))
    email = email.lower() if email else None
    contact_props: dict[str, str] = {}
    if email:
        contact_props["email"] = email
        tld = (_email_domain(email) or "").rsplit(".", 1)[-1]
        if tld in RESERVED_EMAIL_TLDS:
            warnings.append(f"contact email uses reserved TLD '.{tld}', which HubSpot rejects")
    first = _clean(ct.get("firstname"))
    last = _clean(ct.get("lastname"))
    if label:
        first = f"{label} {first}" if first else label
    if first:
        contact_props["firstname"] = first
    if last:
        contact_props["lastname"] = last
    phone = _clean(ct.get("phone"))
    if phone:
        contact_props["phone"] = phone
    contact_company = _clean(ct.get("company")) or (company_props or {}).get("name")
    if contact_company:
        if label and not contact_company.startswith(label):
            contact_company = f"{label} {contact_company}"
        contact_props["company"] = contact_company

    cls_parts = [f"{k}: {ct.get(k)}" for k in CONTACT_CLASSIFICATION_FIELDS if _clean(ct.get(k)) is not None]
    msg_parts = ([label] if label else []) + ([f"inquiry #{payload.get('inquiry_id')}"] if payload.get("inquiry_id") else []) + cls_parts
    if msg_parts:
        contact_props["message"] = " | ".join(msg_parts)

    email_domain = _email_domain(email)
    if comp and email_domain and not is_free_email_domain(email_domain):
        if company_domain is None:
            warnings.append(
                "company has no domain but contact email is on a company domain; "
                "HubSpot may auto-create a separate company for that domain"
            )
        elif company_domain != email_domain:
            warnings.append(
                f"company domain '{company_domain}' differs from contact email domain '{email_domain}'; "
                "HubSpot may auto-create a separate company for the email domain"
            )

    return {
        "company": {"properties": company_props} if company_props is not None else None,
        "contact": {"properties": contact_props},
        "associate_contact_to_company": bool(payload.get("associate_contact_to_company")) and company_props is not None,
        "warnings": warnings,
    }
