"""Connections / authorization page for the InquiryOS app.

- GET  /connections                         status cards (reads local encrypted store only)
- POST /connections/imap                    authorize and check an IMAP mailbox (read-only)
- POST /connections/{hubspot|model}         save a token / API key locally (HubSpot: read-only check)
- POST /connections/{gmail|outlook}/authorize  start OAuth if a client id is configured
- GET  /connections/{gmail|outlook}/callback   OAuth callback (state checked; never marks connected here)
- POST /connections/{provider}/disconnect   delete locally stored credentials
- POST /connections/fetch/{provider}        fetch new mail now (only an authorized IMAP mailbox)
- POST /connections/fetch-auto/imap         turn the optional automatic interval on or off

Every POST must come from the app's own page (same form-token and origin checks as consent forms).
Responses never include stored secrets.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.services import connections as cn
from app.services.consented_export import consent_db_key
from app.web.routes_export_consent import cross_site_reason

router = APIRouter()


def _key(request: Request) -> str:
    return consent_db_key(request.app.state.db_engine)


def _confirmed(value: str) -> bool:
    return value.strip().lower() in ("yes", "true", "1", "on")


def _guard(request: Request, token: str):
    reason = cross_site_reason(request, token)
    if reason:
        return JSONResponse({"error": reason, "message": "连接只能在应用自己的连接页面上修改。"}, status_code=403)
    return None


def _back(msg: str, provider: str = "") -> RedirectResponse:
    url = "/connections?msg=" + quote(msg) + ("&provider=" + quote(provider) if provider else "")
    return RedirectResponse(url + "#connections", status_code=303)


def _templates():
    from app.web.routes_pages import templates

    return templates


@router.get("/connections", response_class=HTMLResponse)
def connections_page(request: Request):
    from app.api.deps import get_app_settings
    from app.web.routes_pages import _base_context
    from app.web.routes_export_consent import CSRF_COOKIE, new_form_token

    db = request.app.state.session_factory()
    try:
        ctx = _base_context(request, db, get_app_settings(), "connections")
    finally:
        db.close()
    token = request.cookies.get(CSRF_COOKIE) or new_form_token()
    ctx.update(cn.list_connections(_key(request)))
    ctx["csrf_token"] = token
    ctx["msg"] = request.query_params.get("msg")
    ctx["msg_provider"] = request.query_params.get("provider")
    from app.services import mailbox_fetch as mf

    ctx["fetch"] = mf.fetch_overview(_key(request))
    ctx["fetch_msg"] = request.query_params.get("fetch_msg")
    from app.services import mailbox_fetch as mf

    ctx["fetch_mailboxes"] = mf.fetch_overview(_key(request))
    ctx["fetch_msg"] = request.query_params.get("fetch_msg")
    ctx["fetch_mailbox"] = request.query_params.get("mailbox")
    response = _templates().TemplateResponse(request, "connections.html", ctx)
    response.set_cookie(CSRF_COOKIE, token, httponly=True, samesite="strict")
    return response


@router.get("/connections/status")
def connections_status(request: Request):
    return cn.list_connections(_key(request))


@router.post("/connections/imap")
def connect_imap(request: Request, preset: str = Form("custom"), host: str = Form(""), port: int = Form(993),
                 username: str = Form(""), password: str = Form(""), confirm: str = Form(""),
                 csrf_token: str = Form("")):
    rejected = _guard(request, csrf_token)
    if rejected:
        return rejected
    try:
        result = cn.connect_imap(_key(request), preset=preset, host=host, port=port, username=username,
                                 password=password, confirm=_confirmed(confirm))
    except cn.ConnectionError_ as exc:
        return _back("error:" + str(exc), "imap")
    return _back(result["status"], "imap")


@router.post("/connections/token/{provider}")
def connect_token(request: Request, provider: str, secret: str = Form(""), account: str = Form(""),
                  confirm: str = Form(""), verify: str = Form("yes"), csrf_token: str = Form("")):
    rejected = _guard(request, csrf_token)
    if rejected:
        return rejected
    try:
        result = cn.connect_token(_key(request), provider, secret=secret, account=account,
                                  confirm=_confirmed(confirm), verify_hubspot=_confirmed(verify))
    except cn.ConnectionError_ as exc:
        return _back("error:" + str(exc), provider)
    return _back(result["status"], provider)


@router.post("/connections/oauth/{provider}")
def start_oauth(request: Request, provider: str, confirm: str = Form(""), csrf_token: str = Form("")):
    rejected = _guard(request, csrf_token)
    if rejected:
        return rejected
    redirect_uri = str(request.base_url).rstrip("/") + "/connections/oauth/" + provider + "/callback"
    try:
        result = cn.start_oauth(_key(request), provider, confirm=_confirmed(confirm), redirect_uri=redirect_uri)
    except cn.ConnectionError_ as exc:
        return _back("error:" + str(exc), provider)
    if result.get("authorize_url"):
        return RedirectResponse(result["authorize_url"], status_code=303)
    return _back("oauth_not_configured", provider)


@router.get("/connections/oauth/{provider}/callback")
def oauth_callback(request: Request, provider: str, state: str = "", code: str = "", error: str = ""):
    if provider not in ("gmail", "outlook"):
        return _back("error:不支持的连接类型")
    try:
        cn.finish_oauth(_key(request), provider, state=state, code=code, error=error)
    except cn.ConnectionError_ as exc:
        return _back("error:" + str(exc), provider)
    return _back("oauth_callback", provider)


def _fetch_back(msg: str) -> RedirectResponse:
    return RedirectResponse("/connections?fetch_msg=" + quote(msg) + "#mailbox-fetch", status_code=303)


@router.post("/connections/fetch/{provider}")
def fetch_now(request: Request, provider: str, csrf_token: str = Form("")):
    from app.api.deps import get_app_settings
    from app.services import mailbox_fetch as mf

    rejected = _guard(request, csrf_token)
    if rejected:
        return rejected
    if provider in ("gmail", "outlook"):
        return _fetch_back("error:" + mf.refuse_oauth_fetch(provider).message)
    if provider != "imap":
        return _fetch_back("error:不支持的邮箱类型，没有读取任何邮件。")
    try:
        result = mf.fetch_imap(_key(request), request.app.state.session_factory, trigger="manual",
                               settings=get_app_settings())
    except mf.FetchRefused as exc:
        return _fetch_back("error:" + exc.message)
    if not result.get("ok"):
        return _fetch_back("error:收取失败：" + str(result.get("error")))
    return _fetch_back("fetched")


@router.post("/connections/fetch-auto/imap")
def fetch_auto(request: Request, enabled: str = Form(""), interval_minutes: int = Form(30),
               csrf_token: str = Form("")):
    from app.services import mailbox_fetch as mf

    rejected = _guard(request, csrf_token)
    if rejected:
        return rejected
    turn_on = _confirmed(enabled)
    try:
        mf.set_auto(_key(request), enabled=turn_on, interval_minutes=interval_minutes)
    except mf.FetchRefused as exc:
        return _fetch_back("error:" + exc.message)
    return _fetch_back("auto_on" if turn_on else "auto_off")


@router.get("/connections/fetch-status")
def fetch_status(request: Request):
    from app.services import mailbox_fetch as mf

    return mf.fetch_overview(_key(request))


@router.post("/connections/{provider}/disconnect")
def disconnect(request: Request, provider: str, csrf_token: str = Form("")):
    rejected = _guard(request, csrf_token)
    if rejected:
        return rejected
    try:
        cn.disconnect(_key(request), provider)
    except cn.ConnectionError_ as exc:
        return _back("error:" + str(exc), provider)
    if provider == "imap":
        from app.services import mailbox_fetch as mf

        mf.disable_auto(_key(request))
    return _back("disconnected", provider)
