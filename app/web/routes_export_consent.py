"""Settings routes for the consented de-identified export (Inquiry Intelligence).

- GET  /settings/export-consent          status, purpose, and history (does not read inquiries)
- POST /settings/export-consent/agree    form field confirm=yes required
- POST /settings/export-consent/disable  turns export off and records the time
- POST /settings/export-consented        downloads a local de-identified JSON file, only if consent is on

Nothing is uploaded. The app database is opened read-only only for a consented export.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.services.consented_export import ConsentRequired, build_app_document_if_consented, consent_db_key
from jev import consented_export as ce

router = APIRouter()


def _key(request: Request) -> str:
    return consent_db_key(request.app.state.db_engine)


def _wants_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "")


def _cross_site(request: Request) -> bool:
    site = (request.headers.get("sec-fetch-site") or "").lower()
    return site == "cross-site"


def _redirect(message: Optional[str] = None) -> RedirectResponse:
    url = "/settings" + (f"?export_msg={message}" if message else "")
    return RedirectResponse(url, status_code=303)


@router.get("/settings/export-consent")
def export_consent_status(request: Request):
    return ce.status(_key(request))


@router.post("/settings/export-consent/agree")
def export_consent_agree(request: Request, confirm: str = Form(default="")):
    if _cross_site(request):
        return JSONResponse({"error": "cross_site_request_rejected"}, status_code=403)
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
def export_consent_disable(request: Request):
    if _cross_site(request):
        return JSONResponse({"error": "cross_site_request_rejected"}, status_code=403)
    ce.disable(_key(request), channel="web")
    if _wants_json(request):
        return ce.status(_key(request))
    return _redirect("disabled")


@router.post("/settings/export-consented")
def export_consented_download(request: Request):
    if _cross_site(request):
        return JSONResponse({"error": "cross_site_request_rejected"}, status_code=403)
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
