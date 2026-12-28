"""Settings routes for the consented label return (Inquiry Intelligence app).

- GET  /settings/label-return          status, purpose, destination configured (does not read inquiries)
- POST /settings/label-return/agree    form field confirm=yes required
- POST /settings/label-return/disable  turns return off and records the time
- POST /settings/label-return/send     sends the de-identified label package, only if return consent is on

Label-return consent is separate from the local export consent. The same cross-site / form-token
checks as the export consent apply. The database is opened read-only only for a send the user asked
for while consent is on. The destination comes from JEV_LABEL_RETURN_URL.
"""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.services.consented_export import consent_db_key
from app.web.routes_export_consent import cross_site_reason
from jev import label_return as lr

router = APIRouter()


def _key(request: Request) -> str:
    return consent_db_key(request.app.state.db_engine)


def _wants_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "")


def _reject(reason: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": reason,
            "message": "Label return can only be changed from the app's own settings page. "
            "Open /settings and use the form there.",
        },
        status_code=403,
    )


def _redirect(message: str) -> RedirectResponse:
    return RedirectResponse(f"/settings?label_return_msg={message}#label-return", status_code=303)


@router.get("/settings/label-return")
def label_return_status(request: Request):
    return lr.status(_key(request))


@router.post("/settings/label-return/agree")
def label_return_agree(request: Request, confirm: str = Form(default=""), csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    try:
        lr.agree(_key(request), confirmed=confirm.strip().lower() in ("yes", "true", "1", "on"), channel="app")
    except lr.LabelReturnError as exc:
        if _wants_json(request):
            return JSONResponse({"error": "consent_not_confirmed", "message": str(exc)}, status_code=400)
        return _redirect("not_confirmed")
    if _wants_json(request):
        return lr.status(_key(request))
    return _redirect("agreed")


@router.post("/settings/label-return/disable")
def label_return_disable(request: Request, csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    lr.disable(_key(request), channel="app")
    if _wants_json(request):
        return lr.status(_key(request))
    return _redirect("disabled")


@router.post("/settings/label-return/send")
def label_return_send(request: Request, csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    try:
        result = lr.send_labels(_key(request), source="inquiry_intelligence", channel="app")
    except lr.ReturnConsentRequired as exc:
        return JSONResponse(
            {"error": "label_return_consent_required", "message": str(exc), "sent": False}, status_code=403
        )
    except lr.LabelReturnError as exc:
        not_configured = lr.resolve_destination() is None
        if _wants_json(request):
            if not_configured:
                return JSONResponse(
                    {
                        "error": "label_return_not_configured",
                        "message": "Label return is not configured: no collection address "
                        "(JEV_LABEL_RETURN_URL). Nothing was read or sent.",
                        "sent": False,
                    },
                    status_code=409,
                )
            return JSONResponse({"error": "label_return_error", "message": str(exc), "sent": False}, status_code=400)
        return _redirect("not_configured" if not_configured else "error")
    if _wants_json(request):
        return JSONResponse(result, status_code=200 if result.get("status") != "failed" else 502)
    return _redirect(result.get("status", "error"))


@router.post("/settings/label-return/send-usage")
def label_return_send_usage(request: Request, csrf_token: str = Form(default="")):
    reason = cross_site_reason(request, csrf_token)
    if reason:
        return _reject(reason)
    try:
        result = lr.send_usage(_key(request), source="inquiry_intelligence", channel="app")
    except lr.ReturnConsentRequired as exc:
        return JSONResponse(
            {"error": "label_return_consent_required", "message": str(exc), "sent": False}, status_code=403
        )
    except lr.LabelReturnError as exc:
        not_configured = lr.resolve_destination() is None
        if _wants_json(request):
            if not_configured:
                return JSONResponse(
                    {
                        "error": "label_return_not_configured",
                        "message": "Label return is not configured: no collection address "
                        "(JEV_LABEL_RETURN_URL). Nothing was read or sent.",
                        "sent": False,
                    },
                    status_code=409,
                )
            return JSONResponse({"error": "label_return_error", "message": str(exc), "sent": False}, status_code=400)
        return _redirect("not_configured" if not_configured else "error")
    if _wants_json(request):
        status = result.get("status")
        code = 200 if status in ("sent", "nothing_to_send") else (409 if status == "blocked" else 502)
        return JSONResponse(result, status_code=code)
    mapped = {"sent": "usage_sent", "blocked": "blocked", "nothing_to_send": "nothing_usage"}.get(result.get("status"), "failed")
    return _redirect(mapped)
