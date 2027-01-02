"""Authorized read-only mailbox collection for the InquiryOS app.

After the user has connected an IMAP mailbox on the Connections page (explicit consent, credentials
in the local encrypted store), the app can read new messages from INBOX and import them as inquiries
through the existing parser and Jev classification pipeline. Manual import (paste / .eml / .csv) stays.

- Reading happens only when the IMAP connection is "connected" AND the user pressed "fetch now",
  or the user turned on the automatic interval (off by default).
- The mailbox is opened with EXAMINE (readonly select) and messages are read with BODY.PEEK[],
  so messages are not marked read, moved, flagged, deleted or replied to. No STORE/COPY/EXPUNGE.
- Deduplication: a local ledger of imported (account, uidvalidity, uid) plus the existing
  message-id / content-hash duplicate check in the ingestion service.
- First run imports messages received in the last INITIAL_LOOKBACK_DAYS days; later runs read
  messages with UID greater than the last processed UID. Up to MAX_PER_RUN messages per run.
- A message that fails to read, parse or import is kept in a bounded retry list (per account and
  UIDVALIDITY) and is read again on the next runs until it succeeds, so a later UID that succeeded
  does not make the failed message unreachable. Retries stay read-only (BODY.PEEK[]).
- Gmail and Outlook use OAuth; token exchange is not implemented in this version, so they are never
  "connected" and fetching from them is refused with "mailbox not authorized".
- Fetch state (settings, counters, UID ledger) is kept in <db>.mailbox-fetch.json next to the
  database. It holds no credentials. Credentials are read from the encrypted connection store only
  for the duration of a fetch and are never logged or written to the fetch state.
"""

from __future__ import annotations

import imaplib
import json
import logging
import os
import re
import secrets
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from app.services import connections as cn

logger = logging.getLogger("inquiry_intelligence.mailbox_fetch")

INITIAL_LOOKBACK_DAYS = 30
MAX_PER_RUN = 200
# Reading attachments can take up to a minute per email. After this long a run stops, and the next
# run goes on with the emails that are left.
MAX_RUN_SECONDS = 120
ALLOWED_INTERVALS = (5, 15, 30, 60, 180, 360, 720, 1440)
DEFAULT_INTERVAL = 30
SCHEDULER_TICK_SECONDS = 30
LEDGER_MAX = 20000
RETRY_MAX = 1000  # failed UIDs kept for retry; beyond this the cursor is held back instead
RETRY_DISPLAY_MAX = 50

MAILBOX_PROVIDERS = ("imap", "gmail", "outlook")

_fetch_lock = threading.Lock()
_state_lock = threading.RLock()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def state_path(db_key: str) -> Path:
    base = Path(db_key)
    return base.with_name(base.name + ".mailbox-fetch.json")


def _default_state() -> dict[str, Any]:
    return {
        "auto_enabled": False,
        "interval_minutes": DEFAULT_INTERVAL,
        "auto_changed_at": None,
        "last_fetch_at": None,
        "last_trigger": None,
        "last_result": None,
        "last_imported": 0,
        "last_duplicates": 0,
        "last_failed": 0,
        "last_seen": 0,
        "last_remaining": 0,
        "last_error": None,
        "last_failures": [],
        "total_imported": 0,
        "cursor": {},
        "ledger": [],
        "retry": [],
    }


def load_state(db_key: str) -> dict[str, Any]:
    path = state_path(db_key)
    state = _default_state()
    if path.exists() and not path.is_symlink():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                state.update(data)
        except (OSError, ValueError):
            pass
    state["auto_enabled"] = bool(state.get("auto_enabled"))
    if state.get("interval_minutes") not in ALLOWED_INTERVALS:
        state["interval_minutes"] = DEFAULT_INTERVAL
    return state


def save_state(db_key: str, state: dict[str, Any]) -> None:
    path = state_path(db_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def mailbox_statuses(db_key: str) -> dict[str, dict[str, Any]]:
    items = {c["id"]: c for c in cn.list_connections(db_key)["connections"]}
    return {p: items[p] for p in MAILBOX_PROVIDERS if p in items}


def _imap_credentials(db_key: str) -> Optional[dict[str, Any]]:
    """Return saved IMAP connection details if the mailbox is authorized (connected), else None."""
    store = cn.load_store(db_key)
    saved = store["connections"].get("imap") or {}
    if saved.get("status") != cn.STATUS_CONNECTED or not saved.get("secret"):
        return None
    return saved


def fetch_overview(db_key: str) -> dict[str, Any]:
    """What the Connections page shows. Reads local files only; never contacts a mailbox."""
    state = load_state(db_key)
    statuses = mailbox_statuses(db_key)
    imap = statuses.get("imap", {})
    imap_ready = _imap_credentials(db_key) is not None
    mailboxes = []
    for pid in MAILBOX_PROVIDERS:
        c = statuses.get(pid, {})
        if pid == "imap":
            can_fetch = imap_ready
            reason = None if can_fetch else "邮箱未授权：请先在下方连接 IMAP 邮箱（检查并连接成功后才能收取）。"
        else:
            can_fetch = False
            reason = "邮箱未授权：" + c.get("name", pid) + " 尚未完成授权连接，本版本不能从 " + c.get("name", pid) + " 收取邮件。"
        mailboxes.append({
            "id": pid,
            "name": c.get("name", pid),
            "status": c.get("status"),
            "status_label": c.get("status_label"),
            "account": c.get("account") if pid == "imap" else None,
            "can_fetch": can_fetch,
            "reason": reason,
        })
    return {
        "mailboxes": mailboxes,
        "imap_ready": imap_ready,
        "imap_account": imap.get("account"),
        "auto_enabled": state["auto_enabled"],
        "interval_minutes": state["interval_minutes"],
        "allowed_intervals": list(ALLOWED_INTERVALS),
        "last_fetch_at": state.get("last_fetch_at"),
        "last_trigger": state.get("last_trigger"),
        "last_result": state.get("last_result"),
        "last_imported": state.get("last_imported", 0),
        "last_duplicates": state.get("last_duplicates", 0),
        "last_failed": state.get("last_failed", 0),
        "last_seen": state.get("last_seen", 0),
        "last_remaining": state.get("last_remaining", 0),
        "last_error": state.get("last_error"),
        "last_failures": state.get("last_failures", []),
        "pending_retries": _pending_retries(state),
        "retry_max": RETRY_MAX,
        "total_imported": state.get("total_imported", 0),
        "initial_lookback_days": INITIAL_LOOKBACK_DAYS,
    }


def _retry_entries(state: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for item in state.get("retry") or []:
        if not isinstance(item, dict):
            continue
        try:
            uid = int(item.get("uid"))
        except (TypeError, ValueError):
            continue
        if uid <= 0:
            continue
        out.append({"account_key": item.get("account_key"), "uidvalidity": item.get("uidvalidity"), "uid": uid,
                    "attempts": int(item.get("attempts") or 0), "error": str(item.get("error") or "")[:200],
                    "first_failed_at": item.get("first_failed_at"), "last_failed_at": item.get("last_failed_at")})
    return out


def _pending_retries(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Failed messages still waiting for a retry, for the current mailbox only (no credentials)."""
    cursor = state.get("cursor") or {}
    items = [e for e in _retry_entries(state)
             if e["account_key"] == cursor.get("account_key") and e["uidvalidity"] == cursor.get("uidvalidity")]
    items.sort(key=lambda e: e["uid"])
    return [{"uid": e["uid"], "attempts": e["attempts"], "error": e["error"]} for e in items[:RETRY_DISPLAY_MAX]]


class FetchRefused(ValueError):
    """The fetch was not started. Nothing was read from any mailbox."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def set_auto(db_key: str, *, enabled: bool, interval_minutes: int) -> dict[str, Any]:
    if enabled and _imap_credentials(db_key) is None:
        raise FetchRefused("mailbox_not_authorized", "邮箱未授权：IMAP 邮箱尚未连接，不能开启定时自动收取。")
    if interval_minutes not in ALLOWED_INTERVALS:
        raise FetchRefused("invalid_interval", "自动收取间隔无效。")
    with _state_lock:
        state = load_state(db_key)
        state["auto_enabled"] = bool(enabled)
        state["interval_minutes"] = int(interval_minutes)
        state["auto_changed_at"] = _iso(_now())
        save_state(db_key, state)
    return {"auto_enabled": bool(enabled), "interval_minutes": int(interval_minutes)}


def disable_auto(db_key: str) -> None:
    with _state_lock:
        state = load_state(db_key)
        if state.get("auto_enabled"):
            state["auto_enabled"] = False
            state["auto_changed_at"] = _iso(_now())
            save_state(db_key, state)


def open_imap(host: str, port: int, timeout: float = 20.0):
    """Open an SSL IMAP connection. Tests replace this with a local fake IMAP server."""
    return imaplib.IMAP4_SSL(host, int(port), ssl_context=ssl.create_default_context(), timeout=timeout)


_UID_RE = re.compile(rb"UID (\d+)")


def _extract_message(data: Any) -> tuple[Optional[int], Optional[bytes]]:
    uid = None
    raw = None
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2:
            meta = item[0] if isinstance(item[0], bytes) else str(item[0]).encode()
            m = _UID_RE.search(meta)
            if m:
                uid = int(m.group(1))
            if isinstance(item[1], (bytes, bytearray)):
                raw = bytes(item[1])
        elif isinstance(item, (bytes, bytearray)):
            m = _UID_RE.search(bytes(item))
            if m and uid is None:
                uid = int(m.group(1))
    return uid, raw


def _uidvalidity(conn) -> Optional[str]:
    try:
        typ, data = conn.response("UIDVALIDITY")
        if data and data[0]:
            value = data[0]
            return value.decode() if isinstance(value, bytes) else str(value)
    except Exception:
        pass
    return None


def read_new_messages(creds: dict[str, Any], cursor: dict[str, Any], *,
                      opener: Optional[Callable[..., Any]] = None,
                      now: Optional[datetime] = None,
                      retry_uids: Optional[list[int]] = None) -> dict[str, Any]:
    """Read new messages read-only. Returns {"messages": [(uid, bytes)], "uidvalidity", "last_uid",
    "remaining", "error"}. retry_uids are earlier failed UIDs (same account and UIDVALIDITY) that are
    read again first; "gone" lists retry UIDs the server reports as no longer in INBOX.
    Never changes flags."""
    opener = opener or open_imap
    host, port = creds.get("host"), int(creds.get("port") or 993)
    account_key = (creds.get("account") or "") + "@" + str(host)
    try:
        conn = opener(host, port)
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
        return {"error": "无法连接 IMAP 服务器：" + type(exc).__name__}
    try:
        try:
            conn.login(creds.get("account") or "", creds.get("secret") or "")
        except imaplib.IMAP4.error:
            return {"error": "IMAP 登录失败：邮箱授权可能已失效，请在连接页重新连接。"}
        typ, _ = conn.select("INBOX", readonly=True)  # EXAMINE: read-only
        if typ != "OK":
            return {"error": "无法只读打开收件箱（INBOX）。"}
        uidvalidity = _uidvalidity(conn)
        same_box = (cursor.get("account_key") == account_key and cursor.get("uidvalidity") == uidvalidity
                    and cursor.get("last_uid") is not None)
        if same_box:
            typ, data = conn.uid("SEARCH", None, "UID", str(int(cursor["last_uid"]) + 1) + ":*")
        else:
            since = ((now or _now()) - timedelta(days=INITIAL_LOOKBACK_DAYS)).strftime("%d-%b-%Y")
            typ, data = conn.uid("SEARCH", None, "SINCE", since)
        if typ != "OK":
            return {"error": "IMAP 搜索失败。"}
        raw_ids = (data[0] or b"") if data else b""
        if isinstance(raw_ids, str):
            raw_ids = raw_ids.encode()
        uids = sorted({int(x) for x in raw_ids.split() if x.isdigit()})
        if same_box:
            # "n:*" always returns the highest UID even when it is below n.
            uids = [u for u in uids if u > int(cursor["last_uid"])]
        batch, rest = uids[:MAX_PER_RUN], uids[MAX_PER_RUN:]
        messages = []
        failures = []
        gone = []
        retried = []
        # Retry earlier failures first (only valid while UIDVALIDITY is unchanged).
        pending = sorted({int(u) for u in (retry_uids or [])}) if same_box else []
        pending = [u for u in pending if u not in set(batch)]
        if pending:
            typ, data = conn.uid("SEARCH", None, "UID", ",".join(str(u) for u in pending))
            if typ == "OK":
                found_raw = (data[0] or b"") if data else b""
                if isinstance(found_raw, str):
                    found_raw = found_raw.encode()
                present = {int(x) for x in found_raw.split() if x.isdigit()}
            else:
                present = set(pending)  # cannot tell; try to read them
            for uid in pending:
                if uid not in present:
                    gone.append(uid)  # removed from INBOX by the user; nothing left to import
                    continue
                retried.append(uid)
                typ, data = conn.uid("FETCH", str(uid), "(UID BODY.PEEK[])")
                got_uid, raw = _extract_message(data) if typ == "OK" else (None, None)
                if raw is None:
                    failures.append({"uid": uid, "error": "读取邮件失败", "retry": True})
                else:
                    messages.append((uid, raw))
        last_uid = int(cursor["last_uid"]) if same_box else None
        for uid in batch:
            typ, data = conn.uid("FETCH", str(uid), "(UID BODY.PEEK[])")
            got_uid, raw = _extract_message(data) if typ == "OK" else (None, None)
            if raw is None:
                failures.append({"uid": uid, "error": "读取邮件失败"})
            else:
                messages.append((uid, raw))
            last_uid = uid if last_uid is None else max(last_uid, uid)
        return {"messages": messages, "failures": failures, "uidvalidity": uidvalidity,
                "account_key": account_key, "last_uid": last_uid, "remaining": len(rest),
                "seen": len(batch), "retried": retried, "gone": gone, "same_box": same_box,
                "batch_max": max(batch) if batch else None, "batch": list(batch), "error": None}
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
        return {"error": "IMAP 读取出错：" + type(exc).__name__}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def fetch_imap(db_key: str, session_factory, *, trigger: str, settings=None,
               opener: Optional[Callable[..., Any]] = None) -> dict[str, Any]:
    """Fetch new mail from the authorized IMAP mailbox and import it as inquiries.

    trigger is "manual" (user pressed fetch now) or "auto" (user enabled the interval).
    """
    if trigger not in ("manual", "auto"):
        raise FetchRefused("invalid_trigger", "未知的收取方式。")
    creds = _imap_credentials(db_key)
    if creds is None:
        raise FetchRefused("mailbox_not_authorized", "邮箱未授权：IMAP 邮箱尚未连接，没有读取任何邮件。")
    if trigger == "auto" and not load_state(db_key).get("auto_enabled"):
        raise FetchRefused("auto_disabled", "定时自动收取未开启，没有读取任何邮件。")
    if not _fetch_lock.acquire(blocking=False):
        raise FetchRefused("fetch_running", "上一次收取还没有结束，请稍后再试。")
    try:
        from app.services.email_parser import EmailParseError, parse_eml_bytes
        from app.services.ingestion_service import ingest_parsed_email

        state = load_state(db_key)
        prev_retry = _retry_entries(state)
        cur = state.get("cursor") or {}
        retry_uids = [e["uid"] for e in prev_retry
                      if e["account_key"] == cur.get("account_key") and e["uidvalidity"] == cur.get("uidvalidity")]
        result = read_new_messages(creds, cur, opener=opener, retry_uids=retry_uids)
        started = _iso(_now())
        if result.get("error"):
            with _state_lock:
                state = load_state(db_key)
                state.update(last_fetch_at=started, last_trigger=trigger, last_result="error",
                             last_error=result["error"], last_imported=0, last_duplicates=0,
                             last_failed=1, last_seen=0, last_remaining=0,
                             last_failures=[{"error": result["error"]}])
                save_state(db_key, state)
            logger.warning("Mailbox fetch failed (%s): %s", trigger, result["error"])
            return {"ok": False, "error": result["error"], "imported": 0, "duplicates": 0, "failed": 1}

        ledger = set(state.get("ledger") or [])
        imported = duplicates = 0
        failures = list(result.get("failures") or [])
        resolved: set[int] = set(result.get("gone") or [])
        session = session_factory()
        run_ends = time.monotonic() + MAX_RUN_SECONDS
        left: list[int] = []
        try:
            for position, (uid, raw) in enumerate(result["messages"]):
                if position and time.monotonic() >= run_ends:
                    left = [later for later, _raw in result["messages"][position:]]
                    break
                key = result["account_key"] + "|" + str(result.get("uidvalidity")) + "|" + str(uid)
                if key in ledger:
                    duplicates += 1
                    resolved.add(uid)
                    continue
                try:
                    parsed = parse_eml_bytes(raw)
                except EmailParseError as exc:
                    failures.append({"uid": uid, "error": str(exc)[:200]})
                    continue
                except Exception as exc:  # malformed message
                    failures.append({"uid": uid, "error": "邮件无法解析：" + type(exc).__name__})
                    continue
                try:
                    outcome = ingest_parsed_email(session, parsed, source_type="eml_upload", source_filename="imap:INBOX",
                                                  settings=settings)
                    session.commit()
                except Exception as exc:
                    session.rollback()
                    failures.append({"uid": uid, "error": "导入失败：" + type(exc).__name__})
                    continue
                resolved.add(uid)
                if outcome.duplicate:
                    duplicates += 1
                else:
                    imported += 1
                ledger.add(key)
        finally:
            session.close()

        new_mail_left = [u for u in left if u in set(result.get("batch") or [])]
        seen = result.get("seen", 0) - len(new_mail_left)
        remaining = result.get("remaining", 0) + len(left)
        with _state_lock:
            state = load_state(db_key)
            ledger_list = list(state.get("ledger") or [])
            ledger_list += [k for k in ledger if k not in set(ledger_list)]
            cursor = dict(state.get("cursor") or {})
            if result.get("last_uid") is not None:
                cursor = {"account_key": result["account_key"], "uidvalidity": result.get("uidvalidity"),
                          "last_uid": min(new_mail_left) - 1 if new_mail_left else result["last_uid"]}
            elif not cursor or cursor.get("account_key") != result["account_key"]:
                cursor = {"account_key": result["account_key"], "uidvalidity": result.get("uidvalidity"),
                          "last_uid": 0}
            # Retry list: keep earlier failures of this mailbox that were not resolved, add new failures.
            ak, uv = result["account_key"], result.get("uidvalidity")
            failed_now = {int(f["uid"]): f for f in failures if f.get("uid") is not None}
            retry: dict[int, dict[str, Any]] = {}
            for e in prev_retry:
                if e["account_key"] == ak and e["uidvalidity"] == uv and e["uid"] not in resolved:
                    retry[e["uid"]] = dict(e)
            for uid, f in failed_now.items():
                entry = retry.get(uid) or {"account_key": ak, "uidvalidity": uv, "uid": uid, "attempts": 0,
                                           "first_failed_at": started}
                entry["attempts"] = int(entry.get("attempts") or 0) + 1
                entry["error"] = str(f.get("error") or "")[:200]
                entry["last_failed_at"] = started
                retry[uid] = entry
            retry_list = [retry[u] for u in sorted(retry)]
            if len(retry_list) > RETRY_MAX:
                # Too many failures to track one by one: keep the lowest UIDs in the list and hold the
                # cursor back so the others are found again by the normal "new mail" search.
                overflow = retry_list[RETRY_MAX:]
                retry_list = retry_list[:RETRY_MAX]
                hold = min(e["uid"] for e in overflow) - 1
                if cursor.get("last_uid") is not None and int(cursor["last_uid"]) > hold:
                    cursor = dict(cursor, last_uid=max(hold, 0))
            state.update(
                last_fetch_at=started, last_trigger=trigger,
                last_result="ok" if not failures else "partial",
                last_error=None, last_imported=imported, last_duplicates=duplicates,
                last_failed=len(failures), last_seen=seen, last_remaining=remaining, last_failures=failures[:20],
                total_imported=int(state.get("total_imported") or 0) + imported,
                cursor=cursor, ledger=ledger_list[-LEDGER_MAX:], retry=retry_list,
            )
            save_state(db_key, state)
        logger.info("Mailbox fetch (%s): seen=%s imported=%s duplicates=%s failed=%s", trigger,
                    seen, imported, duplicates, len(failures))
        return {"ok": True, "imported": imported, "duplicates": duplicates, "failed": len(failures),
                "seen": seen, "remaining": remaining,
                "retried": len(result.get("retried") or []), "pending_retries": len(retry_list)}
    finally:
        _fetch_lock.release()


def refuse_oauth_fetch(provider: str) -> FetchRefused:
    name = cn.PROVIDERS.get(provider, {}).get("name", provider)
    return FetchRefused("mailbox_not_authorized", "邮箱未授权：" + name + " 尚未完成授权连接，没有读取任何邮件。")


# --- optional automatic interval (off until the user turns it on) ---------------------------------

class AutoFetchScheduler:
    def __init__(self, db_key_fn: Callable[[], str], session_factory_fn: Callable[[], Any],
                 settings_fn: Optional[Callable[[], Any]] = None, tick: float = SCHEDULER_TICK_SECONDS) -> None:
        self.db_key_fn = db_key_fn
        self.session_factory_fn = session_factory_fn
        self.settings_fn = settings_fn
        self.tick = tick
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def due(self, db_key: str) -> bool:
        state = load_state(db_key)
        if not state.get("auto_enabled"):
            return False
        if _imap_credentials(db_key) is None:
            return False
        last = _parse_iso(state.get("last_fetch_at"))
        changed = _parse_iso(state.get("auto_changed_at"))
        anchors = [t for t in (last, changed) if t is not None]
        if not anchors:
            return True
        return _now() >= max(anchors) + timedelta(minutes=int(state["interval_minutes"]))

    def run_once(self) -> Optional[dict[str, Any]]:
        db_key = self.db_key_fn()
        if not self.due(db_key):
            return None
        try:
            return fetch_imap(db_key, self.session_factory_fn(), trigger="auto",
                              settings=self.settings_fn() if self.settings_fn else None)
        except FetchRefused:
            return None

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.run_once()
            except Exception as exc:  # keep the scheduler alive; never log credentials
                logger.warning("Automatic mailbox fetch error: %s", type(exc).__name__)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="mailbox-auto-fetch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
