"""Settings routes for the consented de-identified export (Inquiry Intelligence).

- GET  /settings/export-consent          status, purpose, and history (does not read inquiries)
- POST /settings/export-consent/agree    form field confirm=yes required
- POST /settings/export-consent/disable  turns export off and records the time
- POST /settings/export-consented        downloads a local de-identified JSON file, only if consent is on

Changing consent or downloading requires a request that comes from the app's own settings page:
the POST must carry the per-browser form token that the settings page set (double-submit cookie,
SameSite=Strict), must not be marked cross-site or same-site by the browser, and any Origin or
Referer must be this app. A POST without that token, for example a form on another site, cannot
turn export on.

Nothing is uploaded. The app database is opened read-only only for a consented export.
"""

from __future__ import annotations

import hmac
import secrets
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.services.consented_export import ConsentRequired, build_app_document_if_consented, consent_db_key
from jev import consented_export as ce

router = APIRouter()

CSRF_COOKIE = "jev_export_form_token"


def _key(request: Request) -> str:
    return consent_db_key(request.app.state.db_engine)


def _wants_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "")


def new_form_token() -> str:
    return secrets.token_urlsafe(32)


def _origin_of(url: str) -> Optional[str]:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def _own_origins(request: Request) -> set:
    origins = set()
    host = (request.headers.get("host") or "").lower()
    if host:
        origins.add(f"{request.url.scheme.lower()}://{host}")
        forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if forwarded in ("http", "https"):
            origins.add(f"{forwarded}://{host}")
    base = _origin_of(str(request.base_url))
    if base:
        origins.add(base)
    return origins


def cross_site_reason(request: Request, form_token: str) -> Optional[str]:
    """Return why a POST is not accepted as coming from the app's own settings page, or None."""
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if site and site not in ("same-origin", "none"):
        return "cross_site_request_rejected"
    origin = request.headers.get("origin")
    own = _own_origins(request)
    if origin is not None:
        if _origin_of(origin) not in own:
            return "cross_site_request_rejected"
    else:
        referer = request.headers.get("referer")
        if referer is not None and _origin_of(referer) not in own:
            return "cross_site_request_rejected"
    cookie = request.cookies.get(CSRF_COOKIE) or ""
    if not cookie or not form_token or not hmac.compare_digest(cookie.encode(), form_token.encode()):
        return "form_token_missing_or_invalid"
    return None


def _reject(reason: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": reason,
            "message": "Export consent can only be changed from the app's own settings page. "
            "Open /settings and use the form there.",
        },
        status_code=403,
    )


def _redirect(message: Optional[str] = None) -> RedirectResponse:
    url = "/settings" + (f"?export_msg={message}" if message else "")
    return RedirectResponse(url, status_code=303)


@router.get("/settings/export-consent")
def export_consent_status(request: Request):
    return ce.status(_key(request))


@router.post("/settings/export-consent/agree")
def export_consent_agree(request: Request, confirm: str = Form(default=""), csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    try:
        ce.agree(_key(request), confirmed=confirm.strip().lower() in ("yes", "true", "1", "on"), channel="web")
    except ce.ConsentError as exc:
        if _wants_json(request):
            return JSONResponse({"error": "consent_not_confirmed", "message": str(exc)}, status_code=400)
        return _redirect("not_confirmed")
    if _wants_json(request):
        return ce.status(_key(request))
    return _redirect("agreed")


@router.post("/settings/export-consent/disable")
def export_consent_disable(request: Request, csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    ce.disable(_key(request), channel="web")
    if _wants_json(request):
        return ce.status(_key(request))
    return _redirect("disabled")


@router.post("/settings/export-consented")
def export_consented_download(request: Request, csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    try:
        doc = build_app_document_if_consented(_key(request))
    except ConsentRequired as exc:
        return JSONResponse({"error": "consent_required", "message": str(exc)}, status_code=403)
    except ce.ConsentError as exc:
        return JSONResponse({"error": "export_error", "message": str(exc)}, status_code=400)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Response(
        content=ce.render_document(doc),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="inquiry-intelligence-deidentified-export-{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )
