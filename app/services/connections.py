"""Local connections and authorization for the InquiryOS app.

Connections: Gmail, Outlook / Microsoft 365, other mailboxes over IMAP (QQ, 163, company mail),
HubSpot, and the model API key.

- Nothing connects without the user's explicit action (a form with the confirm box checked).
- Credentials are stored only on the user's own machine, in a file next to the app database
  (<db>.connections.enc), encrypted with Fernet (cryptography). The key is in <db>.connections.key.
  Both files are created with mode 0600. Neither is part of the package or the repository.
- Status values are only read from local files; listing connections never contacts any service
  and never returns a stored secret.
- Gmail and Outlook use OAuth. If no OAuth client id is configured on this machine
  (JEV_GMAIL_CLIENT_ID / JEV_OUTLOOK_CLIENT_ID), the status is "needs authorization" and the page
  says authorization is not configured yet. The app never ships an OAuth client secret.
- IMAP: connects with SSL, logs in, opens INBOX read-only, logs out. Nothing is sent, moved,
  flagged or deleted.
- HubSpot: checks the token with one read-only GET. The app never writes to HubSpot records
  through this connection.
- Model key: saved locally only; saving does not call the model.
"""

from __future__ import annotations

import imaplib
import json
import os
import re
import secrets
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from cryptography.fernet import Fernet, InvalidToken

STATUS_NOT_CONNECTED = "not_connected"
STATUS_CONNECTED = "connected"
STATUS_NEEDS_AUTH = "needs_authorization"
STATUS_LABELS = {
    STATUS_NOT_CONNECTED: "未连接",
    STATUS_CONNECTED: "已连接",
    STATUS_NEEDS_AUTH: "需要授权",
}

PROVIDERS: dict[str, dict[str, Any]] = {
    "gmail": {
        "name": "Gmail",
        "kind": "oauth",
        "client_id_env": "JEV_GMAIL_CLIENT_ID",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "scope": "https://www.googleapis.com/auth/gmail.readonly",
        "note": "只申请只读权限（gmail.readonly）。应用不会发送邮件。",
    },
    "outlook": {
        "name": "Outlook / Microsoft 365",
        "kind": "oauth",
        "client_id_env": "JEV_OUTLOOK_CLIENT_ID",
        "auth_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "scope": "offline_access Mail.Read",
        "note": "只申请只读权限（Mail.Read）。应用不会发送邮件。",
    },
    "imap": {
        "name": "其他邮箱（IMAP：QQ、163、企业邮箱等）",
        "kind": "imap",
        "note": "使用邮箱服务商提供的授权码或应用专用密码。只读检查收件箱，不发送、不删除、不标记邮件。",
    },
    "hubspot": {
        "name": "HubSpot",
        "kind": "token",
        "note": "保存 Private App 访问令牌，并用一次只读请求检查。连接不会写入或修改已有的 HubSpot 记录。",
    },
    "model": {
        "name": "模型 API 密钥（可选）",
        "kind": "token",
        "note": "可选。不填时使用本地 Jev 规则引擎。保存密钥不会调用模型。",
    },
}

IMAP_PRESETS = {
    "qq": {"label": "QQ 邮箱", "host": "imap.qq.com", "port": 993},
    "163": {"label": "网易 163 邮箱", "host": "imap.163.com", "port": 993},
    "exmail": {"label": "腾讯企业邮箱", "host": "imap.exmail.qq.com", "port": 993},
    "aliyun": {"label": "阿里企业邮箱", "host": "imap.qiye.aliyun.com", "port": 993},
    "custom": {"label": "其他 IMAP 服务器", "host": "", "port": 993},
}

_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


class ConnectionError_(ValueError):
    """A connection request was refused. The message never contains a secret."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _store_paths(db_key: str) -> tuple[Path, Path]:
    base = Path(db_key)
    return base.with_name(base.name + ".connections.enc"), base.with_name(base.name + ".connections.key")


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink()


def _fernet(db_key: str, create: bool) -> Optional[Fernet]:
    _, key_path = _store_paths(db_key)
    if key_path.is_symlink():
        raise ConnectionError_("连接密钥文件是符号链接，已拒绝使用。")
    if not key_path.exists():
        if not create:
            return None
        _write_private(key_path, Fernet.generate_key())
    return Fernet(key_path.read_bytes().strip())


def load_store(db_key: str) -> dict[str, Any]:
    enc_path, _ = _store_paths(db_key)
    if not enc_path.exists() or enc_path.is_symlink():
        return {"connections": {}, "oauth_pending": {}}
    f = _fernet(db_key, create=False)
    if f is None:
        return {"connections": {}, "oauth_pending": {}, "warning": "连接密钥文件缺失，已保存的连接无法读取。"}
    try:
        data = json.loads(f.decrypt(enc_path.read_bytes()).decode("utf-8"))
    except (InvalidToken, ValueError):
        return {"connections": {}, "oauth_pending": {}, "warning": "连接文件无法解密，已忽略。"}
    data.setdefault("connections", {})
    data.setdefault("oauth_pending", {})
    return data


def save_store(db_key: str, data: dict[str, Any]) -> None:
    enc_path, _ = _store_paths(db_key)
    f = _fernet(db_key, create=True)
    assert f is not None
    _write_private(enc_path, f.encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8")))


def _mask_account(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    if "@" in value:
        name, _, domain = value.partition("@")
        return (name[:1] + "***@" + domain) if name else "***@" + domain
    return value[:2] + "***" if len(value) > 2 else "***"


def oauth_client_id(provider: str) -> Optional[str]:
    env = PROVIDERS[provider].get("client_id_env")
    value = (os.environ.get(env) or "").strip() if env else ""
    return value or None


def list_connections(db_key: str) -> dict[str, Any]:
    """Status of every connection, from local files only. Never returns secrets."""
    store = load_store(db_key)
    items = []
    for pid, meta in PROVIDERS.items():
        saved = store["connections"].get(pid) or {}
        status = saved.get("status") or STATUS_NOT_CONNECTED
        oauth_configured = None
        detail = saved.get("detail")
        if meta["kind"] == "oauth":
            oauth_configured = oauth_client_id(pid) is not None
            if status != STATUS_CONNECTED and not oauth_configured:
                status = STATUS_NEEDS_AUTH
                detail = "授权尚未配置：本机没有设置 " + meta["client_id_env"] + "（OAuth 客户端）。目前不能连接 " + meta["name"] + "。"
            elif status != STATUS_CONNECTED:
                status = STATUS_NEEDS_AUTH if saved else STATUS_NOT_CONNECTED
        items.append({
            "id": pid,
            "name": meta["name"],
            "kind": meta["kind"],
            "note": meta["note"],
            "status": status,
            "status_label": STATUS_LABELS[status],
            "account": _mask_account(saved.get("account")),
            "connected_at": saved.get("connected_at"),
            "checked_at": saved.get("checked_at"),
            "detail": detail,
            "oauth_configured": oauth_configured,
            "has_credential": bool(saved.get("secret") or saved.get("tokens")),
            "imap_host": saved.get("host") if pid == "imap" else None,
        })
    return {"connections": items, "warning": store.get("warning"), "imap_presets": IMAP_PRESETS,
            "storage": "encrypted_local_file"}


def _require_confirm(confirm: bool) -> None:
    if not confirm:
        raise ConnectionError_("未勾选确认授权，没有保存任何凭据，也没有连接。")


def check_imap(host: str, port: int, username: str, password: str, timeout: float = 10.0) -> tuple[bool, str]:
    """Read-only login check. Returns (ok, message). Never sends or changes mail."""
    try:
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
        return False, "无法连接 IMAP 服务器：" + type(exc).__name__
    try:
        try:
            conn.login(username, password)
        except imaplib.IMAP4.error:
            return False, "IMAP 登录失败：请检查邮箱地址和授权码。"
        try:
            conn.select("INBOX", readonly=True)
        except imaplib.IMAP4.error:
            pass
        return True, "IMAP 登录成功（只读检查）。"
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def connect_imap(db_key: str, *, preset: str, host: str, port: int, username: str, password: str,
                 confirm: bool, checker: Optional[Callable[..., tuple[bool, str]]] = None) -> dict[str, Any]:
    _require_confirm(confirm)
    preset = preset if preset in IMAP_PRESETS else "custom"
    host = (host or IMAP_PRESETS[preset]["host"]).strip()
    username = (username or "").strip()
    if not host or not _HOST_RE.match(host):
        raise ConnectionError_("IMAP 服务器地址无效。")
    if not (1 <= int(port) <= 65535):
        raise ConnectionError_("端口无效。")
    if not username or not password:
        raise ConnectionError_("请填写邮箱地址和授权码。")
    ok, message = (checker or check_imap)(host, int(port), username, password)
    store = load_store(db_key)
    if not ok:
        store["connections"]["imap"] = {"status": STATUS_NEEDS_AUTH, "account": username, "host": host,
                                        "port": int(port), "checked_at": _now(), "detail": message}
        save_store(db_key, store)
        return {"status": STATUS_NEEDS_AUTH, "message": message}
    store["connections"]["imap"] = {"status": STATUS_CONNECTED, "account": username, "host": host, "port": int(port),
                                    "secret": password, "connected_at": _now(), "checked_at": _now(),
                                    "detail": message}
    save_store(db_key, store)
    return {"status": STATUS_CONNECTED, "message": message}


def _hubspot_check(token: str, timeout: float = 10.0) -> tuple[bool, str]:
    req = urllib.request.Request(
        "https://api.hubapi.com/crm/v3/objects/contacts?limit=1",
        headers={"Authorization": "Bearer " + token},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (True, "HubSpot 令牌只读检查通过。") if 200 <= resp.status < 300 else (False, "HubSpot 返回 HTTP " + str(resp.status))
    except urllib.error.HTTPError as exc:
        return False, "HubSpot 令牌检查失败：HTTP " + str(exc.code)
    except (urllib.error.URLError, OSError, socket.timeout) as exc:
        return False, "无法连接 HubSpot：" + type(exc).__name__


def connect_token(db_key: str, provider: str, *, secret: str, account: str = "", confirm: bool,
                  verify_hubspot: bool = True, hubspot_checker: Optional[Callable[[str], tuple[bool, str]]] = None) -> dict[str, Any]:
    if provider not in ("hubspot", "model"):
        raise ConnectionError_("不支持的连接类型。")
    _require_confirm(confirm)
    secret = (secret or "").strip()
    if not secret:
        raise ConnectionError_("请填写密钥或令牌。")
    store = load_store(db_key)
    if provider == "hubspot" and verify_hubspot:
        ok, message = (hubspot_checker or _hubspot_check)(secret)
        if not ok:
            store["connections"][provider] = {"status": STATUS_NEEDS_AUTH, "checked_at": _now(), "detail": message}
            save_store(db_key, store)
            return {"status": STATUS_NEEDS_AUTH, "message": message}
    else:
        message = "已加密保存在本机，未调用模型验证。" if provider == "model" else "已加密保存在本机，未联网检查。"
    store["connections"][provider] = {"status": STATUS_CONNECTED, "secret": secret, "account": account.strip() or None,
                                      "connected_at": _now(), "checked_at": _now(), "detail": message}
    save_store(db_key, store)
    return {"status": STATUS_CONNECTED, "message": message}


def start_oauth(db_key: str, provider: str, *, confirm: bool, redirect_uri: str) -> dict[str, Any]:
    if provider not in ("gmail", "outlook"):
        raise ConnectionError_("不支持的连接类型。")
    _require_confirm(confirm)
    client_id = oauth_client_id(provider)
    if not client_id:
        return {"status": STATUS_NEEDS_AUTH, "configured": False, "authorize_url": None,
                "message": "授权尚未配置：本机没有设置 " + PROVIDERS[provider]["client_id_env"] + "。没有发起授权。"}
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    import base64
    import hashlib

    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    store = load_store(db_key)
    store["oauth_pending"][provider] = {"state": state, "verifier": verifier, "redirect_uri": redirect_uri, "at": _now()}
    save_store(db_key, store)
    meta = PROVIDERS[provider]
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": meta["scope"],
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if provider == "gmail":
        params["access_type"] = "offline"
        params["prompt"] = "consent"
    return {"status": STATUS_NEEDS_AUTH, "configured": True,
            "authorize_url": meta["auth_url"] + "?" + urllib.parse.urlencode(params),
            "message": "请在服务商页面登录并授权。"}


def finish_oauth(db_key: str, provider: str, *, state: str, code: str = "", error: str = "") -> dict[str, Any]:
    """OAuth callback. Checks state. Token exchange needs the registered client's own setup and is
    not completed here, so the connection is never marked connected by the callback."""
    store = load_store(db_key)
    pending = store["oauth_pending"].get(provider)
    if not pending or not state or not secrets.compare_digest(str(pending.get("state")), str(state)):
        raise ConnectionError_("授权回调的 state 不匹配，已拒绝。")
    store["oauth_pending"].pop(provider, None)
    store["connections"][provider] = {
        "status": STATUS_NEEDS_AUTH,
        "checked_at": _now(),
        "detail": ("授权被拒绝或取消。" if error else "已收到授权回调，但本版本尚未完成令牌交换，邮箱未连接。"),
    }
    save_store(db_key, store)
    return {"status": STATUS_NEEDS_AUTH, "message": store["connections"][provider]["detail"]}


def disconnect(db_key: str, provider: str) -> dict[str, Any]:
    if provider not in PROVIDERS:
        raise ConnectionError_("不支持的连接类型。")
    store = load_store(db_key)
    store["connections"].pop(provider, None)
    store["oauth_pending"].pop(provider, None)
    save_store(db_key, store)
    return {"status": STATUS_NOT_CONNECTED, "message": "已删除本机保存的连接凭据。"}
