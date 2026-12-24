"""HubSpot CRM 安全同步服务（Stage 5）。

核心安全约束：
1. 审批门禁（Approval Gate）：仅 review_status == approved 的询盘可同步，否则 409 Conflict。
2. Phase 1 仅运行 Mock 与 Dry-Run，禁止向真实 HubSpot API 写入或使用真实 Token。
3. 幂等：Mock 与 HTTP 适配均按公司域名 / 联系人邮箱防重，重复触发不建重复记录。
4. 重试策略：429 / 503 指数退避重试，400 / 401 快速失败；所有日志与载荷绝不含 Token。
"""

from __future__ import annotations

import hashlib
import re
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.config import Settings, get_settings
from app.db.models import (
    Classification,
    Company,
    Contact,
    HubSpotSyncLog,
    Inquiry,
    InquiryCompanyNameSource,
    ReviewHistory,
)
from app.services.hubspot_mapping import build_hubspot_write_plan, resolve_hubspot_write_plan
from app.services.inquiry_pipeline import build_effective_decision

logger = logging.getLogger("inquiry_intelligence.hubspot")

RETRYABLE_STATUS_CODES = {429, 502, 503, 504}


def _inquiry_company_name_override(reviews: list[ReviewHistory]) -> str | None:
    """返回该询盘最近一次人工覆盖的公司名（按询盘范围生效，N2）；没有则返回 None。"""
    latest: str | None = None
    for rev in reviews:
        overridden = rev.overridden_fields or {}
        if isinstance(overridden, dict) and overridden.get("company_name"):
            latest = str(overridden["company_name"])
    return latest


def _is_domain_style_name(name: str | None, domain: str | None) -> bool:
    """名称是否只是由发件域名推导出来的占位名（如 sigmetals.com -> "Sigmetals"）。"""
    if not name or not domain:
        return False
    stem = domain.split(".")[0]
    candidates = {domain.lower(), stem.lower(), re.sub(r"[-_]+", " ", stem).strip().title().lower()}
    return name.strip().lower() in candidates


def _domain_derived_candidates(domain: str | None) -> set[str]:
    """域名可能推导出的占位公司名（小写）。"""
    if not domain:
        return set()
    d = domain.strip().lower()
    stem = d.split(".")[0]
    return {d, stem, re.sub(r"[-_]+", " ", stem).strip().title().lower()}


_EMAIL_IN_TEXT_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_CSV_COMPANY_ALIASES = frozenset({"company_name", "company", "organization", "account", "公司", "公司名称", "客户公司"})


def _norm_key(name: Any) -> str:
    return re.sub(r"[\s\-]+", "_", str(name or "").strip().lower())


def _stated_company_texts(inq: Inquiry) -> list[str]:
    """询盘里可能写有客户公司名的文本（已去掉邮箱地址，避免把邮箱域名误当成写出的公司名）。

    - 正文 body_text：签名或 "Company:" 行里的公司名。
    - manual_text 原文：可能带 "Company:" 头；原文为空时保存的是 JSON，其中 company_name
      是解析结果（可能是域名推导的），因此 JSON 形式只取显式的 company 类字段，并且只在
      CSV 导入时使用（CSV 的原文是原始行）。
    - eml 原文：完整邮件，去掉邮箱地址后检查。
    """
    texts: list[str] = [inq.body_text or ""]
    raw = inq.raw_content or ""
    if inq.source_type == "csv_import":
        try:
            row = json.loads(raw)
        except (ValueError, TypeError):
            row = None
        if isinstance(row, dict):
            for k, v in row.items():
                if _norm_key(k) in _CSV_COMPANY_ALIASES and v is not None:
                    texts.append(str(v))
    elif raw.strip().startswith("{"):
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            obj = None
        if isinstance(obj, dict):
            # 原文为空时由解析器生成的 JSON：company_name 可能是域名推导值，不作依据；只看正文。
            texts.append(str(obj.get("body_text") or ""))
        else:
            texts.append(raw)
    else:
        texts.append(raw)
    return [_EMAIL_IN_TEXT_RE.sub(" ", t).lower() for t in texts]


def _name_written_in(name: str, texts: list[str]) -> bool:
    n = name.strip().lower()
    if not n:
        return False
    if re.fullmatch(r"[a-z0-9 .&\-]+", n):
        pat = re.compile(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])")
        return any(pat.search(t) for t in texts)
    return any(n in t for t in texts)


def _inquiry_states_company_name(
    inq: Inquiry,
    company: Company | None,
    company_name_override: str | None,
    company_name_source: str | None = None,
) -> bool:
    """该询盘（或审核人）是否真的给出了公司名，而不是只有按邮箱域名推导的占位名。

    company_name_source 是导入时记下的解析来源（inquiry_company_name_sources）：
    explicit / signature 视为已给出；domain_candidate 表示只是按邮箱域名推导的占位名。
    旧询盘没有这条记录时，按存下的内容还原：
    1. 审核人覆盖的公司名视为已给出。
    2. 没有关联公司时沿用原逻辑。
    3. 看本询盘自己的公司名：不是域名占位名，视为已给出。
    4. 本询盘自己的公司名是域名占位名时：若导入时记录的来源是 domain_candidate，视为未给出；
       旧询盘没有来源记录时，看该名称是否确实写在本询盘原文里（Company 头、签名、CSV 公司列）。
       同域名其他询盘带来的公司名不算本询盘给出的公司名。
    """
    if company_name_override and company_name_override.strip():
        return True
    if company is None:
        return True
    if company_name_source in {"explicit", "signature"}:
        return True
    candidates = _domain_derived_candidates(inq.sender_domain) | _domain_derived_candidates(company.domain)
    parsed = (inq.parsed_company_name or "").strip()
    if parsed:
        if parsed.lower() not in candidates:
            return True
        if company_name_source == "domain_candidate":
            return False
        if company_name_source in {"explicit", "signature"}:
            return True
        return _name_written_in(parsed, _stated_company_texts(inq))
    # 本询盘没有自己的公司名：沿用原逻辑，只有共享公司名是真实名称时才算有公司名。
    shared = (company.name or "").strip()
    return bool(shared) and shared.lower() not in candidates


def _stored_company_name_source(session: Session, inquiry_id: int) -> str | None:
    row = session.get(InquiryCompanyNameSource, inquiry_id)
    return row.source if row is not None else None


def _inquiry_company_name(
    inq: Inquiry,
    company: Company | None,
    company_name_override: str | None,
) -> str | None:
    """同步载荷中的公司名。

    优先级：该询盘自己的人工覆盖 > 共享公司名；但当该询盘自己解析出的公司名
    （签名/正文中的公司名）不是域名占位名、且与共享名称不同时，使用该询盘自己的名称，
    这样同一域名下另一封邮件带来的公司名不会改变本询盘已审核的载荷。
    """
    if company_name_override:
        return company_name_override
    parsed = inq.parsed_company_name
    if company is None:
        return parsed or inq.sender_domain
    if (
        parsed
        and parsed.strip()
        and parsed.strip() != (company.name or "").strip()
        and not _is_domain_style_name(parsed, inq.sender_domain or company.domain)
    ):
        return parsed
    return company.name or parsed or inq.sender_domain


def _build_sanitized_payload(
    inq: Inquiry,
    company: Company | None,
    contact: Contact | None,
    effective_values: dict[str, Any],
    company_name_override: str | None = None,
    company_name_source: str | None = None,
) -> dict[str, Any]:
    company_payload = None
    company_name_missing = False
    if company is not None or inq.parsed_company_name or company_name_override:
        if not _inquiry_states_company_name(inq, company, company_name_override, company_name_source):
            # 公司名只是按邮箱域名推导出来的占位名：按“缺少公司信息”处理，
            # 不在 HubSpot 新建用猜测名称命名的公司，也不把它写进联系人的 company 属性。
            company_name_missing = True
        else:
            company_payload = {
                "name": _inquiry_company_name(inq, company, company_name_override),
                "domain": company.domain if company else None,
                "industry": effective_values.get("industry"),
            }
    full_name = (contact.full_name if contact else inq.sender_name) or ""
    parts = full_name.strip().split(None, 1) if full_name.strip() else []
    firstname = parts[0] if parts else ""
    lastname = parts[1] if len(parts) > 1 else ""
    contact_payload = {
        "email": contact.email if contact else inq.sender_email,
        "firstname": firstname,
        "lastname": lastname,
        "phone": (contact.phone if contact else inq.parsed_phone) or "",
        "company": company_payload["name"] if company_payload else "",
        "inquiry_intent": effective_values.get("inquiry_intent"),
        "product_category": effective_values.get("product_category"),
        "buying_stage": effective_values.get("buying_stage"),
        "lead_score": inq.current_lead_score,
        "priority": inq.current_priority,
    }
    payload = {
        "inquiry_id": inq.id,
        "company": company_payload,
        "contact": contact_payload,
        "associate_contact_to_company": company_payload is not None,
    }
    if company_name_missing:
        payload["company_name_missing"] = True
        payload["sender_email_domain"] = inq.sender_domain
    payload["hubspot_write_plan"] = build_hubspot_write_plan(payload)
    return payload


def _base_idempotency_key(inquiry_id: int, payload: dict[str, Any], sync_mode: str, is_dry_run: bool) -> str:
    canonical = json.dumps(
        {"inquiry_id": inquiry_id, "payload": payload, "sync_mode": sync_mode, "is_dry_run": is_dry_run},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    tag = "dry" if is_dry_run else "sync"
    return f"hs-{inquiry_id}-{sync_mode}-{tag}-{digest}"


class HubSpotPartialWriteError(RuntimeError):
    """同步中途失败，但本次已经在 HubSpot 新建了部分记录（例如公司已建、联系人创建失败）。

    partial 记录本次新建的 ID，便于人工核对；Jev 不会自动删除这些记录。
    """

    def __init__(self, message: str, partial: dict[str, Any]) -> None:
        super().__init__(message)
        self.partial = partial


class HubSpotHttpAdapter:
    """HubSpot CRM v3/v4 HTTP 适配层（仅在测试注入 MockTransport 时执行 HTTP 契约与重试测试）。"""

    def __init__(
        self,
        *,
        base_url: str,
        access_token: str,
        max_retries: int = 3,
        timeout_seconds: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        sleep_fn=time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._access_token = access_token
        self._max_retries = max(0, int(max_retries))
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._sleep_fn = sleep_fn

    def _request(self, client: httpx.Client, method: str, path: str, json_body: dict | None = None) -> tuple[httpx.Response, int]:
        attempts = 0
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }
        while True:
            attempts += 1
            resp = client.request(method, f"{self._base_url}{path}", headers=headers, json=json_body)
            if resp.status_code in RETRYABLE_STATUS_CODES and attempts <= self._max_retries:
                backoff = min(2.0 ** (attempts - 1), 8.0)
                self._sleep_fn(backoff)
                continue
            return resp, attempts

    def sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._transport is None:
            raise AppError(
                403,
                "LIVE_HUBSPOT_DISABLED",
                "当前阶段仅支持 Mock 与 Dry-Run 演练，禁止向真实 HubSpot 写入。",
            )
        total_attempts = 0
        self.last_partial: dict[str, Any] = {}
        try:
            return self._sync(payload)
        except HubSpotPartialWriteError:
            raise
        except Exception as exc:
            partial = dict(self.last_partial)
            if partial.get("company_created_id") or partial.get("contact_created_id"):
                raise HubSpotPartialWriteError(str(exc), partial) from exc
            raise

    def _sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        total_attempts = 0
        company_id: str | None = None
        contact_id: str | None = None
        association_created = False

        skipped: list[str] = []
        company_existed = False
        contact_existed = False
        company_created = False
        contact_created = False
        plan = resolve_hubspot_write_plan(payload)
        warnings: list[str] = list(plan.get("warnings") or [])

        with httpx.Client(transport=self._transport, timeout=self._timeout_seconds) as client:
            comp_plan = plan.get("company")
            if comp_plan:
                comp_props = dict(comp_plan.get("properties") or {})
                domain = comp_props.get("domain")
                if domain:
                    match_filter = {"propertyName": "domain", "operator": "EQ", "value": domain}
                elif comp_props.get("name"):
                    match_filter = {"propertyName": "name", "operator": "EQ", "value": comp_props["name"]}
                else:
                    match_filter = None
                if match_filter:
                    search_resp, att = self._request(
                        client,
                        "POST",
                        "/crm/v3/objects/companies/search",
                        {"filterGroups": [{"filters": [match_filter]}], "limit": 1},
                    )
                    total_attempts = max(total_attempts, att)
                    if search_resp.status_code >= 400:
                        raise RuntimeError(f"HubSpot company search failed: HTTP {search_resp.status_code}")
                    hits = (search_resp.json() or {}).get("results") or []
                    if hits:
                        # 已有公司：不更新、不覆盖，只记录匹配
                        company_id = str(hits[0]["id"])
                        company_existed = True
                        skipped.append("company_exists_not_updated")
                if company_id is None:
                    create_resp, att = self._request(
                        client,
                        "POST",
                        "/crm/v3/objects/companies",
                        {"properties": comp_props},
                    )
                    total_attempts = max(total_attempts, att)
                    if create_resp.status_code >= 400:
                        raise RuntimeError(f"HubSpot company create failed: HTTP {create_resp.status_code}")
                    company_id = str((create_resp.json() or {})["id"])
                    company_created = True
                    self.last_partial["company_created_id"] = company_id

            ct_props = dict((plan.get("contact") or {}).get("properties") or {})
            email = ct_props.get("email")
            if email:
                ct_search, att = self._request(
                    client,
                    "POST",
                    "/crm/v3/objects/contacts/search",
                    {
                        "filterGroups": [{"filters": [{"propertyName": "email", "operator": "EQ", "value": email}]}],
                        "limit": 1,
                    },
                )
                total_attempts = max(total_attempts, att)
                if ct_search.status_code >= 400:
                    raise RuntimeError(f"HubSpot contact search failed: HTTP {ct_search.status_code}")
                ct_hits = (ct_search.json() or {}).get("results") or []
                if ct_hits:
                    # 已有联系人：不 upsert、不覆盖，只记录匹配
                    contact_id = str(ct_hits[0]["id"])
                    contact_existed = True
                    skipped.append("contact_exists_not_updated")
            if contact_id is None:
                create_ct, att = self._request(
                    client,
                    "POST",
                    "/crm/v3/objects/contacts",
                    {"properties": ct_props},
                )
                total_attempts = max(total_attempts, att)
                if create_ct.status_code >= 400:
                    raise RuntimeError(f"HubSpot contact create failed: HTTP {create_ct.status_code}")
                contact_id = str((create_ct.json() or {})["id"])
                contact_created = True
                self.last_partial["contact_created_id"] = contact_id

            # 只在公司和联系人都是本次新建时才建立关联，避免改动已有记录的关联关系
            if company_id and contact_id and (company_existed or contact_existed):
                skipped.append("association_skipped_existing_record")
                if contact_created:
                    # Jev 不建立关联，但 HubSpot 仍可能按新联系人的邮箱域名自动关联到同域名公司
                    warnings.append(
                        "association skipped because a matched record already exists; HubSpot may still "
                        "auto-associate the new contact with a company on its email domain "
                        "('Create and associate companies with contacts'), so check the contact's company in HubSpot"
                    )
            elif contact_created and not company_id:
                warnings.append(
                    "no company in payload; if HubSpot's 'Create and associate companies with contacts' "
                    "setting is on, HubSpot may auto-create or auto-associate a company for the new "
                    "contact's email domain"
                )
            elif company_id and contact_id:

                assoc_resp, att = self._request(
                    client,
                    "PUT",
                    f"/crm/v4/objects/contacts/{contact_id}/associations/default/companies/{company_id}",
                )
                total_attempts = max(total_attempts, att)
                if assoc_resp.status_code >= 400:
                    raise RuntimeError(f"HubSpot association failed: HTTP {assoc_resp.status_code}")
                association_created = True

        return {
            "hubspot_company_id": company_id,
            "hubspot_contact_id": contact_id,
            "association_created": association_created,
            "attempt_count": max(1, total_attempts),
            "response_summary": {
                "company_id": company_id,
                "contact_id": contact_id,
                "association_created": association_created,
                "company_existed": company_existed,
                "contact_existed": contact_existed,
                "skipped": skipped,
                "company_created": company_created,
                "contact_created": contact_created,
                "warnings": warnings,
            },
        }


def _mock_sync_ids(payload: dict[str, Any]) -> dict[str, Any]:
    comp = payload.get("company")
    company_id: str | None = None
    if comp:
        key = (comp.get("domain") or comp.get("name") or "").strip().lower()
        company_id = f"mock-co-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:10]}"
    email_key = str(payload["contact"]["email"]).strip().lower()
    contact_id = f"mock-ct-{hashlib.sha256(email_key.encode('utf-8')).hexdigest()[:10]}"
    return {
        "hubspot_company_id": company_id,
        "hubspot_contact_id": contact_id,
        "association_created": bool(company_id and contact_id),
        "attempt_count": 1,
        "response_summary": {
            "mode": "mock",
            "company_id": company_id,
            "contact_id": contact_id,
            "association_created": bool(company_id and contact_id),
        },
    }


def list_eligible_inquiries(session: Session) -> list[Inquiry]:
    return list(
        session.execute(
            select(Inquiry)
            .where(Inquiry.review_status == "approved")
            .order_by(desc(Inquiry.current_lead_score), desc(Inquiry.received_at), desc(Inquiry.id))
        ).scalars().all()
    )


def sync_inquiries_to_hubspot(
    session: Session,
    *,
    inquiry_ids: list[int],
    dry_run: bool = False,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    sleep_fn=time.sleep,
) -> list[dict[str, Any]]:
    if not inquiry_ids:
        raise AppError(400, "EMPTY_INQUIRY_IDS", "请至少选择一条已批准的询盘。")

    cfg = settings or get_settings()
    inquiries: list[Inquiry] = []
    missing_ids: list[int] = []
    unapproved: list[dict[str, Any]] = []

    for iid in inquiry_ids:
        inq = session.get(Inquiry, iid)
        if inq is None:
            missing_ids.append(iid)
            continue
        if inq.review_status != "approved":
            unapproved.append({"inquiry_id": inq.id, "current_review_status": inq.review_status})
            continue
        inquiries.append(inq)

    if missing_ids:
        raise AppError(404, "INQUIRY_NOT_FOUND", "部分询盘不存在。", {"missing_ids": missing_ids})

    if unapproved:
        raise AppError(
            409,
            "SYNC_REQUIRES_APPROVAL",
            "仅已批准（approved）的询盘允许同步到 HubSpot。",
            {"violating_inquiries": unapproved},
        )

    sync_mode = cfg.effective_hubspot_sync_mode
    if sync_mode == "live" and not dry_run and transport is None:
        raise AppError(
            403,
            "LIVE_HUBSPOT_DISABLED",
            "当前阶段仅支持 Mock 与 Dry-Run 演练，禁止向真实 HubSpot 写入。",
        )

    results: list[dict[str, Any]] = []
    for inq in inquiries:
        company = session.get(Company, inq.company_id) if inq.company_id else None
        contact = session.get(Contact, inq.contact_id) if inq.contact_id else None
        latest_cls = session.execute(
            select(Classification).where(Classification.inquiry_id == inq.id, Classification.is_latest.is_(True))
        ).scalar_one_or_none()
        reviews = session.execute(
            select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(ReviewHistory.created_at, ReviewHistory.id)
        ).scalars().all()
        eff = build_effective_decision(latest_cls, list(reviews))["effective_values"]
        sanitized = _build_sanitized_payload(
            inq,
            company,
            contact,
            eff,
            _inquiry_company_name_override(list(reviews)),
            _stored_company_name_source(session, inq.id),
        )
        base_key = _base_idempotency_key(inq.id, sanitized, sync_mode, dry_run)

        # 幂等保护：非 dry-run 且已存在相同载荷的成功日志时直接复用结果，不重复创建
        if not dry_run:
            existing_ok = session.execute(
                select(HubSpotSyncLog).where(
                    HubSpotSyncLog.idempotency_key == base_key,
                    HubSpotSyncLog.status == "success",
                )
            ).scalar_one_or_none()
            if existing_ok is not None:
                results.append(
                    {
                        "inquiry_id": inq.id,
                        "sync_log_id": existing_ok.id,
                        "sync_mode": existing_ok.sync_mode,
                        "is_dry_run": False,
                        "status": existing_ok.status,
                        "idempotent_replay": True,
                        "attempt_count": existing_ok.attempt_count,
                        "hubspot_company_id": existing_ok.hubspot_company_id,
                        "hubspot_contact_id": existing_ok.hubspot_contact_id,
                        "association_created": bool(existing_ok.association_created),
                        "request_payload_sanitized": existing_ok.request_payload_sanitized,
                        "error_message": None,
                    }
                )
                continue

        # 若该 base_key 已有失败/演练记录，追加短后缀以保留每次审计记录
        existing_any = session.execute(
            select(HubSpotSyncLog.id).where(HubSpotSyncLog.idempotency_key == base_key)
        ).scalar_one_or_none()
        idem_key = f"{base_key}-{uuid.uuid4().hex[:6]}" if existing_any is not None else base_key

        started_at = datetime.now(timezone.utc)
        if dry_run:
            log = HubSpotSyncLog(
                inquiry_id=inq.id,
                idempotency_key=idem_key,
                sync_mode=sync_mode,
                is_dry_run=True,
                status="dry_run_ok",
                attempt_count=1,
                hubspot_company_id=company.hubspot_company_id if company else None,
                hubspot_contact_id=contact.hubspot_contact_id if contact else None,
                association_created=False,
                request_payload_sanitized=sanitized,
                response_summary={"dry_run": True, "would_sync": True},
                error_message=None,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
            )
            session.add(log)
            session.flush()
            results.append(
                {
                    "inquiry_id": inq.id,
                    "sync_log_id": log.id,
                    "sync_mode": log.sync_mode,
                    "is_dry_run": True,
                    "status": log.status,
                    "idempotent_replay": False,
                    "attempt_count": 1,
                    "hubspot_company_id": log.hubspot_company_id,
                    "hubspot_contact_id": log.hubspot_contact_id,
                    "association_created": False,
                    "request_payload_sanitized": sanitized,
                    "error_message": None,
                }
            )
            continue

        try:
            if sync_mode == "live" and transport is not None:
                token = cfg.hubspot_access_token.get_secret_value() if cfg.hubspot_access_token else ""
                adapter = HubSpotHttpAdapter(
                    base_url=cfg.hubspot_api_base_url,
                    access_token=token,
                    max_retries=cfg.hubspot_max_retries,
                    timeout_seconds=cfg.hubspot_timeout_seconds,
                    transport=transport,
                    sleep_fn=sleep_fn,
                )
                out = adapter.sync(sanitized)
            else:
                out = _mock_sync_ids(sanitized)

            if company is not None and out["hubspot_company_id"]:
                company.hubspot_company_id = out["hubspot_company_id"]
            if contact is not None and out["hubspot_contact_id"]:
                contact.hubspot_contact_id = out["hubspot_contact_id"]
            inq.sync_status = "synced"

            log = HubSpotSyncLog(
                inquiry_id=inq.id,
                idempotency_key=idem_key,
                sync_mode=sync_mode,
                is_dry_run=False,
                status="success",
                attempt_count=out["attempt_count"],
                hubspot_company_id=out["hubspot_company_id"],
                hubspot_contact_id=out["hubspot_contact_id"],
                association_created=bool(out["association_created"]),
                request_payload_sanitized=sanitized,
                response_summary=out["response_summary"],
                error_message=None,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
            )
            session.add(log)
            session.flush()
            logger.info("HubSpot sync success inquiry=%s mode=%s company=%s contact=%s", inq.id, sync_mode, log.hubspot_company_id, log.hubspot_contact_id)
        except Exception as exc:
            inq.sync_status = "failed"
            err_msg = str(exc)
            log = HubSpotSyncLog(
                inquiry_id=inq.id,
                idempotency_key=idem_key,
                sync_mode=sync_mode,
                is_dry_run=False,
                status="failed",
                attempt_count=cfg.hubspot_max_retries + 1 if any(str(c) in err_msg for c in RETRYABLE_STATUS_CODES) else 1,
                hubspot_company_id=None,
                hubspot_contact_id=None,
                association_created=False,
                request_payload_sanitized=sanitized,
                response_summary={"error": err_msg},
                error_message=err_msg,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
            )
            partial = dict(getattr(exc, "partial", None) or {})
            summary: dict[str, Any] = {"error": err_msg}
            if partial:
                summary["partial_write"] = partial
                summary["partial_write_note"] = (
                    "records created before the failure were left in HubSpot for manual review; nothing was deleted"
                )
                if partial.get("company_created_id") and not partial.get("contact_created_id"):
                    summary["partial_write_note"] += "; the new company is not linked to a contact by this sync"
            log.hubspot_company_id = partial.get("company_created_id")
            log.hubspot_contact_id = partial.get("contact_created_id")
            log.response_summary = summary
            session.add(log)
            session.flush()
            logger.warning("HubSpot sync failed inquiry=%s mode=%s error=%s", inq.id, sync_mode, err_msg)

        results.append(
            {
                "inquiry_id": inq.id,
                "sync_log_id": log.id,
                "sync_mode": log.sync_mode,
                "is_dry_run": False,
                "status": log.status,
                "idempotent_replay": False,
                "attempt_count": log.attempt_count,
                "hubspot_company_id": log.hubspot_company_id,
                "hubspot_contact_id": log.hubspot_contact_id,
                "association_created": bool(log.association_created),
                "request_payload_sanitized": sanitized,
                "error_message": log.error_message,
            }
        )

    return results
