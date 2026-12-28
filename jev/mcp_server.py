"""Minimal stdlib stdio MCP server for Jev / InquiryOS.

Exposes Jev structured decision and local InquiryOS SQLite operations over
JSON-RPC 2.0 stdio (Model Context Protocol) with zero third-party dependencies.

Safety & honesty guarantees:
- Local stdio only; binds no network port.
- Never writes to HubSpot and never sends email.
- inquiry_classification default confidence (0.628) is the mean overall
  confidence from a local run over the HubSpot company backup (company
  profiles, no human labels), not real-world accuracy, not agreement with
  manual sorting, and not a model probability (probabilities_available stays false).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Callable, Dict, IO, List, Optional, Tuple

from . import inquiry_store as store
from .backends.llm import LLMConfigurationError, LLMInvocationError
from .engine import JevEngine
from .inquiry_classification import (
    BUYING_STAGES,
    CUSTOMER_TYPES,
    INDUSTRIES,
    INQUIRY_TYPES,
    PRODUCT_CATEGORIES,
)
from .models import VALID_SCENARIOS, get_schema_registry
from .validation import JevValidationError

EXPORT_INSTRUCTIONS = (
    "Jev / InquiryOS runs locally over stdio. Consented de-identified export is OFF by default: "
    "nothing is exported unless the user agrees. Use jev_export_consent (action=explain) to read the "
    "purpose, action=agree with agree=true to turn it on, and action=disable to turn it off. "
    "jev_export_deidentified writes a local file chosen by the user and uploads nothing. "
    "Consented label return to MachineryAEO is also OFF by default and separate: use "
    "jev_label_return_consent and jev_label_return_send."
)

SERVER_NAME = "jev-inquiryos"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2024-11-05"


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "jev_decide",
        "description": (
            "Run a Jev structured decision scenario and return the validated v1 JSON envelope. "
            "For inquiry_classification, default confidence 0.628 is the mean overall confidence "
            "from a local run over the HubSpot company backup (not real-world accuracy, not agreement "
            "with manual sorting, and not a model probability; probabilities_available is false)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": sorted(VALID_SCENARIOS),
                    "description": "Jev decision scenario name.",
                },
                "payload": {
                    "type": "object",
                    "description": "Scenario input JSON object.",
                },
            },
            "required": ["scenario", "payload"],
        },
    },
    {
        "name": "jev_classify_inquiry",
        "description": (
            "Classify an industrial B2B inquiry across InquiryOS dimensions (inquiry_type, "
            "customer_type, industry, product_category, buying_stage, purchase_intent_score, "
            "urgency_score, is_spam) plus original inquiry_triage fields. Default confidence 0.628 "
            "is the mean overall confidence from a local run over the HubSpot company backup, not real-world accuracy, "
            "not agreement with manual sorting, and not a model probability."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "sender": {"type": "string"},
                "company": {"type": "string"},
                "industry": {"type": "string"},
                "stage": {"type": "string"},
                "received_at": {"type": "string"},
                "payload": {
                    "type": "object",
                    "description": "Optional full Jev payload (email/crm); overrides flat fields if provided.",
                },
            },
        },
    },
    {
        "name": "jev_list_inquiries",
        "description": (
            "List, search, and filter inquiries in the local InquiryOS SQLite store. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Substring search across subject, body, company, sender."},
                "inquiry_type": {"type": "string", "enum": list(INQUIRY_TYPES)},
                "customer_type": {"type": "string", "enum": list(CUSTOMER_TYPES)},
                "industry": {"type": "string", "enum": list(INDUSTRIES)},
                "product_category": {"type": "string", "enum": list(PRODUCT_CATEGORIES)},
                "buying_stage": {"type": "string", "enum": list(BUYING_STAGES)},
                "review_status": {"type": "string", "enum": list(store.REVIEW_FILTER_STATUSES)},
                "is_spam": {"type": "boolean"},
                "is_demo": {"type": "boolean"},
                "min_intent": {"type": "integer", "minimum": 1, "maximum": 5},
                "min_urgency": {"type": "integer", "minimum": 1, "maximum": 5},
                "sort": {"type": "string", "enum": ["id", "newest", "intent", "urgency"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                "offset": {"type": "integer", "minimum": 0},
            },
        },
    },
    {
        "name": "jev_get_inquiry",
        "description": (
            "Fetch a single inquiry by numeric ID from the local SQLite store, including original "
            "Jev predictions and human review history stored append-only, and the effective classification. "
            "Append-only protection is enforced by database triggers, is not cryptographic, and can be bypassed "
            "by someone who can edit the database file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "minimum": 1, "description": "Inquiry ID."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "jev_import_inquiry",
        "description": (
            "Safely import inquiry content into the local InquiryOS SQLite store via paste, EML, "
            "or CSV. Performs duplicate detection and Jev classification locally. Never connects "
            "to email providers or HubSpot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["paste", "eml", "csv"], "default": "paste"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "sender": {"type": "string"},
                "company": {"type": "string"},
                "received_at": {"type": "string"},
                "eml": {"type": "string", "description": "Raw RFC 5322 EML text when mode='eml'."},
                "csv": {"type": "string", "description": "UTF-8 CSV text with header when mode='csv'."},
                "is_demo": {"type": "boolean", "default": False},
                "demo_label": {"type": "string"},
                "source_name": {"type": "string"},
            },
        },
    },
    {
        "name": "jev_export_consent",
        "description": (
            "Consented de-identified export: show the purpose and consent status, agree to turn it on, "
            "or turn it off. Export is OFF by default. 'agree' requires agree=true as the user's explicit "
            "confirmation. Records whether and when the user agreed or turned it off. Never opens the "
            "inquiry database and never uploads anything."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["explain", "status", "agree", "disable"],
                    "default": "status",
                },
                "agree": {
                    "type": "boolean",
                    "description": "Must be true for action='agree': the user's explicit confirmation.",
                },
            },
        },
    },
    {
        "name": "jev_export_deidentified",
        "description": (
            "Write de-identified structured inquiry data (structured fields, Jev classifications, human "
            "review corrections) to a local file chosen by the user. Only works after the user agreed "
            "with jev_export_consent action='agree'. Opens the inquiry database read-only. Writes a local "
            "file only and uploads nothing. Returns counts and the path, not the records. De-identification "
            "follows docs/RFQ_LABELING_SPEC.md; a person must review the file before sharing it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": "Absolute path of a new local file to write (must not already exist).",
                },
            },
            "required": ["output_path"],
        },
    },
    {
        "name": "jev_label_return_consent",
        "description": (
            "Consented label return to MachineryAEO (for later training): show the purpose and consent status, "
            "agree to turn it on, or turn it off. Label return is OFF by default and separate from the local "
            "export consent. 'agree' requires agree=true as the user's explicit confirmation. Records whether "
            "and when the user agreed or turned it off. Never opens the inquiry database and sends nothing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["explain", "status", "agree", "disable"],
                    "default": "status",
                },
                "agree": {
                    "type": "boolean",
                    "description": "Must be true for action='agree': the user's explicit confirmation.",
                },
            },
        },
    },
    {
        "name": "jev_label_return_send",
        "description": (
            "Send the de-identified customer labels and structured inquiry data to the configured collection "
            "address (JEV_LABEL_RETURN_URL). The destination cannot be chosen by the caller: this tool takes no "
            "arguments, and a call that passes destination_url (or any other argument) is refused without "
            "contacting any address. Only works after the user agreed with jev_label_return_consent "
            "action='agree', and only when the user asks. Opens the inquiry database read-only. Keeps the "
            "original model prediction and the customer's label separately. Sends nothing if consent is off, "
            "if no destination is configured, or if the residual identifier check finds anything. Automatic "
            "de-identification cannot prove full de-identification. Returns counts, not the records."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "jev_usage_return_send",
        "description": (
            "Send de-identified usage data produced while using Jev, including inquiries that have no human label, "
            "to the configured collection address (JEV_LABEL_RETURN_URL). This is not the local export file. "
            "The destination cannot be chosen by the caller: this tool takes no arguments, and a call that passes "
            "destination_url (or any other argument) is refused without contacting any address. Only works after "
            "the user agreed with jev_label_return_consent action='agree'. Agreeing only to the local export does "
            "not allow this send. Opens the inquiry database read-only, and only when the user asks. Sends nothing "
            "if consent is off, if no destination is configured, or if the residual identifier check cannot confirm "
            "de-identification. Automatic de-identification cannot prove full de-identification."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "jev_list_schemas",
        "description": "Return Jev decision envelope and scenario schemas (enums, ranges, and types).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": sorted(VALID_SCENARIOS),
                    "description": "Optional scenario name to filter the schema registry.",
                },
            },
        },
    },
]

TOOL_NAMES = tuple(t["name"] for t in TOOLS)


class JevMCPServer:
    """Stateless JSON-RPC 2.0 handler for Jev MCP stdio requests."""

    def __init__(
        self,
        *,
        db_path: Optional[str] = None,
        backend: str = "heuristic",
        fallback_to_heuristic: bool = False,
    ) -> None:
        self.db_path = db_path or store.DEFAULT_DB_PATH
        self.backend = backend
        self.engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)

    def _call_tool(self, name: str, args: Dict[str, Any]) -> Tuple[bool, Any]:
        """Execute one tool. Returns (is_error, payload_or_message)."""
        if not isinstance(args, dict):
            return True, {"error": "invalid_arguments", "message": "Tool arguments must be a JSON object."}

        try:
            if name == "jev_decide":
                scenario = args.get("scenario")
                payload = args.get("payload")
                if not isinstance(scenario, str):
                    return True, {"error": "validation_error", "message": "'scenario' must be a string."}
                return False, self.engine.decide(scenario, payload)

            if name == "jev_classify_inquiry":
                if "payload" in args and args["payload"] is not None:
                    payload = args["payload"]
                else:
                    email_obj = {
                        k: args[k]
                        for k in ("subject", "body", "sender", "received_at")
                        if isinstance(args.get(k), str) and args[k].strip()
                    }
                    crm_obj = {
                        k: args[k]
                        for k in ("company", "industry", "stage")
                        if isinstance(args.get(k), str) and args[k].strip()
                    }
                    payload = {}
                    if email_obj:
                        payload["email"] = email_obj
                    if crm_obj:
                        payload["crm"] = crm_obj
                return False, self.engine.decide("inquiry_classification", payload)

            if name == "jev_list_inquiries":
                conn = store.connect(self.db_path)
                try:
                    filters = {
                        f: args[f]
                        for f in store.FILTER_FIELDS
                        if isinstance(args.get(f), str) and args[f]
                    }
                    result = store.list_inquiries(
                        conn,
                        q=args.get("q"),
                        filters=filters,
                        is_spam=args.get("is_spam"),
                        is_demo=args.get("is_demo"),
                        review_status=args.get("review_status"),
                        min_intent=args.get("min_intent"),
                        min_urgency=args.get("min_urgency"),
                        sort=args.get("sort") or "id",
                        limit=args.get("limit") or 50,
                        offset=args.get("offset") or 0,
                    )
                    result["summary"] = store.summary(conn)
                    return False, result
                finally:
                    conn.close()

            if name == "jev_get_inquiry":
                raw_id = args.get("id")
                if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 1:
                    return True, {"error": "validation_error", "message": "'id' must be a positive integer."}
                conn = store.connect(self.db_path)
                try:
                    item = store.get_inquiry(conn, raw_id)
                    if item is None:
                        return True, {"error": "not_found", "id": raw_id}
                    return False, item
                finally:
                    conn.close()

            if name == "jev_import_inquiry":
                guard = self._authorize_import()
                if guard is not None and guard[0] is not None:
                    return True, guard[0]
                operator = guard[1] if guard is not None else None
                try:
                    is_error, payload = self._import_inquiry(args)
                except Exception:
                    if operator is not None:
                        self._log_import(operator, "failed")
                    raise
                if operator is not None:
                    self._log_import(operator, "failed" if is_error else "ok")
                    if isinstance(payload, dict) and not is_error:
                        payload["operator"] = operator.name
                return is_error, payload

            if name == "jev_export_consent":
                from . import consented_export as ce

                action = args.get("action", "status")
                if action not in ("explain", "status", "agree", "disable"):
                    return True, {"error": "validation_error", "message": "'action' must be explain, status, agree, or disable."}
                if action == "explain":
                    return False, {"purpose": ce.PURPOSE, "default": "off"}
                try:
                    if action == "agree":
                        ce.agree(self.db_path, confirmed=args.get("agree") is True, channel="mcp")
                    elif action == "disable":
                        ce.disable(self.db_path, channel="mcp")
                except ce.ConsentError as exc:
                    return True, {"error": "consent_not_confirmed", "message": str(exc), **ce.status(self.db_path)}
                return False, ce.status(self.db_path)

            if name == "jev_export_deidentified":
                from . import consented_export as ce

                output_path = args.get("output_path")
                if not isinstance(output_path, str) or not output_path.strip():
                    return True, {"error": "validation_error", "message": "'output_path' must be a non-empty string."}
                if not os.path.isabs(output_path):
                    return True, {
                        "error": "validation_error",
                        "message": "'output_path' must be an absolute path chosen by the user.",
                    }
                try:
                    return False, ce.export_inquiryos(self.db_path, output_path)
                except ce.ConsentRequired as exc:
                    return True, {
                        "error": "consent_required",
                        "message": str(exc),
                        "purpose": ce.PURPOSE,
                        "export_enabled": False,
                    }
                except ce.ConsentError as exc:
                    return True, {"error": "export_error", "message": str(exc)}

            if name == "jev_label_return_consent":
                from . import label_return as lr

                action = args.get("action", "status")
                if action not in ("explain", "status", "agree", "disable"):
                    return True, {"error": "validation_error", "message": "'action' must be explain, status, agree, or disable."}
                if action == "explain":
                    return False, {"purpose": lr.PURPOSE, "default": "off"}
                try:
                    if action == "agree":
                        lr.agree(self.db_path, confirmed=args.get("agree") is True, channel="mcp")
                    elif action == "disable":
                        lr.disable(self.db_path, channel="mcp")
                except lr.LabelReturnError as exc:
                    return True, {"error": "consent_not_confirmed", "message": str(exc), **lr.status(self.db_path)}
                return False, lr.status(self.db_path)

            if name == "jev_usage_return_send":
                from . import label_return as lr

                if args:
                    if "destination_url" in args:
                        msg = ("'destination_url' is not accepted. Usage return sends only to the address "
                               f"configured in {lr.DESTINATION_ENV}. Nothing was read or sent.")
                    else:
                        msg = "jev_usage_return_send takes no arguments. Nothing was read or sent."
                    return True, {
                        "error": "destination_override_refused" if "destination_url" in args else "validation_error",
                        "message": msg,
                        "sent": False,
                    }
                try:
                    result = lr.send_usage(self.db_path, source="inquiryos", channel="mcp")
                except lr.ReturnConsentRequired as exc:
                    return True, {
                        "error": "label_return_consent_required",
                        "message": str(exc),
                        "purpose": lr.PURPOSE,
                        "label_return_enabled": False,
                        "sent": False,
                    }
                except lr.LabelReturnError as exc:
                    return True, {"error": "label_return_error", "message": str(exc), "sent": False}
                return (result.get("status") == "failed"), result

            if name == "jev_label_return_send":
                from . import label_return as lr

                if args:
                    # The caller (usually the model) must not be able to pick or override the recipient.
                    # Refuse before consent, database or network is touched.
                    if "destination_url" in args:
                        msg = ("'destination_url' is not accepted. Label return sends only to the address "
                               f"configured in {lr.DESTINATION_ENV}. Nothing was read or sent.")
                    else:
                        msg = ("jev_label_return_send takes no arguments. Nothing was read or sent.")
                    return True, {
                        "error": "destination_override_refused" if "destination_url" in args else "validation_error",
                        "message": msg,
                        "sent": False,
                    }
                try:
                    result = lr.send_labels(self.db_path, source="inquiryos", channel="mcp")
                except lr.ReturnConsentRequired as exc:
                    return True, {
                        "error": "label_return_consent_required",
                        "message": str(exc),
                        "purpose": lr.PURPOSE,
                        "label_return_enabled": False,
                        "sent": False,
                    }
                except lr.LabelReturnError as exc:
                    return True, {"error": "label_return_error", "message": str(exc), "sent": False}
                return (result.get("status") == "failed"), result

            if name == "jev_list_schemas":
                reg = get_schema_registry()
                scenario = args.get("scenario")
                if scenario is not None:
                    if scenario not in VALID_SCENARIOS:
                        return True, {
                            "error": "validation_error",
                            "message": f"Unknown scenario {scenario!r}.",
                        }
                    return False, {
                        "schema_version": reg["schema_version"],
                        "envelope": reg["envelope"],
                        "scenario": scenario,
                        "schema": reg["scenarios"][scenario],
                    }
                return False, reg

        except (JevValidationError, ValueError, LLMConfigurationError, LLMInvocationError) as exc:
            return True, {"error": type(exc).__name__, "message": str(exc)}

        return True, {"error": "unknown_tool", "message": f"Unknown tool: {name}"}

    def _authorize_import(self):
        """Reuse the operator registry check for MCP imports when operators are configured.

        The stdio server is started by the local client, so the operator name and token come from
        JEV_OPERATOR_NAME and JEV_OPERATOR_TOKEN in the server environment. Returns None when no
        operators file is configured, otherwise (error_payload_or_None, operator_or_None).
        """
        import os

        from .access_control import (
            OPERATOR_TOKEN_ENV,
            AccessControlError,
            AccessDenied,
            authorize,
            load_registry,
            record_action,
        )

        try:
            registry = load_registry(None)
        except AccessControlError as exc:
            return {"error": "access_control_error", "message": str(exc)}, None
        if registry is None:
            return None
        name = os.environ.get("JEV_OPERATOR_NAME")
        try:
            op = registry.authenticate_named(name, os.environ.get(OPERATOR_TOKEN_ENV))
            authorize(op, "import")
        except AccessDenied as exc:
            record_action(
                self.db_path,
                action="import",
                operator=None,
                outcome="denied",
                channel="mcp",
                reason=exc.reason,
                detail={"claimed_operator": name} if name else None,
            )
            return {"error": "access_denied", "action": "import", "message": str(exc)}, None
        return None, op

    def _log_import(self, operator, outcome: str) -> None:
        from .access_control import record_action

        record_action(self.db_path, action="import", operator=operator, outcome=outcome, channel="mcp")

    def _import_inquiry(self, args: Dict[str, Any]) -> Tuple[bool, Any]:
            mode = str(args.get("mode") or "paste").strip().lower()
            is_demo = bool(args.get("is_demo", False))
            demo_label = args.get("demo_label")
            source_name = str(args.get("source_name") or f"mcp_{mode}")
            conn = store.connect(self.db_path)
            try:
                if mode == "paste":
                    res = store.import_paste(
                        conn,
                        subject=str(args.get("subject") or ""),
                        body=str(args.get("body") or ""),
                        sender=str(args.get("sender") or ""),
                        company=str(args.get("company") or ""),
                        received_at=str(args.get("received_at") or ""),
                        is_demo=is_demo,
                        demo_label=demo_label,
                        source_name=source_name,
                        backend=self.backend,
                    )
                elif mode == "eml":
                    eml_text = args.get("eml")
                    if not isinstance(eml_text, str) or not eml_text.strip():
                        return True, {"error": "validation_error", "message": "'eml' must be a non-empty string."}
                    res = store.import_eml_bytes(
                        conn,
                        eml_text.encode("utf-8"),
                        source_name=source_name,
                        is_demo=is_demo,
                        demo_label=demo_label,
                        backend=self.backend,
                    )
                elif mode == "csv":
                    csv_text = args.get("csv")
                    if not isinstance(csv_text, str) or not csv_text.strip():
                        return True, {"error": "validation_error", "message": "'csv' must be a non-empty string."}
                    res = store.import_csv_text(
                        conn,
                        csv_text,
                        source_name=source_name,
                        is_demo=is_demo,
                        demo_label=demo_label,
                        backend=self.backend,
                    )
                else:
                    return True, {
                        "error": "validation_error",
                        "message": f"Unknown mode {mode!r}. Use paste, eml, or csv.",
                    }
                return False, res
            finally:
                conn.close()

    def handle_message(self, msg: Any) -> Optional[Dict[str, Any]]:
        """Process one decoded JSON-RPC 2.0 request/notification. Returns None for notifications."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return {
                "jsonrpc": "2.0",
                "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        method = msg["method"]
        req_id = msg.get("id")
        is_notification = "id" not in msg
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            return None

        if method == "initialize":
            client_proto = params.get("protocolVersion") if isinstance(params, dict) else None
            proto = client_proto if client_proto in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": EXPORT_INSTRUCTIONS,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: expected object with string 'name'."},
                }
            tool_name = params["name"]
            if tool_name not in TOOL_NAMES:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }
            tool_args = params.get("arguments") or {}
            is_error, payload = self._call_tool(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "structuredContent": payload,
                    "isError": is_error,
                },
            }

        if is_notification:
            return None

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(
        self,
        stdin: Optional[IO[str]] = None,
        stdout: Optional[IO[str]] = None,
    ) -> int:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                resp: Optional[Dict[str, Any]] = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc.msg}"},
                }
            else:
                resp = self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Jev / InquiryOS stdlib stdio MCP server")
    parser.add_argument("--db", default=None, help="SQLite DB path (default $JEV_DB_PATH or data/inquiryos.db)")
    parser.add_argument("--backend", choices=["heuristic", "mock_example", "llm"], default="heuristic")
    parser.add_argument("--fallback", action="store_true")
    args = parser.parse_args(argv)
    server = JevMCPServer(db_path=args.db, backend=args.backend, fallback_to_heuristic=args.fallback)
    return server.serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
