"""Read-only InquiryOS browse pages and JSON endpoints for the local stdlib HTTP server."""

from __future__ import annotations

import html
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode

from . import inquiry_store as store
from .inquiry_classification import (
    BUYING_STAGES,
    CUSTOMER_TYPES,
    INDUSTRIES,
    INQUIRY_TYPES,
    PRODUCT_CATEGORIES,
)

OPTIONS = {
    "inquiry_type": INQUIRY_TYPES,
    "customer_type": CUSTOMER_TYPES,
    "industry": INDUSTRIES,
    "product_category": PRODUCT_CATEGORIES,
    "buying_stage": BUYING_STAGES,
}

_STYLE = """
body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:24px;color:#1d2433;background:#f7f8fa}
h1{font-size:22px;margin:0 0 4px} .muted{color:#667085;font-size:13px}
.demo{display:inline-block;background:#fff4d6;border:1px solid #e0b84c;color:#7a5300;border-radius:4px;padding:1px 6px;font-size:12px}
form.filters{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0;background:#fff;padding:12px;border:1px solid #e4e7ec;border-radius:8px}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e4e7ec}
th,td{border-bottom:1px solid #eceef2;padding:6px 8px;text-align:left;font-size:13px;vertical-align:top}
th{background:#f0f2f5} a{color:#1f4fd1;text-decoration:none}
pre{background:#fff;border:1px solid #e4e7ec;padding:12px;overflow:auto;white-space:pre-wrap}
.banner{background:#eef4ff;border:1px solid #b9ccf5;padding:8px 12px;border-radius:6px;margin:12px 0;font-size:13px}
"""


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{_e(title)}</title><style>{_STYLE}</style></head><body>{body}</body></html>"
    ).encode("utf-8")


def _first(params: Dict[str, List[str]], key: str) -> Optional[str]:
    vals = params.get(key)
    return vals[0] if vals and vals[0] != "" else None


def _int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def query_from_params(params: Dict[str, List[str]]) -> Dict[str, Any]:
    spam = _first(params, "spam")
    demo = _first(params, "demo")
    return {
        "q": _first(params, "q"),
        "filters": {f: _first(params, f) for f in OPTIONS if _first(params, f)},
        "is_spam": None if spam is None else spam == "yes",
        "is_demo": None if demo is None else demo == "yes",
        "min_intent": _int(_first(params, "min_intent")),
        "min_urgency": _int(_first(params, "min_urgency")),
        "sort": _first(params, "sort") or "id",
        "limit": _int(_first(params, "limit")) or 50,
        "offset": _int(_first(params, "offset")) or 0,
    }


def _select(name: str, options: Tuple[str, ...], current: Optional[str], any_label: str = "any") -> str:
    opts = [f"<option value=''>{_e(any_label)}</option>"]
    for o in options:
        sel = " selected" if o == current else ""
        opts.append(f"<option value='{_e(o)}'{sel}>{_e(o)}</option>")
    return f"<label>{_e(name)}<br><select name='{_e(name)}'>{''.join(opts)}</select></label>"


def render_list(conn, params: Dict[str, List[str]]) -> bytes:
    query = query_from_params(params)
    result = store.list_inquiries(conn, **query)
    stats = store.summary(conn)
    parts = [
        "<h1>InquiryOS inquiries (Jev)</h1>",
        f"<div class='muted'>{stats['total']} inquiries stored, {stats['demo']} labeled demo. "
        "Classification: offline Jev rules, not evaluated; probabilities unavailable.</div>",
        "<form class='filters' method='get' action='/inquiries'>",
        f"<label>search<br><input name='q' value='{_e(query['q'] or '')}' placeholder='subject, body, company'></label>",
    ]
    for field, options in OPTIONS.items():
        parts.append(_select(field, options, query["filters"].get(field)))
    parts.append(_select("spam", ("yes", "no"), None if query["is_spam"] is None else ("yes" if query["is_spam"] else "no")))
    parts.append(_select("demo", ("yes", "no"), None if query["is_demo"] is None else ("yes" if query["is_demo"] else "no")))
    parts.append(_select("min_intent", ("1", "2", "3", "4", "5"), None if query["min_intent"] is None else str(query["min_intent"])))
    parts.append(_select("sort", ("id", "newest", "intent", "urgency"), query["sort"], any_label="id"))
    parts.append("<div style='align-self:end'><button type='submit'>Filter</button> <a href='/inquiries'>reset</a></div></form>")
    parts.append(f"<div class='muted'>{result['total']} match(es)</div>")
    parts.append(
        "<table><tr><th>ID</th><th>Subject</th><th>Company</th><th>Inquiry type</th><th>Customer</th>"
        "<th>Industry</th><th>Product</th><th>Stage</th><th>Intent</th><th>Urgency</th><th>Spam</th><th>Triage branch</th></tr>"
    )
    for it in result["items"]:
        demo = " <span class='demo'>DEMO</span>" if it["is_demo"] else ""
        subject = it["subject"] or "(no subject)"
        parts.append(
            f"<tr><td><a href='/inquiries/{it['id']}'>{it['id']}</a></td>"
            f"<td><a href='/inquiries/{it['id']}'>{_e(subject)}</a>{demo}</td>"
            f"<td>{_e(it['company'])}</td><td>{_e(it['inquiry_type'])}</td><td>{_e(it['customer_type'])}</td>"
            f"<td>{_e(it['industry'])}</td><td>{_e(it['product_category'])}</td><td>{_e(it['buying_stage'])}</td>"
            f"<td>{_e(it['purchase_intent_score'])}</td><td>{_e(it['urgency_score'])}</td>"
            f"<td>{'yes' if it['is_spam'] else 'no'}</td><td>{_e(it['triage_next_branch'])}</td></tr>"
        )
    parts.append("</table>")
    nav = []
    base = {k: v[0] for k, v in params.items() if v and k != "offset"}
    if result["offset"] > 0:
        nav.append(f"<a href='/inquiries?{urlencode({**base, 'offset': max(0, result['offset'] - result['limit'])})}'>previous</a>")
    if result["offset"] + result["limit"] < result["total"]:
        nav.append(f"<a href='/inquiries?{urlencode({**base, 'offset': result['offset'] + result['limit']})}'>next</a>")
    if nav:
        parts.append("<p>" + " | ".join(nav) + "</p>")
    return _page("InquiryOS inquiries", "".join(parts))


def render_detail(conn, inquiry_id: int) -> Optional[bytes]:
    import json

    item = store.get_inquiry(conn, inquiry_id)
    if item is None:
        return None
    demo = ""
    if item["is_demo"]:
        demo = f"<div class='banner'><span class='demo'>DEMO</span> {_e(item['demo_label'] or 'Labeled demo data.')}</div>"
    latest = [c for c in item["classifications"] if c["is_latest"]]
    parts = [
        "<p><a href='/inquiries'>&larr; back to list</a></p>",
        f"<h1>Inquiry #{item['id']}: {_e(item['subject'] or '(no subject)')}</h1>",
        demo,
        "<table>",
        f"<tr><th>Sender</th><td>{_e(item['sender'])}</td></tr>",
        f"<tr><th>Company</th><td>{_e(item['company'])}</td></tr>",
        f"<tr><th>CRM industry</th><td>{_e(item['crm_industry'])}</td></tr>",
        f"<tr><th>CRM stage</th><td>{_e(item['crm_stage'])}</td></tr>",
        f"<tr><th>Received</th><td>{_e(item['received_at'])}</td></tr>",
        f"<tr><th>Source</th><td>{_e(item['source_type'])} {_e(item['source_name'])} {_e(item['source_location'])}</td></tr>",
        "</table>",
        "<h2>Body</h2>",
        f"<pre>{_e(item['body'] or '')}</pre>",
    ]
    for c in latest:
        env = c["original_output"]
        parts.append(f"<h2>Latest {html.escape(c['scenario'])} (version {c['version']})</h2>")
        parts.append(f"<pre>{_e(json.dumps(env, ensure_ascii=False, indent=2))}</pre>")
    parts.append("<h2>Original input payload</h2>")
    parts.append(f"<pre>{_e(json.dumps(item['payload'], ensure_ascii=False, indent=2))}</pre>")
    older = [c for c in item["classifications"] if not c["is_latest"]]
    if older:
        parts.append(f"<p class='muted'>{len(older)} earlier classification version(s) kept.</p>")
    return _page(f"Inquiry {item['id']}", "".join(parts))


def parse_query(query: str) -> Dict[str, List[str]]:
    return parse_qs(query, keep_blank_values=True)
