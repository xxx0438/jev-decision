"""InquiryOS local web pages (browse, import, human review) and form helpers for the stdlib HTTP server."""

from __future__ import annotations

import email as _stdlib_email
from email import policy as _email_policy
import html
import json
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
h1{font-size:22px;margin:0 0 6px} h2{font-size:17px;margin:20px 0 8px}
.muted{color:#667085;font-size:13px}
.nav{display:flex;gap:14px;margin-bottom:14px;font-size:14px}
.demo{display:inline-block;background:#fff4d6;border:1px solid #e0b84c;color:#7a5300;border-radius:4px;padding:1px 6px;font-size:12px}
.badge{display:inline-block;border-radius:4px;padding:1px 6px;font-size:12px;border:1px solid #d0d5dd;background:#f2f4f7;color:#344054}
.badge-approved{background:#ecfdf3;border-color:#a6f4c5;color:#067647}
.badge-corrected{background:#eff8ff;border-color:#b2ddff;color:#175cd3}
.badge-rejected{background:#fef3f2;border-color:#fecdca;color:#b42318}
form.filters{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0;background:#fff;padding:12px;border:1px solid #e4e7ec;border-radius:8px}
.card{background:#fff;border:1px solid #e4e7ec;border-radius:8px;padding:14px;margin:14px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px}
label{font-size:12px;color:#344054;display:block}
input[type=text],input[type=file],select,textarea{width:100%;box-sizing:border-box;padding:6px 8px;border:1px solid #d0d5dd;border-radius:6px;font-size:13px;font-family:inherit;margin-top:3px}
textarea{min-height:90px}
button{background:#1f4fd1;color:#fff;border:none;border-radius:6px;padding:7px 14px;font-size:13px;cursor:pointer}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e4e7ec}
th,td{border-bottom:1px solid #eceef2;padding:6px 8px;text-align:left;font-size:13px;vertical-align:top}
th{background:#f0f2f5} a{color:#1f4fd1;text-decoration:none}
pre{background:#fff;border:1px solid #e4e7ec;padding:12px;overflow:auto;white-space:pre-wrap;font-size:12px}
.banner{background:#eef4ff;border:1px solid #b9ccf5;padding:8px 12px;border-radius:6px;margin:12px 0;font-size:13px}
.banner-ok{background:#ecfdf3;border:1px solid #a6f4c5;color:#067647}
.banner-err{background:#fef3f2;border:1px solid #fecdca;color:#b42318}
"""


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _nav() -> str:
    return (
        "<div class='nav'>"
        "<a href='/inquiries'>Inquiries</a>"
        "<a href='/inquiries/import'>Import (Paste / EML / CSV)</a>"
        "<a href='/inquiries/taxonomy'>Categories &amp; custom fields</a>"
        "</div>"
    )


def _page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{_e(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{_nav()}{body}</body></html>"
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


def _format_confidence(confidence: Any, probabilities_available: Any) -> str:
    if confidence is None:
        return "unavailable"
    if not probabilities_available:
        return f"{confidence} (default)"
    return str(confidence)


def _review_badge(status: str) -> str:
    cls = {
        "approved": "badge badge-approved",
        "corrected": "badge badge-corrected",
        "rejected": "badge badge-rejected",
    }.get(status, "badge")
    return f"<span class='{cls}'>{_e(status)}</span>"


def query_from_params(params: Dict[str, List[str]]) -> Dict[str, Any]:
    spam = _first(params, "spam")
    demo = _first(params, "demo")
    return {
        "q": _first(params, "q"),
        "filters": {f: _first(params, f) for f in OPTIONS if _first(params, f)},
        "is_spam": None if spam is None else spam == "yes",
        "is_demo": None if demo is None else demo == "yes",
        "review_status": _first(params, "review_status"),
        "min_intent": _int(_first(params, "min_intent")),
        "min_urgency": _int(_first(params, "min_urgency")),
        "sort": _first(params, "sort") or "id",
        "limit": _int(_first(params, "limit")) or 50,
        "offset": _int(_first(params, "offset")) or 0,
    }


def _select(
    name: str,
    options: Tuple[str, ...],
    current: Optional[str],
    any_label: Optional[str] = "any",
) -> str:
    opts = []
    if any_label is not None:
        opts.append(f"<option value=''>{_e(any_label)}</option>")
    for o in options:
        sel = " selected" if o == current else ""
        opts.append(f"<option value='{_e(o)}'{sel}>{_e(o)}</option>")
    return f"<label>{_e(name)}<br><select name='{_e(name)}'>{''.join(opts)}</select></label>"


def parse_form_data(content_type: str, raw: bytes) -> Tuple[Dict[str, str], Dict[str, Tuple[str, bytes]]]:
    """Parse application/x-www-form-urlencoded or multipart/form-data without deprecated cgi."""
    ctype = (content_type or "").strip()
    fields: Dict[str, str] = {}
    files: Dict[str, Tuple[str, bytes]] = {}
    if ctype.lower().startswith("multipart/form-data"):
        header_bytes = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
        msg = _stdlib_email.message_from_bytes(header_bytes + raw, policy=_email_policy.default)
        if not msg.is_multipart():
            raise ValueError("Invalid multipart/form-data body.")
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if filename is not None:
                files[str(name)] = (str(filename), payload)
            else:
                fields[str(name)] = payload.decode("utf-8", errors="replace")
        return fields, files

    parsed = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
    for k, vals in parsed.items():
        fields[k] = vals[0] if vals else ""
    return fields, files


def render_list(conn, params: Dict[str, List[str]]) -> bytes:
    query = query_from_params(params)
    result = store.list_inquiries(conn, **query)
    stats = store.summary(conn)
    parts = [
        "<h1>InquiryOS inquiries (Jev)</h1>",
        f"<div class='muted'>{stats['total']} inquiries stored, {stats['demo']} labeled demo, "
        f"{stats['reviewed']} human-reviewed. "
        "Classification: offline Jev rules, not evaluated; confidence uses default 0.628, the mean overall confidence from a local run over the HubSpot company backup (probabilities_available=false; not real-world accuracy, not agreement with manual sorting, and not a model probability).</div>",
        "<form class='filters' method='get' action='/inquiries'>",
        f"<label>search<br><input type='text' name='q' value='{_e(query['q'] or '')}' placeholder='subject, body, company'></label>",
    ]
    for field, options in OPTIONS.items():
        parts.append(_select(field, options, query["filters"].get(field)))
    parts.append(_select("review_status", store.REVIEW_FILTER_STATUSES, query["review_status"]))
    parts.append(_select("spam", ("yes", "no"), _first(params, "spam")))
    parts.append(_select("demo", ("yes", "no"), _first(params, "demo")))
    parts.append(_select("min_intent", ("1", "2", "3", "4", "5"), _first(params, "min_intent")))
    parts.append(_select("min_urgency", ("1", "2", "3", "4", "5"), _first(params, "min_urgency")))
    parts.append(_select("sort", ("id", "newest", "intent", "urgency"), query["sort"], "default"))
    parts.append("<label>&nbsp;<br><button type='submit'>Filter</button> <a href='/inquiries'>reset</a></label>")
    parts.append("</form>")
    parts.append(
        f"<p class='muted'>Showing {len(result['items'])} of {result['total']} matching inquiries "
        f"(offset {result['offset']}).</p>"
    )
    tax_fields = configured_taxonomy_fields(store.get_taxonomy_config(conn))
    tax_headers = "".join(f"<th>{_e(name)}<div class='muted'>configured</div></th>" for name, _k, _a in tax_fields)
    parts.append(
        "<table><tr><th>ID</th><th>Subject / Company</th><th>Type</th><th>Customer</th>"
        "<th>Industry</th><th>Product</th><th>Stage</th><th>Intent</th><th>Urgency</th>"
        "<th>Confidence</th><th>Review</th><th>Spam</th>" + tax_headers + "</tr>"
    )
    for row in result["items"]:
        demo_tag = " <span class='demo'>DEMO</span>" if row["is_demo"] else ""
        conf_str = _format_confidence(row.get("confidence"), row.get("probabilities_available"))
        rev_status = row.get("review_status") or "unreviewed"
        eff_note = ""
        if row.get("effective_inquiry_type") and row["effective_inquiry_type"] != row.get("inquiry_type"):
            eff_note = f"<div class='muted'>reviewed: {_e(row['effective_inquiry_type'])}</div>"
        cell = (
            f"<tr><td><a href='/inquiries/{row['id']}'>{row['id']}</a></td>"
            f"<td><a href='/inquiries/{row['id']}'>{_e(row['subject'] or '(no subject)')}</a>{demo_tag}"
            f"<div class='muted'>{_e(row['company'] or row['sender'] or '')}</div></td>"
            f"<td>{_e(row['inquiry_type'])}{eff_note}</td><td>{_e(row['customer_type'])}</td>"
            f"<td>{_e(row['industry'])}</td><td>{_e(row['product_category'])}</td>"
            f"<td>{_e(row['buying_stage'])}</td><td>{_e(row['purchase_intent_score'])}</td>"
            f"<td>{_e(row['urgency_score'])}</td>"
            f"<td class='muted'>{_e(conf_str)}</td>"
            f"<td>{_review_badge(rev_status)}</td>"
            f"<td>{'yes' if row['is_spam'] else 'no'}</td>"
        )
        if tax_fields:
            assigned = store.get_taxonomy_assignments(conn, row["id"])
            for name, _k, _a in tax_fields:
                v = (assigned.get(name) or {}).get("value")
                cell += f"<td>{_e(v) if v not in (None, '') else ''}</td>"
        parts.append(cell + "</tr>")
    parts.append("</table>")
    next_offset = result["offset"] + result["limit"]
    if next_offset < result["total"]:
        q_next = {k: v[0] for k, v in params.items() if v}
        q_next["offset"] = str(next_offset)
        parts.append(f"<p><a href='/inquiries?{urlencode(q_next)}'>Next page &rarr;</a></p>")
    return _page("InquiryOS inquiries", "".join(parts))


def render_detail(
    conn,
    inquiry_id: int,
    *,
    saved: bool = False,
    error_message: Optional[str] = None,
    taxonomy_saved: bool = False,
    taxonomy_error: Optional[str] = None,
) -> Optional[bytes]:
    item = store.get_inquiry(conn, inquiry_id)
    if item is None:
        return None
    demo = ""
    if item["is_demo"]:
        demo = f"<div class='banner'><span class='demo'>DEMO</span> {_e(item['demo_label'] or 'Labeled demo data.')}</div>"
    notice = ""
    if saved:
        notice = "<div class='banner banner-ok'>Review saved. Original Jev prediction was preserved unchanged.</div>"
    elif error_message:
        notice = f"<div class='banner banner-err'>Review could not be saved: {_e(error_message)}</div>"

    latest = [c for c in item["classifications"] if c["is_latest"]]
    latest_cls = next((c for c in latest if c["scenario"] == "inquiry_classification"), None)
    eff_wrapper = item.get("effective_classification") or {}
    eff = eff_wrapper.get("decision") or {}
    orig_dec = (latest_cls["original_output"]["decision"]) if latest_cls else {}
    orig_conf = (latest_cls["original_output"].get("confidence")) if latest_cls else None
    prob_avail = orig_dec.get("probabilities_available", False)

    parts = [
        "<p><a href='/inquiries'>&larr; back to list</a></p>",
        f"<h1>Inquiry #{item['id']}: {_e(item['subject'] or '(no subject)')} {_review_badge(item['review_status'])}</h1>",
        demo,
        notice,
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
    parts.extend(_attachments_section(item.get("attachment_extractions") or []))

    # Effective classification summary
    parts.append("<h2>Effective classification</h2>")
    parts.append(
        f"<p class='muted'>Source: <strong>{_e(eff_wrapper.get('source', 'ai_original'))}</strong> | "
        f"Confidence: <strong>{_e(_format_confidence(orig_conf, prob_avail))}</strong> "
        f"(probabilities_available={_e(prob_avail)})</p>"
    )
    parts.append("<table><tr><th>Dimension</th><th>Original Jev prediction</th><th>Current effective value</th></tr>")
    for field in store.CORRECTABLE_FIELDS:
        ov = orig_dec.get(field)
        ev = eff.get(field)
        diff_mark = " <strong>(corrected)</strong>" if ov != ev else ""
        parts.append(
            f"<tr><td>{_e(field)}</td><td>{_e(ov)}</td><td>{_e(ev)}{diff_mark}</td></tr>"
        )
    parts.append("</table>")

    parts.extend(_taxonomy_detail_section(conn, item, taxonomy_saved=taxonomy_saved, taxonomy_error=taxonomy_error))

    # Human review & correction form
    parts.append("<h2>Human review &amp; correction</h2>")
    parts.append(
        "<div class='card'>"
        "<p class='muted'>Submitting a review appends a new entry to the correction history. "
        "The original Jev prediction is never overwritten.</p>"
        f"<form method='post' action='/inquiries/{item['id']}/review'>"
        "<div class='grid'>"
        f"{_select('status', store.REVIEW_STATUSES, 'approved' if item['review_status'] == 'unreviewed' else item['review_status'], any_label=None)}"
        "<label>reviewer<br><input type='text' name='reviewer' placeholder='name or initials'></label>"
    )
    for field, options in OPTIONS.items():
        parts.append(_select(field, options, eff.get(field), any_label=None))
    parts.append(
        _select(
            "purchase_intent_score",
            ("1", "2", "3", "4", "5"),
            str(eff.get("purchase_intent_score", 1)),
            any_label=None,
        )
    )
    parts.append(
        _select(
            "urgency_score",
            ("1", "2", "3", "4", "5"),
            str(eff.get("urgency_score", 1)),
            any_label=None,
        )
    )
    parts.append(
        _select(
            "is_spam",
            ("no", "yes"),
            "yes" if eff.get("is_spam") else "no",
            any_label=None,
        )
    )
    parts.append(
        "</div>"
        "<label style='margin-top:10px'>review note<br>"
        "<textarea name='note' placeholder='Optional reason for approval, correction, or rejection'></textarea></label>"
        "<p style='margin-top:10px'><button type='submit'>Save review</button></p>"
        "</form></div>"
    )

    # Review history table
    parts.append("<h2>Review &amp; correction history</h2>")
    if not item["reviews"]:
        parts.append("<p class='muted'>No human reviews recorded yet.</p>")
    else:
        parts.append(
            "<table><tr><th>#</th><th>Timestamp (UTC)</th><th>Reviewer</th>"
            "<th>Status</th><th>Corrected fields</th><th>Note</th></tr>"
        )
        for rv in item["reviews"]:
            changes = rv["corrected_fields"]
            if changes:
                change_html = "<br>".join(
                    f"{_e(k)}: {_e(v['from'])} &rarr; <strong>{_e(v['to'])}</strong>"
                    for k, v in changes.items()
                )
            else:
                change_html = "<span class='muted'>none</span>"
            parts.append(
                f"<tr><td>{rv['id']}</td><td>{_e(rv['created_at'])}</td>"
                f"<td>{_e(rv['reviewer'] or '(anonymous)')}</td>"
                f"<td>{_review_badge(rv['status'])}</td>"
                f"<td>{change_html}</td>"
                f"<td>{_e(rv['note'] or '')}</td></tr>"
            )
        parts.append("</table>")

    # Original immutable Jev outputs
    for c in latest:
        env = c["original_output"]
        parts.append(f"<h2>Original {html.escape(c['scenario'])} (version {c['version']}, append-only; direct UPDATE/DELETE blocked by database triggers)</h2>")
        parts.append(f"<pre>{_e(json.dumps(env, ensure_ascii=False, indent=2))}</pre>")
    parts.append("<h2>Original input payload</h2>")
    parts.append(f"<pre>{_e(json.dumps(item['payload'], ensure_ascii=False, indent=2))}</pre>")
    older = [c for c in item["classifications"] if not c["is_latest"]]
    if older:
        parts.append(f"<p class='muted'>{len(older)} earlier classification version(s) kept.</p>")
    return _page(f"Inquiry {item['id']}", "".join(parts))


def _attachments_section(extractions: List[Dict[str, Any]]) -> List[str]:
    if not extractions:
        return []
    parts = [
        "<h2>Attachments</h2>",
        "<p class='muted'>Content found by local rules in the files the sender attached. Not evaluated; "
        "check it against the original file before quoting.</p>",
        "<table><tr><th>File</th><th>Type</th><th>Status</th><th>Found</th></tr>",
    ]
    for r in extractions:
        found = [
            f"<div><strong>{_e(name)}</strong>: {_e('; '.join(v['value'] for v in values))}</div>"
            for name, values in r["fields"].items() if values
        ]
        found.extend(
            f"<div class='muted'>{_e(name)}: {_e(value)}</div>"
            for name, value in r["metadata"].items() if value not in (None, False, {}, [])
        )
        status = _e(r["status"])
        if r["error"]:
            status += f"<div class='muted'>{_e(r['error']['message'])}</div>"
        if r["warnings"]:
            status += f"<div class='muted'>{_e(', '.join(r['warnings']))}</div>"
        parts.append(
            f"<tr><td>{_e(r['filename'])}</td><td>{_e(r['kind'])}</td><td>{status}</td>"
            f"<td>{''.join(found) or '<span class=muted>nothing</span>'}</td></tr>"
        )
    parts.append("</table>")
    return parts


def render_import(
    *,
    result: Optional[Dict[str, Any]] = None,
    error_message: Optional[str] = None,
) -> bytes:
    parts = [
        "<h1>Import inquiries</h1>",
        "<div class='muted'>Import real or clearly labeled demo inquiries via paste, EML, or CSV. "
        "Duplicates are skipped automatically; every imported inquiry is classified by Jev and stored locally.</div>",
    ]
    if error_message:
        parts.append(f"<div class='banner banner-err'>Import error: {_e(error_message)}</div>")
    if result is not None:
        links = ", ".join(f"<a href='/inquiries/{i}'>#{i}</a>" for i in result.get("ids", [])[:20])
        more = f" (+{len(result.get('ids', [])) - 20} more)" if len(result.get("ids", [])) > 20 else ""
        parts.append(
            "<div class='banner banner-ok'>"
            f"Imported: <strong>{result.get('imported', 0)}</strong> | "
            f"Duplicates skipped: <strong>{result.get('duplicates_skipped', 0)}</strong> | "
            f"Invalid: <strong>{len(result.get('invalid', []))}</strong>"
            + (f"<br>Created records: {links}{more}" if links else "")
            + "</div>"
        )
        if result.get("invalid"):
            parts.append("<table><tr><th>Location</th><th>Error</th></tr>")
            for inv in result["invalid"][:20]:
                parts.append(f"<tr><td>{_e(inv['location'])}</td><td>{_e(inv['message'])}</td></tr>")
            parts.append("</table>")

    demo_controls = (
        "<div style='margin-top:8px'>"
        "<label style='display:inline'><input type='checkbox' name='is_demo' value='1'> Mark as DEMO data</label> "
        "<input type='text' name='demo_label' placeholder='Optional demo label (e.g. DEMO: sample)' style='width:260px;display:inline'>"
        "</div>"
    )

    # 1. Paste inquiry
    parts.append(
        "<div class='card'>"
        "<h2>1. Paste inquiry</h2>"
        "<form method='post' action='/inquiries/import'>"
        "<input type='hidden' name='mode' value='paste'>"
        "<div class='grid'>"
        "<label>Sender email<br><input type='text' name='sender' placeholder='buyer@factory.example'></label>"
        "<label>Subject<br><input type='text' name='subject' placeholder='RFQ for 200 pcs CNC housings'></label>"
        "<label>Company<br><input type='text' name='company' placeholder='Acme Precision Ltd'></label>"
        "<label>Received at<br><input type='text' name='received_at' placeholder='2026-12-24T09:00:00Z'></label>"
        "</div>"
        "<label style='margin-top:8px'>Email / inquiry body<br>"
        "<textarea name='body' placeholder='Paste the customer inquiry message here...'></textarea></label>"
        + demo_controls
        + "<p style='margin-top:10px'><button type='submit'>Import pasted inquiry</button></p>"
        "</form></div>"
    )

    # 2. EML import
    parts.append(
        "<div class='card'>"
        "<h2>2. Import EML (.eml file or raw EML source)</h2>"
        "<form method='post' action='/inquiries/import' enctype='multipart/form-data'>"
        "<input type='hidden' name='mode' value='eml'>"
        "<label>Upload .eml file<br><input type='file' name='eml_file' accept='.eml,message/rfc822'></label>"
        "<label style='margin-top:8px'>Or paste raw RFC 5322 EML source<br>"
        "<textarea name='eml_text' placeholder='From: buyer@example.com&#10;Subject: RFQ&#10;&#10;Please quote...'></textarea></label>"
        + demo_controls
        + "<p style='margin-top:10px'><button type='submit'>Import EML</button></p>"
        "</form></div>"
    )

    # 3. CSV import
    parts.append(
        "<div class='card'>"
        "<h2>3. Import CSV (.csv file or CSV text)</h2>"
        "<form method='post' action='/inquiries/import' enctype='multipart/form-data'>"
        "<input type='hidden' name='mode' value='csv'>"
        "<label>Upload .csv file (UTF-8)<br><input type='file' name='csv_file' accept='.csv,text/csv'></label>"
        "<label style='margin-top:8px'>Or paste CSV text (with header row: subject,body,sender,company,...)<br>"
        "<textarea name='csv_text' placeholder='subject,body,sender,company&#10;RFQ,Please quote 100 pcs CNC shafts,buyer@example.com,Acme'></textarea></label>"
        + demo_controls
        + "<p style='margin-top:10px'><button type='submit'>Import CSV</button></p>"
        "</form></div>"
    )

    return _page("Import inquiries", "".join(parts))


def configured_taxonomy_fields(config: Optional[Dict[str, Any]]) -> List[Tuple[str, str, Optional[Tuple[str, ...]]]]:
    """Return [(field, kind, allowed_values_or_None_for_text)] for a stored taxonomy config."""
    from .taxonomy import CATEGORY_DIMENSIONS, allowed_values, custom_field_map

    if not config:
        return []
    out: List[Tuple[str, str, Optional[Tuple[str, ...]]]] = []
    for dim in CATEGORY_DIMENSIONS:
        if config.get("extra_categories", {}).get(dim):
            out.append((dim, "category", tuple(allowed_values(config, dim))))
    for name, spec in custom_field_map(config).items():
        if spec["type"] == "enum":
            out.append((name, "custom enum", tuple(spec["values"])))
        else:
            out.append((name, "custom text", None))
    return out


def _taxonomy_detail_section(
    conn,
    item: Dict[str, Any],
    *,
    taxonomy_saved: bool = False,
    taxonomy_error: Optional[str] = None,
) -> List[str]:
    config = store.get_taxonomy_config(conn)
    fields = configured_taxonomy_fields(config)
    parts = ["<h2>Configurable categories &amp; custom fields</h2>"]
    if taxonomy_saved:
        parts.append(
            "<div class='banner banner-ok'>Configured values saved. "
            "Original Jev prediction was preserved unchanged.</div>"
        )
    elif taxonomy_error:
        parts.append(f"<div class='banner banner-err'>Configured values could not be saved: {_e(taxonomy_error)}</div>")
    if not fields:
        parts.append(
            "<p class='muted'>No taxonomy config is stored. Load one on the "
            "<a href='/inquiries/taxonomy'>Categories &amp; custom fields</a> page.</p>"
        )
        return parts
    assignments = item.get("taxonomy") or store.get_taxonomy_assignments(conn, item["id"])
    parts.append(
        "<p class='muted'>These values are stored separately from the original Jev prediction. "
        "Saving them never changes the original prediction or the review history.</p>"
    )
    parts.append("<table><tr><th>Field</th><th>Kind</th><th>Value</th><th>Source</th><th>Updated (UTC)</th></tr>")
    for name, kind, _allowed in fields:
        info = assignments.get(name) or {}
        value = info.get("value")
        parts.append(
            f"<tr><td>{_e(name)}</td><td>{_e(kind)}</td>"
            f"<td>{_e(value) if value not in (None, '') else '<span class=muted>(unset)</span>'}</td>"
            f"<td>{_e(info.get('source') or 'unset')}</td><td class='muted'>{_e(info.get('updated_at') or '')}</td></tr>"
        )
    parts.append("</table>")
    parts.append(
        f"<div class='card'><form method='post' action='/inquiries/{item['id']}/taxonomy'><div class='grid'>"
    )
    for name, kind, allowed in fields:
        current = (assignments.get(name) or {}).get("value")
        if allowed is None:
            parts.append(
                f"<label>{_e(name)} ({_e(kind)})<br>"
                f"<input type='text' name='{_e(name)}' value='{_e(current or '')}' maxlength='2000'></label>"
            )
        else:
            opts = ["<option value=''>(unset)</option>"]
            for o in allowed:
                sel = " selected" if o == current else ""
                opts.append(f"<option value='{_e(o)}'{sel}>{_e(o)}</option>")
            parts.append(
                f"<label>{_e(name)} ({_e(kind)})<br><select name='{_e(name)}'>{''.join(opts)}</select></label>"
            )
    parts.append("</div><p style='margin-top:10px'><button type='submit'>Save configured values</button></p></form></div>")
    return parts


def render_taxonomy(
    conn,
    *,
    saved: bool = False,
    error_message: Optional[str] = None,
    submitted: Optional[str] = None,
) -> bytes:
    config = store.get_taxonomy_config(conn)
    parts = [
        "<h1>Categories &amp; custom fields</h1>",
        "<div class='muted'>Optional configuration that adds category values and custom fields. "
        "Configured values are stored separately from the original Jev prediction, whose fixed output "
        "schema is unchanged. Keyword assignments are not evaluated predictions.</div>",
    ]
    if saved:
        parts.append(
            "<div class='banner banner-ok'>Configuration saved and applied to stored inquiries. "
            "Human-set values were kept. Original Jev predictions were not changed.</div>"
        )
    elif error_message:
        parts.append(f"<div class='banner banner-err'>Configuration was not saved: {_e(error_message)}</div>")
    fields = configured_taxonomy_fields(config)
    if config is None:
        parts.append("<p class='muted'>No taxonomy config is stored.</p>")
    else:
        parts.append("<h2>Stored configuration</h2>")
        if fields:
            parts.append("<table><tr><th>Field</th><th>Kind</th><th>Allowed values</th></tr>")
            for name, kind, allowed in fields:
                parts.append(
                    f"<tr><td>{_e(name)}</td><td>{_e(kind)}</td>"
                    f"<td>{_e(', '.join(allowed)) if allowed is not None else '<span class=muted>free text</span>'}</td></tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p class='muted'>The stored configuration adds no fields.</p>")
        parts.append(f"<pre>{_e(json.dumps(config, ensure_ascii=False, indent=2))}</pre>")
    shown = submitted if submitted is not None else (
        json.dumps(config, ensure_ascii=False, indent=2) if config is not None
        else json.dumps({"extra_categories": {}, "custom_fields": []}, indent=2)
    )
    parts.append(
        "<div class='card'><h2>Edit configuration (JSON)</h2>"
        "<p class='muted'>Saving replaces the stored configuration and re-assigns configured values "
        "for all inquiries. Values set by a person are kept. Fields removed from the configuration "
        "are no longer shown. Original Jev predictions are never changed.</p>"
        "<form method='post' action='/inquiries/taxonomy'>"
        f"<label>taxonomy config JSON<br><textarea name='config_json' style='min-height:220px'>{_e(shown)}</textarea></label>"
        "<p style='margin-top:10px'><button type='submit'>Save configuration</button></p>"
        "</form></div>"
    )
    return _page("Categories & custom fields", "".join(parts))


def parse_query(query: str) -> Dict[str, List[str]]:
    return parse_qs(query, keep_blank_values=True)
