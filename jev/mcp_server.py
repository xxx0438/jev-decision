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
            "Run one Jev structured decision for a named scenario (inquiry_triage, inquiry_classification, lead_qualification, routing, agent_decision, content_moderation, search_rag, user_behavior, workflow_branch) and return the validated v1 decision envelope. Use it when the input is already a scenario payload, or for any scenario other than classifying one inquiry from flat fields. For one industrial inquiry given as subject/body/sender/company, jev_classify_inquiry is simpler; to classify and save an inquiry in the local store, use jev_import_inquiry; to see a scenario's payload fields, use jev_list_schemas. Stateless and read-only for local data: it does not save the result, write the inquiry database, send email, or write to HubSpot. The default heuristic backend runs locally; only when the server is started with the optional llm backend does it send the payload to the configured model API. Returns the envelope with schema_version, scenario, decision_id, decision, confidence, reason_codes, engine, and evaluated. An unknown scenario or a payload that fails scenario validation returns an error. For inquiry_classification, default confidence 0.628 is the mean overall confidence from a local run over the HubSpot company backup, not real-world accuracy, not agreement with manual sorting, and not a model probability (probabilities_available is false)."
        ),
        "title": 'Run Jev Decision',
        "annotations": {
            "title": 'Run Jev Decision',
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": sorted(VALID_SCENARIOS),
                    "description": "Decision scenario to run. Required. inquiry_triage sorts an inquiry email; inquiry_classification labels an industrial inquiry; lead_qualification, routing, agent_decision, content_moderation, search_rag, user_behavior, and workflow_branch are the other scenarios. Use jev_list_schemas to see each scenario's payload fields.",
                },
                "payload": {
                    "type": "object",
                    "description": "Scenario input as a JSON object, validated against the scenario schema. Required. Common shape for inquiry scenarios: {\"email\": {\"subject\": \"RFQ\", \"body\": \"Please quote 50 CNC lathes.\"}, \"crm\": {\"company\": \"Acme Works\"}}.",
                },
            },
            "required": ["scenario", "payload"],
        },
    },
    {
        "name": "jev_classify_inquiry",
        "description": (
            'Classify one industrial B2B inquiry with the inquiry_classification scenario and return the decision envelope: inquiry_type, customer_type, industry, product_category, buying_stage, purchase_intent_score, urgency_score, is_spam, plus the original inquiry_triage fields. Use it to triage or label a single inquiry supplied in the call. Do not use it to save the inquiry (use jev_import_inquiry), to search inquiries already stored (use jev_list_inquiries), or to run other scenarios such as lead_qualification (use jev_decide). Stateless and read-only for local data: the result is not stored, and no email is sent or HubSpot record changed. The default heuristic backend runs locally; only the optional llm backend sends the payload to the configured model API. All parameters are optional, but an empty inquiry gives an uninformative result. If payload is given, the flat fields are ignored. Invalid payload fields return an error. For inquiry_classification, default confidence 0.628 is the mean overall confidence from a local run over the HubSpot company backup, not real-world accuracy, not agreement with manual sorting, and not a model probability.'
        ),
        "title": 'Classify Industrial Inquiry',
        "annotations": {
            "title": 'Classify Industrial Inquiry',
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "Inquiry subject line. Example: \"RFQ: 200 pcs CNC housings\"."},
                "body": {"type": "string", "description": "Inquiry message text, the main classification input. Example: \"Please quote 200 pcs CNC aluminum housings.\""},
                "sender": {"type": "string", "description": "Sender name or email address, if known."},
                "company": {"type": "string", "description": "Sender's company name, if known. Example: \"Acme Works\"."},
                "industry": {"type": "string", "description": "Sender's industry as known from CRM, free text hint. Example: \"machinery\"."},
                "stage": {"type": "string", "description": "CRM deal or lifecycle stage, free text hint. Example: \"lead\"."},
                "received_at": {"type": "string", "description": "When the inquiry was received, as text (ISO 8601 recommended). Example: \"2026-12-30T09:00:00+08:00\"."},
                "payload": {
                    "type": "object",
                    "description": "Optional full inquiry_classification payload with email and crm objects, as for jev_decide. When provided, all flat fields above are ignored.",
                },
            },
        },
    },
    {
        "name": "jev_list_inquiries",
        "description": (
            "List, search, and filter inquiries stored in the local InquiryOS SQLite database, with sorting and paging, and return matching rows plus a summary of the whole store. Use it to find stored inquiries, review queues (review_status), spam, demo records, or high-intent inquiries, and to get IDs for jev_get_inquiry. Do not use it to classify new text (use jev_classify_inquiry) or to read one inquiry's full review history (use jev_get_inquiry). Does not modify inquiry records and makes no network calls. All filters are optional and combine with AND; with no arguments it returns the first 50 inquiries ordered by id. Returns total (matching count), limit, offset, items, and summary. A filter value outside its enum simply matches no rows; an unknown sort value returns an error."
        ),
        "title": 'List Stored Inquiries',
        "annotations": {
            "title": 'List Stored Inquiries',
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Case-insensitive substring search across subject, body, company, and sender. Example: \"CNC\"."},
                "inquiry_type": {"type": "string", "enum": list(INQUIRY_TYPES), "description": "Keep only inquiries with this effective inquiry type."},
                "customer_type": {"type": "string", "enum": list(CUSTOMER_TYPES), "description": "Keep only inquiries with this effective customer type."},
                "industry": {"type": "string", "enum": list(INDUSTRIES), "description": "Keep only inquiries with this effective industry."},
                "product_category": {"type": "string", "enum": list(PRODUCT_CATEGORIES), "description": "Keep only inquiries with this effective product category."},
                "buying_stage": {"type": "string", "enum": list(BUYING_STAGES), "description": "Keep only inquiries with this effective buying stage."},
                "review_status": {"type": "string", "enum": list(store.REVIEW_FILTER_STATUSES), "description": "Keep only inquiries with this human review status: unreviewed, approved, corrected, or rejected."},
                "is_spam": {"type": "boolean", "description": "true returns only spam inquiries, false only non-spam. Omit to include both."},
                "is_demo": {"type": "boolean", "description": "true returns only demo records, false only real imported records. Omit to include both."},
                "min_intent": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Keep only inquiries whose purchase intent score is at least this value, 1 (lowest) to 5 (highest)."},
                "min_urgency": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Keep only inquiries whose urgency score is at least this value, 1 (lowest) to 5 (highest)."},
                "sort": {"type": "string", "enum": ["id", "newest", "intent", "urgency"], "description": "Sort order: id (ascending ID), newest (most recently received first), intent (highest purchase intent first), or urgency (highest urgency first). Default id."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Maximum number of inquiries to return, 1 to 500. Default 50."},
                "offset": {"type": "integer", "minimum": 0, "description": "Number of matching inquiries to skip before returning results, for paging. Default 0."},
            },
        },
    },
    {
        "name": "jev_get_inquiry",
        "description": (
            'Fetch one stored inquiry by its numeric ID from the local InquiryOS SQLite database, including the original inquiry text, the original Jev predictions, the append-only human review history, and the effective classification after review. Use it after jev_list_inquiries to inspect one inquiry in detail or see how reviewers corrected it. Do not use it to search or filter many inquiries (use jev_list_inquiries). Does not modify the inquiry and makes no network calls. Requires id. Returns an error with not_found when no inquiry has that ID, and validation_error when id is not a positive integer. Append-only protection is enforced by database triggers, is not cryptographic, and can be bypassed by someone who can edit the database file.'
        ),
        "title": 'Get Stored Inquiry',
        "annotations": {
            "title": 'Get Stored Inquiry',
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "minimum": 1, "description": "Numeric inquiry ID, a positive integer as returned in the ids of jev_import_inquiry or the items of jev_list_inquiries. Required. Example: 12."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "jev_import_inquiry",
        "description": (
            'Import inquiries into the local InquiryOS SQLite database from pasted fields, raw EML text, or CSV text, classify each one locally with Jev, skip duplicates, and return the new IDs. Use it when inquiries should be saved for later listing, review, or consented export. Do not use it to classify without saving (use jev_classify_inquiry or jev_decide), and it cannot fetch mail: it never connects to email providers or HubSpot. Writes new inquiry rows to the local database; duplicates are detected and skipped, so re-importing the same content adds nothing. If an operators file is configured, the server environment must supply an operator allowed to import, otherwise the call is denied and logged. mode defaults to paste. Returns imported, duplicates_skipped, invalid, and ids. mode=eml without eml text, mode=csv without csv text, or an unknown mode returns a validation error.'
        ),
        "title": 'Import Inquiries Into Local Store',
        "annotations": {
            "title": 'Import Inquiries Into Local Store',
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["paste", "eml", "csv"], "default": "paste", "description": "Input format: paste uses subject/body/sender/company/received_at, eml uses the eml text, csv uses the csv text. Default paste."},
                "subject": {"type": "string", "description": "Inquiry subject line, for mode=paste."},
                "body": {"type": "string", "description": "Inquiry message text, for mode=paste."},
                "sender": {"type": "string", "description": "Sender name or email address, for mode=paste."},
                "company": {"type": "string", "description": "Sender's company name, for mode=paste."},
                "received_at": {"type": "string", "description": "When the inquiry was received, as text (ISO 8601 recommended), for mode=paste."},
                "eml": {"type": "string", "description": "Raw RFC 5322 email text, including headers, required when mode=eml."},
                "csv": {"type": "string", "description": "CSV text with a header row and at least one data row, required when mode=csv. Column names are mapped by the standard Jev CSV header mapping."},
                "is_demo": {"type": "boolean", "default": False, "description": "Mark imported records as demo data so they can be filtered with is_demo in jev_list_inquiries. Default false."},
                "demo_label": {"type": "string", "description": "Optional label stored on demo records when is_demo=true."},
                "source_name": {"type": "string", "description": "Optional name recorded as the import source. Default mcp_<mode>, for example mcp_paste."},
            },
        },
    },
    {
        "name": "jev_export_consent",
        "description": (
            "Read or change the user's consent for the local de-identified export: explain the purpose, show consent status, agree to turn it on, or turn it off. Consented export is OFF by default. Use it before jev_export_deidentified, which refuses to run until consent is on, or when the user wants to withdraw consent. It is separate from label-return consent; for sending labels to MachineryAEO use jev_label_return_consent. explain and status only read; agree and disable record the consent state and time locally. agree requires agree=true as the user's explicit confirmation and is refused otherwise. Never opens the inquiry database and never uploads anything. Returns the current consent status."
        ),
        "title": 'Manage De-identified Export Consent',
        "annotations": {
            "title": 'Manage De-identified Export Consent',
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["explain", "status", "agree", "disable"],
                    "default": "status",
                    "description": "explain returns the purpose text and default (off); status returns the current consent state; agree turns it on and requires agree=true; disable turns it off. Default status.",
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
            'Write de-identified structured inquiry data (structured fields, Jev classifications, human review corrections) from the local InquiryOS database to a new local file chosen by the user. Use it only after the user agreed with jev_export_consent action=agree; otherwise it fails with consent_required. To change consent use jev_export_consent; to send labels to the configured MachineryAEO collection address use jev_label_return_send. Opens the inquiry database read-only and creates one new local file; it uploads nothing and never overwrites an existing file. output_path must be an absolute path that does not already exist. Returns status, output path, record_count, and uploaded=false, not the records. De-identification follows docs/RFQ_LABELING_SPEC.md and cannot prove full de-identification; a person must review the file before sharing it.'
        ),
        "title": 'Write Local De-identified Export File',
        "annotations": {
            "title": 'Write Local De-identified Export File',
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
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
            "Read or change the user's consent for returning de-identified customer labels to MachineryAEO for later training: explain the purpose, show consent status, agree to turn it on, or turn it off. Label return is OFF by default. Use it before jev_label_return_send, which refuses to send until this consent is on, or when the user wants to withdraw it. It is separate from the local export consent; for writing a local export file use jev_export_consent. explain and status only read; agree and disable record the consent state and time locally. agree requires agree=true as the user's explicit confirmation and is refused otherwise. Never opens the inquiry database and sends nothing. Returns the current consent status."
        ),
        "title": 'Manage Label Return Consent',
        "annotations": {
            "title": 'Manage Label Return Consent',
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["explain", "status", "agree", "disable"],
                    "default": "status",
                    "description": "explain returns the purpose text and default (off); status returns the current consent state; agree turns it on and requires agree=true; disable turns it off. Default status.",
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
            "Send the de-identified customer labels and structured inquiry data to the collection address configured in JEV_LABEL_RETURN_URL, over the network. Use it only after the user agreed with jev_label_return_consent action=agree and only when the user asks to send. To write a local file instead, use jev_export_deidentified; to change consent, use jev_label_return_consent. Takes no arguments: the destination cannot be chosen by the caller, and a call that passes destination_url or any other argument is refused without reading or sending anything. Opens the inquiry database read-only and keeps the original model prediction and the customer's label separately. Sends nothing if consent is off, if no destination is configured, or if the residual identifier check finds anything. Returns status and counts, not the records. Automatic de-identification cannot prove full de-identification."
        ),
        "title": 'Send Consented Labels To Collection Address',
        "annotations": {
            "title": 'Send Consented Labels To Collection Address',
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "jev_submit_review",
        "description": (
            "Append one human review or correction to a stored inquiry in the local InquiryOS SQLite database and return the new review plus the inquiry's resulting review_status. Use it when a person has approved, corrected, or rejected the classification of an inquiry found with jev_list_inquiries or jev_get_inquiry, for example to record corrected labels before a consented export. Do not use it to edit the inquiry text or metadata (use jev_update_inquiry), to remove an inquiry (use jev_delete_inquiry), or to read earlier reviews (use jev_get_inquiry). Writes: it appends one row to the review history and never changes or deletes earlier reviews or the original Jev predictions; the inquiry's review_status becomes the status of the latest review. status is approved, corrected, or rejected. corrections may set inquiry_type, customer_type, industry, product_category, buying_stage, purchase_intent_score (1-5), urgency_score (1-5), and is_spam, and only take effect with status corrected; approved or rejected with a changed field is refused. corrected requires at least one changed field or a note. If an operators file is configured, the server environment must supply an admin or reviewer, and that operator's name is recorded as reviewer. Returns the appended review (id, status, corrected_fields with from/to, effective_decision, reviewer, note, created_at), review_status, and review_count. Unknown inquiry IDs, including inquiries removed with jev_delete_inquiry, return not_found; invalid status or correction values return validation_error. Append-only protection is enforced by database triggers, is not cryptographic, and can be bypassed by someone who can edit the database file."
        ),
        "title": "Submit Human Review For Stored Inquiry",
        "annotations": {
            "title": "Submit Human Review For Stored Inquiry",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "minimum": 1, "description": "Numeric ID of the stored inquiry to review, as returned by jev_list_inquiries or jev_import_inquiry. Required. Example: 12."},
                "status": {"type": "string", "enum": list(store.REVIEW_STATUSES), "description": "Review outcome. Required. approved: the current classification is right; corrected: a person changed one or more fields or left a correction note; rejected: the classification or inquiry is rejected."},
                "corrections": {
                    "type": "object",
                    "description": "Corrected classification values, only with status corrected. Allowed keys: inquiry_type, customer_type, industry, product_category, buying_stage (taxonomy enum values), purchase_intent_score and urgency_score (integers 1-5), is_spam (boolean). Example: {\"inquiry_type\": \"rfq\", \"is_spam\": false}.",
                    "properties": {
                        "inquiry_type": {"type": "string", "enum": list(INQUIRY_TYPES), "description": "Corrected inquiry type."},
                        "customer_type": {"type": "string", "enum": list(CUSTOMER_TYPES), "description": "Corrected customer type."},
                        "industry": {"type": "string", "enum": list(INDUSTRIES), "description": "Corrected industry."},
                        "product_category": {"type": "string", "enum": list(PRODUCT_CATEGORIES), "description": "Corrected product category."},
                        "buying_stage": {"type": "string", "enum": list(BUYING_STAGES), "description": "Corrected buying stage."},
                        "purchase_intent_score": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Corrected purchase intent score, 1 to 5."},
                        "urgency_score": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Corrected urgency score, 1 to 5."},
                        "is_spam": {"type": "boolean", "description": "Corrected spam flag."},
                    },
                    "additionalProperties": False,
                },
                "reviewer": {"type": "string", "description": "Name or initials of the person who reviewed. Ignored when an operators file is configured, because the authenticated operator name is recorded instead."},
                "note": {"type": "string", "description": "Optional review note explaining the decision or correction."},
            },
            "required": ["id", "status"],
        },
    },
    {
        "name": "jev_update_inquiry",
        "description": (
            "Edit stored text and metadata of one inquiry in the local InquiryOS SQLite database (subject, body, sender, received_at, company, crm_industry, crm_stage, and demo_label on demo records) and return what changed. Use it to fix imported inquiry details, for example a wrong company name or a truncated body. Do not use it to change classification labels or review_status (use jev_submit_review, which records a correction without rewriting the original prediction), to read an inquiry (use jev_get_inquiry), or to remove one (use jev_delete_inquiry). Writes: it updates the inquiry row and its stored payload, recomputes the duplicate-detection hash, and appends one row to the inquiry's edit history with the old and new value of each changed field; the edit history is returned by jev_get_inquiry as edit_history. It does not rerun Jev, so stored predictions and reviews stay as they were and may no longer match edited text. Fields that identify the record or are derived are not editable: id, content_hash, source_type, source_name, created_at, is_demo, payload, classifications, reviews, review_status, effective_classification, and taxonomy. Passing any of them returns validation_error. If an operators file is configured, the server environment must supply an admin or reviewer. Returns inquiry_id, changed, changes (from/to per field), and edit_id; changed is false and nothing is written when every value already equals the stored value. Unknown or removed inquiry IDs return not_found; an edit that would make the inquiry identical to another stored inquiry is refused."
        ),
        "title": "Update Stored Inquiry Fields",
        "annotations": {
            "title": "Update Stored Inquiry Fields",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "minimum": 1, "description": "Numeric ID of the stored inquiry to edit. Required. Example: 12."},
                "fields": {
                    "type": "object",
                    "description": "Fields to change, as field: new value. Required, at least one. A string replaces the value; null or an empty string clears it. Example: {\"company\": \"Fictional Works Ltd\", \"subject\": \"RFQ: 200 pcs\"}.",
                    "properties": {
                        "subject": {"type": ["string", "null"], "description": "Inquiry subject line."},
                        "body": {"type": ["string", "null"], "description": "Inquiry message text."},
                        "sender": {"type": ["string", "null"], "description": "Sender name or email address."},
                        "received_at": {"type": ["string", "null"], "description": "When the inquiry was received, as text (ISO 8601 recommended)."},
                        "company": {"type": ["string", "null"], "description": "Sender's company name."},
                        "crm_industry": {"type": ["string", "null"], "description": "Industry as recorded from CRM."},
                        "crm_stage": {"type": ["string", "null"], "description": "CRM deal or lifecycle stage."},
                        "demo_label": {"type": ["string", "null"], "description": "Demo label; only allowed on demo records."},
                    },
                    "additionalProperties": False,
                },
                "editor": {"type": "string", "description": "Name or initials of the person making the edit, stored in the edit history. Ignored when an operators file is configured, because the authenticated operator name is recorded instead."},
            },
            "required": ["id", "fields"],
        },
    },
    {
        "name": "jev_delete_inquiry",
        "description": (
            "Remove one stored inquiry from the local InquiryOS SQLite database after explicit confirmation, and report what was kept. Use it only when the user asks to delete a specific inquiry, for example a mistaken import or a record that must be removed. Do not use it to reject a classification (use jev_submit_review with status rejected) or to fix inquiry details (use jev_update_inquiry). Destructive write, requires confirm=true, otherwise it is refused and nothing changes. Because classifications and reviews are append-only and reference the inquiry, the inquiry row is kept as an empty tombstone: its subject, body, sender, company, CRM fields, received time, source location, demo label, and stored payload are erased, and its taxonomy values are deleted. The inquiry then disappears from jev_list_inquiries, jev_get_inquiry, summaries, evaluation, and future consented exports and label returns, and it can no longer be reviewed or edited. Its classification and review rows, and the tamper-evidence hash chain over them, are kept unchanged so the append-only history and database checks stay valid; review notes written earlier are not erased. Earlier edit-history values for the inquiry are redacted. Consent records are per database, not per inquiry, and are not changed. Deletion does not recall data already written to an export file or already sent with jev_label_return_send, and does not remove copies in existing database backups. The content hash of the inquiry as stored at deletion is kept, so re-importing that same content later is skipped as a duplicate; text that was edited before deletion can be imported again as a new inquiry. If an operators file is configured, only an admin may delete. Returns inquiry_id, deleted, deleted_at, reviews_retained, classifications_retained, and these notes. Unknown or already removed IDs return not_found. Erasing is done with SQL UPDATE; SQLite may keep old bytes in free pages or the WAL until they are overwritten."
        ),
        "title": "Delete Stored Inquiry",
        "annotations": {
            "title": "Delete Stored Inquiry",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "minimum": 1, "description": "Numeric ID of the stored inquiry to remove. Required. Example: 12."},
                "confirm": {"type": "boolean", "description": "Must be true: the user's explicit confirmation that this inquiry should be deleted. Required. Any other value refuses the deletion."},
                "deleted_by": {"type": "string", "description": "Name or initials of the person requesting the deletion, recorded in the deletion record. Replaced by the authenticated operator name when an operators file is configured."},
                "reason": {"type": "string", "description": "Optional short reason for the deletion, recorded in the deletion record."},
            },
            "required": ["id", "confirm"],
        },
    },
    {
        "name": "jev_list_schemas",
        "description": (
            "Return the Jev v1 decision envelope schema and the input schemas of Jev decision scenarios, including field names, enums, ranges, and types. Use it before jev_decide to learn which payload fields a scenario accepts. It does not run a decision (use jev_decide) and does not read inquiries (use jev_list_inquiries). Read-only and static: it reads no database and makes no network calls. Pass scenario to get one scenario's schema; omit it to get the full registry. An unknown scenario returns a validation error."
        ),
        "title": 'List Jev Decision Schemas',
        "annotations": {
            "title": 'List Jev Decision Schemas',
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": sorted(VALID_SCENARIOS),
                    "description": "Return only this scenario's input schema. Omit to return the envelope schema and all scenario schemas.",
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

            if name in ("jev_submit_review", "jev_update_inquiry", "jev_delete_inquiry"):
                return self._maintenance_tool(name, args)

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

    def _authorize_action(self, action: str):
        """Operator check for MCP review/update/delete when an operators file is configured.

        Same source of credentials as MCP import: JEV_OPERATOR_NAME and JEV_OPERATOR_TOKEN.
        Returns None when no operators file is configured, otherwise (error_or_None, operator_or_None).
        """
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
            authorize(op, action)
        except AccessDenied as exc:
            record_action(
                self.db_path,
                action=action,
                operator=None,
                outcome="denied",
                channel="mcp",
                reason=exc.reason,
                detail={"claimed_operator": name} if name else None,
            )
            return {"error": "access_denied", "action": action, "message": str(exc)}, None
        return None, op

    def _maintenance_tool(self, name: str, args: Dict[str, Any]) -> Tuple[bool, Any]:
        from .access_control import load_registry, record_action

        action = {"jev_submit_review": "review", "jev_update_inquiry": "update_inquiry",
                  "jev_delete_inquiry": "delete_inquiry"}[name]
        raw_id = args.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 1:
            return True, {"error": "validation_error", "message": "'id' must be a positive integer."}
        if name == "jev_delete_inquiry" and args.get("confirm") is not True:
            return True, {
                "error": "confirmation_required",
                "message": "Deleting an inquiry requires confirm=true. Nothing was changed.",
                "deleted": False,
            }
        guard = self._authorize_action(action)
        operator = None
        if guard is not None:
            if guard[0] is not None:
                return True, guard[0]
            operator = guard[1]
        who = operator.name if operator is not None else None

        def log(outcome: str) -> None:
            if operator is not None:
                record_action(self.db_path, action=action, operator=operator, outcome=outcome,
                              channel="mcp", target=f"inquiry:{raw_id}")

        conn = store.connect(self.db_path)
        try:
            if name == "jev_submit_review":
                status = args.get("status")
                if not isinstance(status, str):
                    log("failed")
                    return True, {"error": "validation_error", "message": "'status' must be a string: approved, corrected, or rejected."}
                corrections = args.get("corrections")
                if corrections is not None and not isinstance(corrections, dict):
                    log("failed")
                    return True, {"error": "validation_error", "message": "'corrections' must be an object."}
                try:
                    review = store.add_review(
                        conn, raw_id, status=status, corrections=corrections,
                        reviewer=who or args.get("reviewer"), note=args.get("note"),
                    )
                except KeyError:
                    log("failed")
                    return True, {"error": "not_found", "id": raw_id}
                item = store.get_inquiry(conn, raw_id) or {}
                log("ok")
                return False, {
                    "review": review,
                    "review_status": item.get("review_status"),
                    "review_count": len(item.get("reviews") or []),
                    "effective_classification": item.get("effective_classification"),
                }
            if name == "jev_update_inquiry":
                try:
                    result = store.update_inquiry(conn, raw_id, args.get("fields"), editor=who or args.get("editor"))
                except KeyError:
                    log("failed")
                    return True, {"error": "not_found", "id": raw_id}
                result["edit_history_count"] = len(store.get_inquiry_edits(conn, raw_id))
                result["classification_rerun"] = False
                log("ok")
                return False, result
            try:
                result = store.delete_inquiry(
                    conn, raw_id, deleted_by=who or args.get("deleted_by"), reason=args.get("reason")
                )
            except KeyError:
                log("failed")
                return True, {"error": "not_found", "id": raw_id, "deleted": False}
            log("ok")
            result["review_history"] = (
                "Retained unchanged in the append-only reviews table and hash chain, but no longer "
                "readable through jev_get_inquiry."
            )
            result["consent_records"] = "Unchanged: consent is recorded per database, not per inquiry."
            result["already_exported_or_sent"] = (
                "Not recalled: copies already written to an export file or sent by label return stay where they are. "
                "Existing database backups also keep the inquiry until those backups are removed."
            )
            result["reimport"] = "The content hash is kept, so re-importing the identical inquiry is skipped as a duplicate."
            return False, result
        except ValueError as exc:
            log("failed")
            return True, {"error": "validation_error", "message": str(exc)}
        finally:
            conn.close()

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
