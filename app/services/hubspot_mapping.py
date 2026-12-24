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

质疑审核 5ab6046 后补充（2026-12-24）：
6. 载荷没有公司、联系人却使用企业邮箱域名时也给出 warning（M2）：HubSpot 的
   “Create and associate companies with contacts” 会按邮箱域名自动新建一家无名称公司。
7. 域名比较前先规范化：去掉协议、路径、端口和开头的 ``www.``；一方是另一方的子域名
   （如 mail.acme.de 与 acme.de）视为一致，不再误报。
8. 行业 ``energy`` 映射到 HubSpot 枚举 OIL_ENERGY。
9. 载荷中已存的 ``hubspot_write_plan`` 不再直接使用，始终按 company/contact 重新生成，
   避免手工或旧版本计划绕过属性白名单和行业枚举映射。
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
    "energy": "OIL_ENERGY",
    "plastics": "PLASTICS",
}

# HubSpot 邮箱校验拒绝的保留/测试顶级域
RESERVED_EMAIL_TLDS = frozenset({"example", "invalid", "test", "localhost", "local"})

# 写入 HubSpot 时允许的属性（其余一律丢弃）
ALLOWED_COMPANY_PROPERTIES = frozenset({"name", "domain", "industry", "description"})
ALLOWED_CONTACT_PROPERTIES = frozenset({"email", "firstname", "lastname", "phone", "company", "message"})
# HubSpot company industry 枚举中本映射会用到的值
HUBSPOT_INDUSTRY_VALUES = frozenset(INDUSTRY_TO_HUBSPOT.values())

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


def normalize_domain(domain: str | None) -> str | None:
    """规范化域名：小写、去协议/路径/端口、去开头的 www. 和末尾的点。"""
    d = _clean(domain)
    if not d:
        return None
    d = d.lower()
    if "://" in d:
        d = d.split("://", 1)[1]
    d = d.split("/", 1)[0].split("?", 1)[0]
    if "@" in d:
        d = d.rsplit("@", 1)[1]
    d = d.split(":", 1)[0].strip(".")
    while d.startswith("www."):
        d = d[4:]
    return d or None


MULTI_PART_PUBLIC_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk", "plc.uk",
    "com.au", "net.au", "org.au", "edu.au", "co.nz", "org.nz",
    "co.jp", "or.jp", "ne.jp", "com.cn", "net.cn", "org.cn",
    "com.br", "com.mx", "com.sg", "com.hk", "com.tw", "co.kr", "co.in", "co.za",
    "com.tr", "com.ar", "co.il",
})


def domains_related(a: str | None, b: str | None) -> bool:
    """两个域名相同，或其中一个是另一个的子域名。"""
    na, nb = normalize_domain(a), normalize_domain(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    parent, child = (na, nb) if len(na) < len(nb) else (nb, na)
    if not child.endswith("." + parent):
        return False
    # 公共后缀（如 co.uk）不算上级域名
    return parent not in MULTI_PART_PUBLIC_SUFFIXES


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

    email_domain = normalize_domain(_email_domain(email))
    if email_domain and not is_free_email_domain(email_domain):
        if not comp:
            warnings.append(
                f"payload has no company but contact email is on company domain '{email_domain}'; "
                "if HubSpot's 'Create and associate companies with contacts' setting is on, HubSpot may "
                "auto-create an unnamed company for that domain when the contact is created"
            )
        elif company_domain is None:
            warnings.append(
                "company has no domain but contact email is on a company domain; "
                "HubSpot may auto-create a separate company for that domain"
            )
        elif not domains_related(company_domain, email_domain):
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


def resolve_hubspot_write_plan(payload: dict[str, Any]) -> dict[str, Any]:
    """同步时使用的写入计划：始终由载荷的 company/contact 重新生成。

    载荷里已存的 ``hubspot_write_plan`` 不直接使用（它可能是旧版本或手工构造的，
    例如带有 HubSpot 不存在的联系人属性或非法 industry 值）。只有在载荷既没有
    company 也没有 contact、却带有计划时，才对该计划做白名单清洗后使用。
    """
    stored = payload.get("hubspot_write_plan")
    if "company" in payload or "contact" in payload or not isinstance(stored, dict):
        return build_hubspot_write_plan(payload)
    return sanitize_hubspot_write_plan(stored)


def sanitize_hubspot_write_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """按属性白名单清洗一个写入计划，并丢弃非法的 industry 枚举值。"""
    warnings = [str(w) for w in (plan.get("warnings") or [])]
    comp = plan.get("company")
    company_out = None
    if isinstance(comp, dict):
        props = {}
        for k, v in (comp.get("properties") or {}).items():
            if k not in ALLOWED_COMPANY_PROPERTIES:
                warnings.append(f"dropped company property '{k}' not allowed for HubSpot sync")
                continue
            if v is None or str(v).strip() == "":
                continue
            if k == "industry" and str(v) not in HUBSPOT_INDUSTRY_VALUES:
                warnings.append(f"dropped invalid HubSpot industry value '{v}'")
                continue
            props[k] = str(v)
        company_out = {"properties": props}
    ct_props: dict[str, str] = {}
    for k, v in ((plan.get("contact") or {}).get("properties") or {}).items():
        if k not in ALLOWED_CONTACT_PROPERTIES:
            warnings.append(f"dropped contact property '{k}' not allowed for HubSpot sync")
            continue
        if v is None or str(v).strip() == "":
            continue
        ct_props[k] = str(v)
    return {
        "company": company_out,
        "contact": {"properties": ct_props},
        "associate_contact_to_company": bool(plan.get("associate_contact_to_company")) and company_out is not None,
        "warnings": warnings,
    }
