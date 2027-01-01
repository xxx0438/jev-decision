"""InquiryOS inquiry store inside Jev: SQLite database, import, listing, search, filters, and human review history.

Pure standard library (``sqlite3``), so it runs without third-party packages.

- ``inquiries`` keeps the imported record and the original input payload unchanged.
- ``classifications`` is append-only: every Jev run (``inquiry_triage`` and
  ``inquiry_classification``) is stored with the full original output envelope, the
  backend, and whether probabilities were available. Re-running adds a new version.
  Original Jev predictions are NEVER overwritten by human reviews.
- ``reviews`` is append-only: every human review or correction adds a new row
  referencing the inquiry and classification version, recording the changed fields
  and the resulting effective decision for auditability.
- ``attachment_extractions`` holds the RFQ fields read from the attachments of an imported .eml
  (see ``jev.attachments``). The attachment files are not stored.
- Nothing here connects to email or HubSpot.
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .attachments import AttachmentPart, extract_message, extraction_enabled, ocr_enabled
from .backends.heuristic import _flatten_text, _normalize_inquiry_payload
from .batch import load_batch_records_with_locations, load_csv_text, parse_eml_message
from .engine import JevEngine
from .inquiry_classification import (
    BUYING_STAGES,
    CUSTOMER_TYPES,
    INDUSTRIES,
    INQUIRY_TYPES,
    PRODUCT_CATEGORIES,
)
from .validation import JevValidationError, validate_input

DEFAULT_DB_PATH = os.environ.get("JEV_DB_PATH", "data/inquiryos.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS inquiries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash TEXT NOT NULL UNIQUE,
    source_type TEXT NOT NULL,
    source_name TEXT,
    source_location TEXT,
    is_demo INTEGER NOT NULL DEFAULT 0,
    demo_label TEXT,
    sender TEXT,
    subject TEXT,
    body TEXT,
    company TEXT,
    crm_industry TEXT,
    crm_stage TEXT,
    received_at TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS classifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_id INTEGER NOT NULL REFERENCES inquiries(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    is_latest INTEGER NOT NULL DEFAULT 1,
    scenario TEXT NOT NULL,
    backend TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT,
    decision_json TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    probabilities_available INTEGER NOT NULL DEFAULT 0,
    inquiry_type TEXT,
    customer_type TEXT,
    industry TEXT,
    product_category TEXT,
    buying_stage TEXT,
    purchase_intent_score INTEGER,
    urgency_score INTEGER,
    is_spam INTEGER,
    triage_inquiry_type TEXT,
    triage_next_branch TEXT,
    triage_priority TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (inquiry_id, scenario, version)
);
CREATE INDEX IF NOT EXISTS idx_classifications_latest
    ON classifications (inquiry_id, scenario, is_latest);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_id INTEGER NOT NULL REFERENCES inquiries(id) ON DELETE CASCADE,
    classification_id INTEGER REFERENCES classifications(id) ON DELETE SET NULL,
    reviewer TEXT,
    status TEXT NOT NULL,
    corrected_fields_json TEXT NOT NULL,
    effective_decision_json TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_inquiry
    ON reviews (inquiry_id, id DESC);
CREATE TABLE IF NOT EXISTS taxonomy_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    config_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS taxonomy_assignments (
    inquiry_id INTEGER NOT NULL REFERENCES inquiries(id) ON DELETE CASCADE,
    field TEXT NOT NULL,
    value TEXT,
    source TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (inquiry_id, field)
);
-- Tamper resistance for direct SQL edits. The application appends classifications and
-- reviews and never rewrites them; these triggers also reject direct UPDATE/DELETE.
-- The only allowed change to classifications is marking an older version as superseded
-- (is_latest 1 -> 0, or leaving an already superseded row at 0) when a new version
-- is appended, with every other column unchanged.
-- Someone who can edit the database file can still drop these triggers; this raises the
-- bar and makes casual edits fail, it is not cryptographic immutability.
CREATE TRIGGER IF NOT EXISTS classifications_no_delete
BEFORE DELETE ON classifications
BEGIN
    SELECT RAISE(ABORT, 'classifications are append-only: DELETE is not allowed');
END;
CREATE TRIGGER IF NOT EXISTS classifications_append_only_update
BEFORE UPDATE ON classifications
WHEN NOT (((OLD.is_latest = 1 AND NEW.is_latest = 0) OR (OLD.is_latest = 0 AND NEW.is_latest = 0))
      AND NEW.id IS OLD.id
      AND NEW.inquiry_id IS OLD.inquiry_id
      AND NEW.version IS OLD.version
      AND NEW.scenario IS OLD.scenario
      AND NEW.backend IS OLD.backend
      AND NEW.mode IS OLD.mode
      AND NEW.model IS OLD.model
      AND NEW.decision_json IS OLD.decision_json
      AND NEW.envelope_json IS OLD.envelope_json
      AND NEW.probabilities_available IS OLD.probabilities_available
      AND NEW.inquiry_type IS OLD.inquiry_type
      AND NEW.customer_type IS OLD.customer_type
      AND NEW.industry IS OLD.industry
      AND NEW.product_category IS OLD.product_category
      AND NEW.buying_stage IS OLD.buying_stage
      AND NEW.purchase_intent_score IS OLD.purchase_intent_score
      AND NEW.urgency_score IS OLD.urgency_score
      AND NEW.is_spam IS OLD.is_spam
      AND NEW.triage_inquiry_type IS OLD.triage_inquiry_type
      AND NEW.triage_next_branch IS OLD.triage_next_branch
      AND NEW.triage_priority IS OLD.triage_priority
      AND NEW.created_at IS OLD.created_at)
BEGIN
    SELECT RAISE(ABORT, 'classifications are append-only: only superseding an older version (is_latest 1 -> 0) is allowed');
END;
CREATE TRIGGER IF NOT EXISTS reviews_no_update
BEFORE UPDATE ON reviews
BEGIN
    SELECT RAISE(ABORT, 'reviews are append-only: UPDATE is not allowed');
END;
CREATE TRIGGER IF NOT EXISTS reviews_no_delete
BEFORE DELETE ON reviews
BEGIN
    SELECT RAISE(ABORT, 'reviews are append-only: DELETE is not allowed');
END;

-- REPLACE bypass: with recursive_triggers off (SQLite default), the implicit DELETE done by
-- INSERT OR REPLACE / REPLACE INTO does not fire DELETE triggers. These BEFORE INSERT triggers
-- abort when the new row would collide with an existing primary key, or with the
-- (inquiry_id, scenario, version) unique key that SQLite would resolve by replacing the old row.
-- The application connects with PRAGMA recursive_triggers = ON as a second layer.
CREATE TRIGGER IF NOT EXISTS classifications_no_replace_insert
BEFORE INSERT ON classifications
WHEN (NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM classifications WHERE id = NEW.id))
  OR EXISTS (SELECT 1 FROM classifications
             WHERE inquiry_id = NEW.inquiry_id AND scenario = NEW.scenario AND version = NEW.version)
BEGIN
    SELECT RAISE(ABORT, 'classifications are append-only: INSERT OR REPLACE would rewrite an existing classification');
END;
CREATE TRIGGER IF NOT EXISTS reviews_no_replace_insert
BEFORE INSERT ON reviews
WHEN NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM reviews WHERE id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'reviews are append-only: INSERT OR REPLACE would rewrite an existing review');
END;

-- Append-only hash chain over classifications and reviews. Each inserted row adds one link whose
-- digest covers the previous digest and the row content (is_latest excluded, because superseding
-- an older version legitimately flips it). inquiries check recomputes the chain, so rows changed,
-- deleted, or inserted while the triggers were absent no longer match. The chain lives in the same
-- database file: someone who can edit the file can rewrite rows and rebuild the chain, so this is
-- tamper evidence against unnoticed edits, not cryptographic proof.
CREATE TABLE IF NOT EXISTS append_only_chain (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    source_table TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    content_json TEXT NOT NULL,
    prev_digest TEXT NOT NULL,
    digest TEXT NOT NULL,
    UNIQUE (source_table, row_id)
);
CREATE TABLE IF NOT EXISTS append_only_chain_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    initialized_at TEXT NOT NULL,
    baseline_links INTEGER NOT NULL
);

-- Databases created before the portable hash definition have chain triggers that call the
-- connection-local jev_sha256 function. Recreate both triggers with the pure-SQL definition.
DROP TRIGGER IF EXISTS classifications_chain_after_insert;
DROP TRIGGER IF EXISTS reviews_chain_after_insert;
CREATE TRIGGER IF NOT EXISTS classifications_chain_after_insert
AFTER INSERT ON classifications
BEGIN
    INSERT INTO append_only_chain (source_table, row_id, content_json, prev_digest, digest)
    VALUES ('classifications', NEW.id, json_array(NEW.id, NEW.inquiry_id, NEW.version, NEW.scenario, NEW.backend, NEW.mode, NEW.model, NEW.decision_json, NEW.envelope_json, NEW.probabilities_available, NEW.inquiry_type, NEW.customer_type, NEW.industry, NEW.product_category, NEW.buying_stage, NEW.purchase_intent_score, NEW.urgency_score, NEW.is_spam, NEW.triage_inquiry_type, NEW.triage_next_branch, NEW.triage_priority, NEW.created_at), COALESCE((SELECT digest FROM append_only_chain ORDER BY seq DESC LIMIT 1), '0000000000000000000000000000000000000000000000000000000000000000'),
            (WITH RECURSIVE
  sha_in(m0) AS (SELECT CAST(COALESCE(COALESCE((SELECT digest FROM append_only_chain ORDER BY seq DESC LIMIT 1), '0000000000000000000000000000000000000000000000000000000000000000') || '|' || 'classifications' || '|' || NEW.id || '|' || json_array(NEW.id, NEW.inquiry_id, NEW.version, NEW.scenario, NEW.backend, NEW.mode, NEW.model, NEW.decision_json, NEW.envelope_json, NEW.probabilities_available, NEW.inquiry_type, NEW.customer_type, NEW.industry, NEW.product_category, NEW.buying_stage, NEW.purchase_intent_score, NEW.urgency_score, NEW.is_spam, NEW.triage_inquiry_type, NEW.triage_next_branch, NEW.triage_priority, NEW.created_at), '') AS BLOB)),
  sha_pad(pb) AS (SELECT CAST(m0 || CAST(x'80' AS BLOB) || zeroblob((55 - (length(m0) % 64) + 64) % 64) || CAST(substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 56) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 48) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 40) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 32) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 24) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 16) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 8) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 0) & 255) + 1, 1) AS BLOB) AS BLOB) FROM sha_in),
  sha_run(bi, i, w0, w1, w2, w3, w4, w5, w6, w7, w8, w9, w10, w11, w12, w13, w14, w15, a, b, c, d, e, f, g, h, h0, h1, h2, h3, h4, h5, h6, h7) AS (
    SELECT 0, 0, ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), 1779033703, 3144134277, 1013904242, 2773480762, 1359893119, 2600822924, 528734635, 1541459225, 1779033703, 3144134277, 1013904242, 2773480762, 1359893119, 2600822924, 528734635, 1541459225 FROM sha_pad
    UNION ALL
    SELECT
           CASE WHEN (i < 64) THEN bi ELSE bi + 1 END,
           CASE WHEN i < 63 THEN i + 1 WHEN i = 63 THEN 64 ELSE 0 END,
           CASE WHEN i < 63 THEN w1 WHEN i = 63 THEN w0 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w2 WHEN i = 63 THEN w1 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w3 WHEN i = 63 THEN w2 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w4 WHEN i = 63 THEN w3 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w5 WHEN i = 63 THEN w4 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w6 WHEN i = 63 THEN w5 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w7 WHEN i = 63 THEN w6 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w8 WHEN i = 63 THEN w7 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w9 WHEN i = 63 THEN w8 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w10 WHEN i = 63 THEN w9 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w11 WHEN i = 63 THEN w10 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w12 WHEN i = 63 THEN w11 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w13 WHEN i = 63 THEN w12 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w14 WHEN i = 63 THEN w13 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w15 WHEN i = 63 THEN w14 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN ((w0 + ((((((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) | ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295)) - (((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) & ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295))) | ((w1 >> 3) & 4294967295)) - (((((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) | ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295)) - (((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) & ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295))) & ((w1 >> 3) & 4294967295))) + w9 + ((((((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) | ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295)) - (((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) & ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295))) | ((w14 >> 10) & 4294967295)) - (((((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) | ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295)) - (((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) & ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295))) & ((w14 >> 10) & 4294967295)))) & 4294967295) WHEN i = 63 THEN w15 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN (i < 64) THEN ((((h + ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295))) | ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295)) - ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)))) & ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295))) + (((e & f) | (((~e) & 4294967295) & g)) - ((e & f) & (((~e) & 4294967295) & g))) + (CASE i WHEN 0 THEN 1116352408 WHEN 1 THEN 1899447441 WHEN 2 THEN 3049323471 WHEN 3 THEN 3921009573 WHEN 4 THEN 961987163 WHEN 5 THEN 1508970993 WHEN 6 THEN 2453635748 WHEN 7 THEN 2870763221 WHEN 8 THEN 3624381080 WHEN 9 THEN 310598401 WHEN 10 THEN 607225278 WHEN 11 THEN 1426881987 WHEN 12 THEN 1925078388 WHEN 13 THEN 2162078206 WHEN 14 THEN 2614888103 WHEN 15 THEN 3248222580 WHEN 16 THEN 3835390401 WHEN 17 THEN 4022224774 WHEN 18 THEN 264347078 WHEN 19 THEN 604807628 WHEN 20 THEN 770255983 WHEN 21 THEN 1249150122 WHEN 22 THEN 1555081692 WHEN 23 THEN 1996064986 WHEN 24 THEN 2554220882 WHEN 25 THEN 2821834349 WHEN 26 THEN 2952996808 WHEN 27 THEN 3210313671 WHEN 28 THEN 3336571891 WHEN 29 THEN 3584528711 WHEN 30 THEN 113926993 WHEN 31 THEN 338241895 WHEN 32 THEN 666307205 WHEN 33 THEN 773529912 WHEN 34 THEN 1294757372 WHEN 35 THEN 1396182291 WHEN 36 THEN 1695183700 WHEN 37 THEN 1986661051 WHEN 38 THEN 2177026350 WHEN 39 THEN 2456956037 WHEN 40 THEN 2730485921 WHEN 41 THEN 2820302411 WHEN 42 THEN 3259730800 WHEN 43 THEN 3345764771 WHEN 44 THEN 3516065817 WHEN 45 THEN 3600352804 WHEN 46 THEN 4094571909 WHEN 47 THEN 275423344 WHEN 48 THEN 430227734 WHEN 49 THEN 506948616 WHEN 50 THEN 659060556 WHEN 51 THEN 883997877 WHEN 52 THEN 958139571 WHEN 53 THEN 1322822218 WHEN 54 THEN 1537002063 WHEN 55 THEN 1747873779 WHEN 56 THEN 1955562222 WHEN 57 THEN 2024104815 WHEN 58 THEN 2227730452 WHEN 59 THEN 2361852424 WHEN 60 THEN 2428436474 WHEN 61 THEN 2756734187 WHEN 62 THEN 3204031479 WHEN 63 THEN 3329325298 END) + w0) & 4294967295) + ((((((((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) | ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295)) - (((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) & ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295))) | ((((a) >> 22) | (((a) << 10) & 4294967295)) & 4294967295)) - ((((((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) | ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295)) - (((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) & ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295)))) & ((((a) >> 22) | (((a) << 10) & 4294967295)) & 4294967295))) + ((((a & b) | (a & c)) - ((a & b) & (a & c)) | (b & c)) - ((((a & b) | (a & c)) - ((a & b) & (a & c))) & (b & c)))) & 4294967295)) & 4294967295) ELSE ((h0 + a) & 4294967295) END,
           CASE WHEN (i < 64) THEN a ELSE ((h1 + b) & 4294967295) END,
           CASE WHEN (i < 64) THEN b ELSE ((h2 + c) & 4294967295) END,
           CASE WHEN (i < 64) THEN c ELSE ((h3 + d) & 4294967295) END,
           CASE WHEN (i < 64) THEN ((d + ((h + ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295))) | ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295)) - ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)))) & ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295))) + (((e & f) | (((~e) & 4294967295) & g)) - ((e & f) & (((~e) & 4294967295) & g))) + (CASE i WHEN 0 THEN 1116352408 WHEN 1 THEN 1899447441 WHEN 2 THEN 3049323471 WHEN 3 THEN 3921009573 WHEN 4 THEN 961987163 WHEN 5 THEN 1508970993 WHEN 6 THEN 2453635748 WHEN 7 THEN 2870763221 WHEN 8 THEN 3624381080 WHEN 9 THEN 310598401 WHEN 10 THEN 607225278 WHEN 11 THEN 1426881987 WHEN 12 THEN 1925078388 WHEN 13 THEN 2162078206 WHEN 14 THEN 2614888103 WHEN 15 THEN 3248222580 WHEN 16 THEN 3835390401 WHEN 17 THEN 4022224774 WHEN 18 THEN 264347078 WHEN 19 THEN 604807628 WHEN 20 THEN 770255983 WHEN 21 THEN 1249150122 WHEN 22 THEN 1555081692 WHEN 23 THEN 1996064986 WHEN 24 THEN 2554220882 WHEN 25 THEN 2821834349 WHEN 26 THEN 2952996808 WHEN 27 THEN 3210313671 WHEN 28 THEN 3336571891 WHEN 29 THEN 3584528711 WHEN 30 THEN 113926993 WHEN 31 THEN 338241895 WHEN 32 THEN 666307205 WHEN 33 THEN 773529912 WHEN 34 THEN 1294757372 WHEN 35 THEN 1396182291 WHEN 36 THEN 1695183700 WHEN 37 THEN 1986661051 WHEN 38 THEN 2177026350 WHEN 39 THEN 2456956037 WHEN 40 THEN 2730485921 WHEN 41 THEN 2820302411 WHEN 42 THEN 3259730800 WHEN 43 THEN 3345764771 WHEN 44 THEN 3516065817 WHEN 45 THEN 3600352804 WHEN 46 THEN 4094571909 WHEN 47 THEN 275423344 WHEN 48 THEN 430227734 WHEN 49 THEN 506948616 WHEN 50 THEN 659060556 WHEN 51 THEN 883997877 WHEN 52 THEN 958139571 WHEN 53 THEN 1322822218 WHEN 54 THEN 1537002063 WHEN 55 THEN 1747873779 WHEN 56 THEN 1955562222 WHEN 57 THEN 2024104815 WHEN 58 THEN 2227730452 WHEN 59 THEN 2361852424 WHEN 60 THEN 2428436474 WHEN 61 THEN 2756734187 WHEN 62 THEN 3204031479 WHEN 63 THEN 3329325298 END) + w0) & 4294967295)) & 4294967295) ELSE ((h4 + e) & 4294967295) END,
           CASE WHEN (i < 64) THEN e ELSE ((h5 + f) & 4294967295) END,
           CASE WHEN (i < 64) THEN f ELSE ((h6 + g) & 4294967295) END,
           CASE WHEN (i < 64) THEN g ELSE ((h7 + h) & 4294967295) END,
           CASE WHEN (i < 64) THEN h0 ELSE ((h0 + a) & 4294967295) END,
           CASE WHEN (i < 64) THEN h1 ELSE ((h1 + b) & 4294967295) END,
           CASE WHEN (i < 64) THEN h2 ELSE ((h2 + c) & 4294967295) END,
           CASE WHEN (i < 64) THEN h3 ELSE ((h3 + d) & 4294967295) END,
           CASE WHEN (i < 64) THEN h4 ELSE ((h4 + e) & 4294967295) END,
           CASE WHEN (i < 64) THEN h5 ELSE ((h5 + f) & 4294967295) END,
           CASE WHEN (i < 64) THEN h6 ELSE ((h6 + g) & 4294967295) END,
           CASE WHEN (i < 64) THEN h7 ELSE ((h7 + h) & 4294967295) END
    FROM sha_run, sha_pad
    WHERE i < 64 OR (i = 64 AND (bi + 1) * 64 < length(pb))
  )
  SELECT lower(substr('0000000' || printf('%x', (h0 + a) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h1 + b) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h2 + c) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h3 + d) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h4 + e) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h5 + f) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h6 + g) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h7 + h) & 4294967295), -8, 8))
  FROM sha_run WHERE i = 64 ORDER BY bi DESC LIMIT 1));
END;

CREATE TRIGGER IF NOT EXISTS reviews_chain_after_insert
AFTER INSERT ON reviews
BEGIN
    INSERT INTO append_only_chain (source_table, row_id, content_json, prev_digest, digest)
    VALUES ('reviews', NEW.id, json_array(NEW.id, NEW.inquiry_id, NEW.classification_id, NEW.reviewer, NEW.status, NEW.corrected_fields_json, NEW.effective_decision_json, NEW.note, NEW.created_at), COALESCE((SELECT digest FROM append_only_chain ORDER BY seq DESC LIMIT 1), '0000000000000000000000000000000000000000000000000000000000000000'),
            (WITH RECURSIVE
  sha_in(m0) AS (SELECT CAST(COALESCE(COALESCE((SELECT digest FROM append_only_chain ORDER BY seq DESC LIMIT 1), '0000000000000000000000000000000000000000000000000000000000000000') || '|' || 'reviews' || '|' || NEW.id || '|' || json_array(NEW.id, NEW.inquiry_id, NEW.classification_id, NEW.reviewer, NEW.status, NEW.corrected_fields_json, NEW.effective_decision_json, NEW.note, NEW.created_at), '') AS BLOB)),
  sha_pad(pb) AS (SELECT CAST(m0 || CAST(x'80' AS BLOB) || zeroblob((55 - (length(m0) % 64) + 64) % 64) || CAST(substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 56) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 48) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 40) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 32) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 24) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 16) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 8) & 255) + 1, 1) || substr(x'000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9fa0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebfc0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedfe0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff', (((length(m0) * 8) >> 0) & 255) + 1, 1) AS BLOB) AS BLOB) FROM sha_in),
  sha_run(bi, i, w0, w1, w2, w3, w4, w5, w6, w7, w8, w9, w10, w11, w12, w13, w14, w15, a, b, c, d, e, f, g, h, h0, h1, h2, h3, h4, h5, h6, h7) AS (
    SELECT 0, 0, ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 0 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 4 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 8 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 12 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 16 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 20 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 24 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 28 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 32 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 36 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 40 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 44 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 48 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 52 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 56 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), ((((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, 60 + 1 + 3, 1)), 2, 1)) - 1)) << 0)), 1779033703, 3144134277, 1013904242, 2773480762, 1359893119, 2600822924, 528734635, 1541459225, 1779033703, 3144134277, 1013904242, 2773480762, 1359893119, 2600822924, 528734635, 1541459225 FROM sha_pad
    UNION ALL
    SELECT
           CASE WHEN (i < 64) THEN bi ELSE bi + 1 END,
           CASE WHEN i < 63 THEN i + 1 WHEN i = 63 THEN 64 ELSE 0 END,
           CASE WHEN i < 63 THEN w1 WHEN i = 63 THEN w0 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 0 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w2 WHEN i = 63 THEN w1 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 4 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w3 WHEN i = 63 THEN w2 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 8 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w4 WHEN i = 63 THEN w3 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 12 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w5 WHEN i = 63 THEN w4 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 16 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w6 WHEN i = 63 THEN w5 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 20 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w7 WHEN i = 63 THEN w6 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 24 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w8 WHEN i = 63 THEN w7 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 28 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w9 WHEN i = 63 THEN w8 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 32 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w10 WHEN i = 63 THEN w9 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 36 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w11 WHEN i = 63 THEN w10 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 40 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w12 WHEN i = 63 THEN w11 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 44 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w13 WHEN i = 63 THEN w12 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 48 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w14 WHEN i = 63 THEN w13 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 52 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN w15 WHEN i = 63 THEN w14 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 56 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN i < 63 THEN ((w0 + ((((((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) | ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295)) - (((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) & ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295))) | ((w1 >> 3) & 4294967295)) - (((((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) | ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295)) - (((((w1) >> 7) | (((w1) << 25) & 4294967295)) & 4294967295) & ((((w1) >> 18) | (((w1) << 14) & 4294967295)) & 4294967295))) & ((w1 >> 3) & 4294967295))) + w9 + ((((((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) | ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295)) - (((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) & ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295))) | ((w14 >> 10) & 4294967295)) - (((((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) | ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295)) - (((((w14) >> 17) | (((w14) << 15) & 4294967295)) & 4294967295) & ((((w14) >> 19) | (((w14) << 13) & 4294967295)) & 4294967295))) & ((w14 >> 10) & 4294967295)))) & 4294967295) WHEN i = 63 THEN w15 ELSE ((((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 0, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 0, 1)), 2, 1)) - 1)) << 24) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 1, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 1, 1)), 2, 1)) - 1)) << 16) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 2, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 2, 1)), 2, 1)) - 1)) << 8) | (((instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 3, 1)), 1, 1)) - 1) * 16 + (instr('0123456789ABCDEF', substr(hex(substr(pb, (bi + 1) * 64 + 60 + 1 + 3, 1)), 2, 1)) - 1)) << 0)) END,
           CASE WHEN (i < 64) THEN ((((h + ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295))) | ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295)) - ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)))) & ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295))) + (((e & f) | (((~e) & 4294967295) & g)) - ((e & f) & (((~e) & 4294967295) & g))) + (CASE i WHEN 0 THEN 1116352408 WHEN 1 THEN 1899447441 WHEN 2 THEN 3049323471 WHEN 3 THEN 3921009573 WHEN 4 THEN 961987163 WHEN 5 THEN 1508970993 WHEN 6 THEN 2453635748 WHEN 7 THEN 2870763221 WHEN 8 THEN 3624381080 WHEN 9 THEN 310598401 WHEN 10 THEN 607225278 WHEN 11 THEN 1426881987 WHEN 12 THEN 1925078388 WHEN 13 THEN 2162078206 WHEN 14 THEN 2614888103 WHEN 15 THEN 3248222580 WHEN 16 THEN 3835390401 WHEN 17 THEN 4022224774 WHEN 18 THEN 264347078 WHEN 19 THEN 604807628 WHEN 20 THEN 770255983 WHEN 21 THEN 1249150122 WHEN 22 THEN 1555081692 WHEN 23 THEN 1996064986 WHEN 24 THEN 2554220882 WHEN 25 THEN 2821834349 WHEN 26 THEN 2952996808 WHEN 27 THEN 3210313671 WHEN 28 THEN 3336571891 WHEN 29 THEN 3584528711 WHEN 30 THEN 113926993 WHEN 31 THEN 338241895 WHEN 32 THEN 666307205 WHEN 33 THEN 773529912 WHEN 34 THEN 1294757372 WHEN 35 THEN 1396182291 WHEN 36 THEN 1695183700 WHEN 37 THEN 1986661051 WHEN 38 THEN 2177026350 WHEN 39 THEN 2456956037 WHEN 40 THEN 2730485921 WHEN 41 THEN 2820302411 WHEN 42 THEN 3259730800 WHEN 43 THEN 3345764771 WHEN 44 THEN 3516065817 WHEN 45 THEN 3600352804 WHEN 46 THEN 4094571909 WHEN 47 THEN 275423344 WHEN 48 THEN 430227734 WHEN 49 THEN 506948616 WHEN 50 THEN 659060556 WHEN 51 THEN 883997877 WHEN 52 THEN 958139571 WHEN 53 THEN 1322822218 WHEN 54 THEN 1537002063 WHEN 55 THEN 1747873779 WHEN 56 THEN 1955562222 WHEN 57 THEN 2024104815 WHEN 58 THEN 2227730452 WHEN 59 THEN 2361852424 WHEN 60 THEN 2428436474 WHEN 61 THEN 2756734187 WHEN 62 THEN 3204031479 WHEN 63 THEN 3329325298 END) + w0) & 4294967295) + ((((((((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) | ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295)) - (((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) & ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295))) | ((((a) >> 22) | (((a) << 10) & 4294967295)) & 4294967295)) - ((((((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) | ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295)) - (((((a) >> 2) | (((a) << 30) & 4294967295)) & 4294967295) & ((((a) >> 13) | (((a) << 19) & 4294967295)) & 4294967295)))) & ((((a) >> 22) | (((a) << 10) & 4294967295)) & 4294967295))) + ((((a & b) | (a & c)) - ((a & b) & (a & c)) | (b & c)) - ((((a & b) | (a & c)) - ((a & b) & (a & c))) & (b & c)))) & 4294967295)) & 4294967295) ELSE ((h0 + a) & 4294967295) END,
           CASE WHEN (i < 64) THEN a ELSE ((h1 + b) & 4294967295) END,
           CASE WHEN (i < 64) THEN b ELSE ((h2 + c) & 4294967295) END,
           CASE WHEN (i < 64) THEN c ELSE ((h3 + d) & 4294967295) END,
           CASE WHEN (i < 64) THEN ((d + ((h + ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295))) | ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295)) - ((((((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) | ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)) - (((((e) >> 6) | (((e) << 26) & 4294967295)) & 4294967295) & ((((e) >> 11) | (((e) << 21) & 4294967295)) & 4294967295)))) & ((((e) >> 25) | (((e) << 7) & 4294967295)) & 4294967295))) + (((e & f) | (((~e) & 4294967295) & g)) - ((e & f) & (((~e) & 4294967295) & g))) + (CASE i WHEN 0 THEN 1116352408 WHEN 1 THEN 1899447441 WHEN 2 THEN 3049323471 WHEN 3 THEN 3921009573 WHEN 4 THEN 961987163 WHEN 5 THEN 1508970993 WHEN 6 THEN 2453635748 WHEN 7 THEN 2870763221 WHEN 8 THEN 3624381080 WHEN 9 THEN 310598401 WHEN 10 THEN 607225278 WHEN 11 THEN 1426881987 WHEN 12 THEN 1925078388 WHEN 13 THEN 2162078206 WHEN 14 THEN 2614888103 WHEN 15 THEN 3248222580 WHEN 16 THEN 3835390401 WHEN 17 THEN 4022224774 WHEN 18 THEN 264347078 WHEN 19 THEN 604807628 WHEN 20 THEN 770255983 WHEN 21 THEN 1249150122 WHEN 22 THEN 1555081692 WHEN 23 THEN 1996064986 WHEN 24 THEN 2554220882 WHEN 25 THEN 2821834349 WHEN 26 THEN 2952996808 WHEN 27 THEN 3210313671 WHEN 28 THEN 3336571891 WHEN 29 THEN 3584528711 WHEN 30 THEN 113926993 WHEN 31 THEN 338241895 WHEN 32 THEN 666307205 WHEN 33 THEN 773529912 WHEN 34 THEN 1294757372 WHEN 35 THEN 1396182291 WHEN 36 THEN 1695183700 WHEN 37 THEN 1986661051 WHEN 38 THEN 2177026350 WHEN 39 THEN 2456956037 WHEN 40 THEN 2730485921 WHEN 41 THEN 2820302411 WHEN 42 THEN 3259730800 WHEN 43 THEN 3345764771 WHEN 44 THEN 3516065817 WHEN 45 THEN 3600352804 WHEN 46 THEN 4094571909 WHEN 47 THEN 275423344 WHEN 48 THEN 430227734 WHEN 49 THEN 506948616 WHEN 50 THEN 659060556 WHEN 51 THEN 883997877 WHEN 52 THEN 958139571 WHEN 53 THEN 1322822218 WHEN 54 THEN 1537002063 WHEN 55 THEN 1747873779 WHEN 56 THEN 1955562222 WHEN 57 THEN 2024104815 WHEN 58 THEN 2227730452 WHEN 59 THEN 2361852424 WHEN 60 THEN 2428436474 WHEN 61 THEN 2756734187 WHEN 62 THEN 3204031479 WHEN 63 THEN 3329325298 END) + w0) & 4294967295)) & 4294967295) ELSE ((h4 + e) & 4294967295) END,
           CASE WHEN (i < 64) THEN e ELSE ((h5 + f) & 4294967295) END,
           CASE WHEN (i < 64) THEN f ELSE ((h6 + g) & 4294967295) END,
           CASE WHEN (i < 64) THEN g ELSE ((h7 + h) & 4294967295) END,
           CASE WHEN (i < 64) THEN h0 ELSE ((h0 + a) & 4294967295) END,
           CASE WHEN (i < 64) THEN h1 ELSE ((h1 + b) & 4294967295) END,
           CASE WHEN (i < 64) THEN h2 ELSE ((h2 + c) & 4294967295) END,
           CASE WHEN (i < 64) THEN h3 ELSE ((h3 + d) & 4294967295) END,
           CASE WHEN (i < 64) THEN h4 ELSE ((h4 + e) & 4294967295) END,
           CASE WHEN (i < 64) THEN h5 ELSE ((h5 + f) & 4294967295) END,
           CASE WHEN (i < 64) THEN h6 ELSE ((h6 + g) & 4294967295) END,
           CASE WHEN (i < 64) THEN h7 ELSE ((h7 + h) & 4294967295) END
    FROM sha_run, sha_pad
    WHERE i < 64 OR (i = 64 AND (bi + 1) * 64 < length(pb))
  )
  SELECT lower(substr('0000000' || printf('%x', (h0 + a) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h1 + b) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h2 + c) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h3 + d) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h4 + e) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h5 + f) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h6 + g) & 4294967295), -8, 8) || substr('0000000' || printf('%x', (h7 + h) & 4294967295), -8, 8))
  FROM sha_run WHERE i = 64 ORDER BY bi DESC LIMIT 1));
END;

CREATE TRIGGER IF NOT EXISTS append_only_chain_no_update
BEFORE UPDATE ON append_only_chain
BEGIN
    SELECT RAISE(ABORT, 'append_only_chain is append-only: UPDATE is not allowed');
END;
CREATE TRIGGER IF NOT EXISTS append_only_chain_no_delete
BEFORE DELETE ON append_only_chain
BEGIN
    SELECT RAISE(ABORT, 'append_only_chain is append-only: DELETE is not allowed');
END;
CREATE TRIGGER IF NOT EXISTS append_only_chain_no_replace_insert
BEFORE INSERT ON append_only_chain
WHEN (NEW.seq IS NOT NULL AND EXISTS (SELECT 1 FROM append_only_chain WHERE seq = NEW.seq))
  OR EXISTS (SELECT 1 FROM append_only_chain WHERE source_table = NEW.source_table AND row_id = NEW.row_id)
BEGIN
    SELECT RAISE(ABORT, 'append_only_chain is append-only: INSERT OR REPLACE would rewrite an existing link');
END;

-- Inquiries removed with jev_delete_inquiry (MCP). The inquiry row stays as a tombstone with its
-- text scrubbed, because classifications and reviews reference it and are append-only (their
-- DELETE triggers also block the ON DELETE CASCADE). Removed inquiries are hidden from listing,
-- detail, summaries, evaluation, and consented export / label return.
CREATE TABLE IF NOT EXISTS inquiry_deletions (
    inquiry_id INTEGER PRIMARY KEY REFERENCES inquiries(id),
    deleted_at TEXT NOT NULL,
    deleted_by TEXT,
    reason TEXT,
    reviews_retained INTEGER NOT NULL DEFAULT 0,
    classifications_retained INTEGER NOT NULL DEFAULT 0
);
-- Append-only audit trail of jev_update_inquiry edits to stored inquiry fields.
CREATE TABLE IF NOT EXISTS inquiry_edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_id INTEGER NOT NULL REFERENCES inquiries(id),
    editor TEXT,
    changes_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS inquiry_edits_no_delete
BEFORE DELETE ON inquiry_edits
BEGIN
    SELECT RAISE(ABORT, 'inquiry_edits are append-only: DELETE is not allowed');
END;
-- RFQ fields read from the attachments of an imported email (jev.attachments). The attachment
-- files themselves are not stored. This is kept apart from payload_json, so duplicate detection
-- does not depend on the extraction rules, and apart from classifications, which stay after an
-- inquiry is deleted. Deleting an inquiry deletes these rows.
CREATE TABLE IF NOT EXISTS attachment_extractions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_id INTEGER NOT NULL REFERENCES inquiries(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachment_extractions_inquiry
    ON attachment_extractions (inquiry_id, id);
"""

FILTER_FIELDS = (
    "inquiry_type",
    "customer_type",
    "industry",
    "product_category",
    "buying_stage",
)

REVIEW_STATUSES = ("approved", "corrected", "rejected")
REVIEW_FILTER_STATUSES = ("unreviewed",) + REVIEW_STATUSES

CORRECTABLE_ENUM_FIELDS: Dict[str, Tuple[str, ...]] = {
    "inquiry_type": INQUIRY_TYPES,
    "customer_type": CUSTOMER_TYPES,
    "industry": INDUSTRIES,
    "product_category": PRODUCT_CATEGORIES,
    "buying_stage": BUYING_STAGES,
}
CORRECTABLE_INT_FIELDS = ("purchase_intent_score", "urgency_score")
CORRECTABLE_BOOL_FIELDS = ("is_spam",)
CORRECTABLE_FIELDS = (
    tuple(CORRECTABLE_ENUM_FIELDS.keys()) + CORRECTABLE_INT_FIELDS + CORRECTABLE_BOOL_FIELDS
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")



GENESIS_DIGEST = "0000000000000000000000000000000000000000000000000000000000000000"
CHAIN_COLUMNS = {
    "classifications": ('id', 'inquiry_id', 'version', 'scenario', 'backend', 'mode', 'model', 'decision_json', 'envelope_json', 'probabilities_available', 'inquiry_type', 'customer_type', 'industry', 'product_category', 'buying_stage', 'purchase_intent_score', 'urgency_score', 'is_spam', 'triage_inquiry_type', 'triage_next_branch', 'triage_priority', 'created_at'),
    "reviews": ('id', 'inquiry_id', 'classification_id', 'reviewer', 'status', 'corrected_fields_json', 'effective_decision_json', 'note', 'created_at'),
}


def _sqlite_sha256(*parts: Any) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(("" if p is None else str(p)).encode("utf-8"))
    return h.hexdigest()


def chain_digest(prev: str, table: str, row_id: int, content_json: str) -> str:
    return _sqlite_sha256(prev + "|" + table + "|" + str(row_id) + "|" + content_json)


def row_content_json(table: str, row: Any) -> str:
    return json.dumps([row[c] for c in CHAIN_COLUMNS[table]], ensure_ascii=False, separators=(",", ":"))


def _ensure_chain_baseline(conn: sqlite3.Connection) -> None:
    """Create the baseline links for rows that existed before the hash chain was introduced.

    Rows are baselined in classifications-by-id then reviews-by-id order. The baseline records the
    rows as they are when the chain is first created; it cannot show changes made before that.
    """
    if conn.execute("SELECT 1 FROM append_only_chain_meta WHERE id = 1").fetchone() is not None:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT 1 FROM append_only_chain_meta WHERE id = 1").fetchone() is None:
            baseline = 0
            linked = {
                (r[0], r[1]) for r in conn.execute("SELECT source_table, row_id FROM append_only_chain")
            }
            for table in ("classifications", "reviews"):
                cols = ", ".join(CHAIN_COLUMNS[table])
                for row in conn.execute(f"SELECT {cols} FROM {table} ORDER BY id").fetchall():
                    if (table, row["id"]) in linked:
                        continue
                    prev_row = conn.execute(
                        "SELECT digest FROM append_only_chain ORDER BY seq DESC LIMIT 1"
                    ).fetchone()
                    prev = prev_row[0] if prev_row else GENESIS_DIGEST
                    content = row_content_json(table, row)
                    conn.execute(
                        "INSERT INTO append_only_chain (source_table, row_id, content_json, prev_digest, digest) "
                        "VALUES (?,?,?,?,?)",
                        (table, row["id"], content, prev, chain_digest(prev, table, row["id"], content)),
                    )
                    baseline += 1
            conn.execute(
                "INSERT INTO append_only_chain_meta (id, initialized_at, baseline_links) VALUES (1, ?, ?)",
                (_now(), baseline),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

def mkdir_private(directory: Path) -> None:
    """Create missing directories with mode 0700; never chmod pre-existing directories."""
    to_create: List[Path] = []
    cur = directory
    while not cur.exists():
        to_create.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for d in reversed(to_create):
        d.mkdir(mode=0o700, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass


def db_lock_path(db_path: str | Path) -> Path:
    """Return the sidecar lock file path used to coordinate app connections with restore."""
    resolved = Path(db_path).resolve()
    return resolved.with_name(resolved.name + ".lock")


class _LockedConnection(sqlite3.Connection):
    """SQLite connection holding a shared flock on <db>.lock until closed.

    restore_database requires an exclusive lock on the same file so a restore
    cannot replace the database while an application connection still has it open.
    """

    _jev_lock_fd: Optional[int] = None

    def _attach_lock(self, fd: int) -> None:
        self._jev_lock_fd = fd

    def _release_lock(self) -> None:
        fd = self._jev_lock_fd
        self._jev_lock_fd = None
        if fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._release_lock()

    def __del__(self) -> None:
        self._release_lock()


def connect(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    is_memory = str(path) == ":memory:"
    from .inquiry_maintenance import InquiryStoreError

    if not is_memory and path.is_dir():
        raise InquiryStoreError(f"Database path is a directory, not a file: {path}")
    if not is_memory:
        mkdir_private(path.parent)

    lock_fd: Optional[int] = None
    existed = True
    side_existed: Dict[str, bool] = {}
    if not is_memory:
        existed = path.exists()
        side_existed = {s: path.with_name(path.name + s).exists() for s in ("-wal", "-shm")}
        if fcntl is not None:
            lpath = db_lock_path(path)
            lpath_existed = lpath.exists()
            try:
                lock_fd = os.open(str(lpath), os.O_RDWR | os.O_CREAT, 0o600)
                if not lpath_existed and os.name == "posix":
                    try:
                        os.chmod(lpath, 0o600)
                    except OSError:
                        pass
                fcntl.flock(lock_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                if lock_fd is not None:
                    os.close(lock_fd)
                raise InquiryStoreError(
                    f"Cannot open inquiry database {path}: another operation (such as restore) "
                    "holds an exclusive lock."
                ) from exc
            except OSError:
                if lock_fd is not None:
                    os.close(lock_fd)
                raise
        if not existed:
            try:
                fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)
                if os.name == "posix":
                    os.chmod(path, 0o600)
            except FileExistsError:
                existed = True
            except OSError:
                if lock_fd is not None:
                    try:
                        if fcntl is not None:
                            fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                    os.close(lock_fd)
                raise

    conn: Optional[_LockedConnection] = None
    try:
        conn = sqlite3.connect(str(path), factory=_LockedConnection)
        if lock_fd is not None:
            conn._attach_lock(lock_fd)
            lock_fd = None
        conn.row_factory = sqlite3.Row
        conn.create_function("jev_sha256", -1, _sqlite_sha256, deterministic=True)
        # Make implicit REPLACE deletes fire DELETE triggers too.
        conn.execute("PRAGMA recursive_triggers = ON")
        conn.execute("PRAGMA foreign_keys = ON")
        if not is_memory:
            conn.execute("PRAGMA journal_mode = WAL")
            # FULL sync keeps committed reviews/imports durable across OS crashes.
            conn.execute("PRAGMA synchronous = FULL")
        conn.executescript(SCHEMA)
        _ensure_chain_baseline(conn)
        if not is_memory and os.name == "posix":
            # Newly created -wal/-shm files are private (0600) even when an existing
            # database file has wider permissions (for example 0644). Sidecar files that
            # already existed keep their permissions, and the main database file is never
            # chmodded here unless this call created it.
            for suffix in ("-wal", "-shm"):
                side = path.with_name(path.name + suffix)
                if not side_existed.get(suffix, False) and side.exists():
                    try:
                        os.chmod(side, 0o600)
                    except OSError:
                        pass
    except sqlite3.DatabaseError as exc:
        if conn is not None:
            conn.close()
        elif lock_fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
        raise InquiryStoreError(
            f"Cannot open inquiry database {path}: {exc}. "
            "Check that the path is a writable SQLite file; restore from a backup if it is damaged."
        ) from exc
    except OSError:
        if conn is not None:
            conn.close()
        elif lock_fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
        raise
    return conn


def _content_hash(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def classify_and_store(
    conn: sqlite3.Connection, inquiry_id: int, engine: JevEngine
) -> Dict[str, Any]:
    row = conn.execute("SELECT payload_json FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone()
    if row is None:
        raise KeyError(f"inquiry {inquiry_id} not found")
    payload = json.loads(row["payload_json"])
    stored: Dict[str, Any] = {}
    for scenario in ("inquiry_triage", "inquiry_classification"):
        envelope = engine.decide(scenario, payload)
        decision = envelope["decision"]
        prev = conn.execute(
            "SELECT MAX(version) AS v FROM classifications WHERE inquiry_id = ? AND scenario = ?",
            (inquiry_id, scenario),
        ).fetchone()["v"]
        version = (prev or 0) + 1
        conn.execute(
            "UPDATE classifications SET is_latest = 0 WHERE inquiry_id = ? AND scenario = ?",
            (inquiry_id, scenario),
        )
        is_cls = scenario == "inquiry_classification"
        conn.execute(
            """INSERT INTO classifications (
                inquiry_id, version, is_latest, scenario, backend, mode, model,
                decision_json, envelope_json, probabilities_available,
                inquiry_type, customer_type, industry, product_category, buying_stage,
                purchase_intent_score, urgency_score, is_spam,
                triage_inquiry_type, triage_next_branch, triage_priority, created_at
            ) VALUES (?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                inquiry_id,
                version,
                scenario,
                envelope["engine"]["backend"],
                envelope["engine"]["mode"],
                envelope["engine"]["model"],
                json.dumps(decision, ensure_ascii=False),
                json.dumps(envelope, ensure_ascii=False),
                1 if decision.get("probabilities_available") else 0,
                decision.get("inquiry_type") if is_cls else None,
                decision.get("customer_type"),
                decision.get("industry"),
                decision.get("product_category"),
                decision.get("buying_stage"),
                decision.get("purchase_intent_score"),
                decision.get("urgency_score"),
                (1 if decision.get("is_spam") else 0) if is_cls else None,
                decision.get("triage_inquiry_type") if is_cls else decision.get("inquiry_type"),
                decision.get("triage_next_branch") if is_cls else decision.get("next_branch"),
                decision.get("triage_priority") if is_cls else decision.get("priority"),
                _now(),
            ),
        )
        stored[scenario] = envelope
    return stored


def import_records(
    conn: sqlite3.Connection,
    records: List[Tuple[Dict[str, Any], str]],
    *,
    source_type: str,
    source_name: Optional[str] = None,
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    backend: str = "heuristic",
    attachments: Optional[Dict[int, Sequence[AttachmentPart]]] = None,
) -> Dict[str, Any]:
    """Import (payload, location) records, skipping duplicates and reporting invalid rows.

    ``attachments`` maps a record's index to the files that came with it. They are read only for
    new records.
    """
    engine = JevEngine(backend=backend)
    imported = 0
    duplicates = 0
    invalid: List[Dict[str, str]] = []
    ids: List[int] = []
    extracted: List[Dict[str, Any]] = []
    for index, (payload, location) in enumerate(records):
        try:
            validate_input("inquiry_classification", payload)
        except JevValidationError as exc:
            invalid.append({"location": location, "message": str(exc)})
            continue
        digest = _content_hash(payload)
        if conn.execute("SELECT 1 FROM inquiries WHERE content_hash = ?", (digest,)).fetchone():
            duplicates += 1
            continue
        # Before the first INSERT, so the database is not locked while files are being read.
        parts = (attachments or {}).get(index) or ()
        extractions = extract_message(parts, ocr=ocr_enabled()) if parts and extraction_enabled() else []
        email, crm = _normalize_inquiry_payload(payload)
        flagged_demo = bool(is_demo or payload.get("example") is True)
        resolved_demo_label = (
            (demo_label or payload.get("note") or "DEMO: labeled demo data")
            if flagged_demo
            else None
        )
        # DO NOTHING: the same message can be imported twice at the same time.
        cur = conn.execute(
            """INSERT INTO inquiries (
                content_hash, source_type, source_name, source_location, is_demo, demo_label,
                sender, subject, body, company, crm_industry, crm_stage, received_at,
                payload_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(content_hash) DO NOTHING""",
            (
                digest,
                source_type,
                source_name,
                location,
                1 if flagged_demo else 0,
                resolved_demo_label,
                _flatten_text(email.get("sender", "")) or None,
                _flatten_text(email.get("subject", "")) or None,
                _flatten_text(email.get("body", "")) or None,
                _flatten_text(crm.get("company", "")) or None,
                _flatten_text(crm.get("industry", "")) or None,
                _flatten_text(crm.get("stage", "")) or None,
                _flatten_text(email.get("received_at", "")) or None,
                json.dumps(payload, ensure_ascii=False),
                _now(),
            ),
        )
        if cur.rowcount == 0:
            duplicates += 1
            continue
        inquiry_id = int(cur.lastrowid)
        _store_attachment_extractions(conn, inquiry_id, extractions)
        classify_and_store(conn, inquiry_id, engine)
        ids.append(inquiry_id)
        extracted.extend(
            {"inquiry_id": inquiry_id, **{k: r[k] for k in ("filename", "kind", "status", "error")}}
            for r in extractions
        )
        imported += 1
    conn.commit()
    config = get_taxonomy_config(conn)
    if config is not None and ids:
        apply_taxonomy(conn, config, ids)
    result: Dict[str, Any] = {
        "imported": imported,
        "duplicates_skipped": duplicates,
        "invalid": invalid,
        "ids": ids,
    }
    if extracted:
        result["attachment_extractions"] = extracted
    return result


def _store_attachment_extractions(
    conn: sqlite3.Connection, inquiry_id: int, extractions: Sequence[Dict[str, Any]]
) -> None:
    conn.executemany(
        "INSERT INTO attachment_extractions (inquiry_id, filename, kind, status, result_json, created_at) "
        "VALUES (?,?,?,?,?,?)",
        [
            (inquiry_id, r["filename"], r["kind"], r["status"], json.dumps(r, ensure_ascii=False), _now())
            for r in extractions
        ],
    )


def get_attachment_extractions(conn: sqlite3.Connection, inquiry_id: int) -> List[Dict[str, Any]]:
    return [
        json.loads(r["result_json"])
        for r in conn.execute(
            "SELECT result_json FROM attachment_extractions WHERE inquiry_id = ? ORDER BY id", (inquiry_id,)
        )
    ]


def import_file(
    conn: sqlite3.Connection,
    input_path: str | Path,
    *,
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    backend: str = "heuristic",
) -> Dict[str, Any]:
    path = Path(input_path)
    records = load_batch_records_with_locations(path, scenario="inquiry_classification")
    if not records:
        raise ValueError(
            f"{path}: no inquiry records found. Check that the file is not empty and, for CSV, "
            "has a header row plus at least one data row."
        )
    result = import_records(
        conn,
        [(r.payload, r.location) for r in records],
        source_type=path.suffix.lower().lstrip(".") or "file",
        source_name=path.name,
        is_demo=is_demo,
        demo_label=demo_label,
        backend=backend,
        attachments={i: r.attachments for i, r in enumerate(records) if r.attachments},
    )
    result["records_in_file"] = len(records)
    return result


def import_paste(
    conn: sqlite3.Connection,
    *,
    subject: str = "",
    body: str = "",
    sender: str = "",
    company: str = "",
    received_at: str = "",
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    source_name: str = "web_paste",
    backend: str = "heuristic",
) -> Dict[str, Any]:
    """Import a single pasted inquiry."""
    if not any(v.strip() for v in (subject, body, sender, company)):
        raise ValueError("Pasted inquiry is empty. Provide at least a subject, body, sender, or company.")
    email_obj: Dict[str, Any] = {}
    if sender.strip():
        email_obj["sender"] = sender.strip()
    if subject.strip():
        email_obj["subject"] = subject.strip()
    if body.strip():
        email_obj["body"] = body.strip()
    if received_at.strip():
        email_obj["received_at"] = received_at.strip()

    crm_obj: Dict[str, Any] = {}
    if company.strip():
        crm_obj["company"] = company.strip()

    payload: Dict[str, Any] = {}
    if email_obj:
        payload["email"] = email_obj
    if crm_obj:
        payload["crm"] = crm_obj

    return import_records(
        conn,
        [(payload, "pasted inquiry")],
        source_type="paste",
        source_name=source_name,
        is_demo=is_demo,
        demo_label=demo_label,
        backend=backend,
    )


def import_eml_bytes(
    conn: sqlite3.Connection,
    raw: bytes,
    *,
    source_name: str = "upload.eml",
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    backend: str = "heuristic",
) -> Dict[str, Any]:
    """Parse and import a single RFC 5322 .eml message, and read its supported attachments."""
    payload, parts = parse_eml_message(raw)
    return import_records(
        conn,
        [(payload, source_name)],
        source_type="eml",
        source_name=source_name,
        is_demo=is_demo,
        demo_label=demo_label,
        backend=backend,
        attachments={0: parts},
    )


def import_csv_text(
    conn: sqlite3.Connection,
    text: str,
    *,
    source_name: str = "upload.csv",
    is_demo: bool = False,
    demo_label: Optional[str] = None,
    backend: str = "heuristic",
) -> Dict[str, Any]:
    """Parse and import CSV inquiry text."""
    if not text or not text.strip():
        raise ValueError("CSV content is empty.")
    records = load_csv_text(text, source_name=source_name, scenario="inquiry_classification")
    if not records:
        raise ValueError(
            f"{source_name}: no inquiry records found. A CSV needs a header row plus at least one data row."
        )
    result = import_records(
        conn,
        [(r.payload, r.location) for r in records],
        source_type="csv",
        source_name=source_name,
        is_demo=is_demo,
        demo_label=demo_label,
        backend=backend,
    )
    result["records_in_file"] = len(records)
    return result


def _validate_corrections(corrections: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not corrections:
        return {}
    if not isinstance(corrections, dict):
        raise ValueError("corrections must be a JSON object.")
    cleaned: Dict[str, Any] = {}
    for field, value in corrections.items():
        if value is None or value == "":
            continue
        if field in CORRECTABLE_ENUM_FIELDS:
            allowed = CORRECTABLE_ENUM_FIELDS[field]
            if not isinstance(value, str) or value not in allowed:
                raise ValueError(
                    f"Invalid value {value!r} for '{field}'. Allowed: {', '.join(allowed)}"
                )
            cleaned[field] = value
        elif field in CORRECTABLE_INT_FIELDS:
            if isinstance(value, bool):
                raise ValueError(f"Field '{field}' must be an integer 1..5.")
            try:
                iv = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Field '{field}' must be an integer 1..5.") from exc
            if not (1 <= iv <= 5):
                raise ValueError(f"Field '{field}' must be between 1 and 5, got {iv}.")
            cleaned[field] = iv
        elif field in CORRECTABLE_BOOL_FIELDS:
            if isinstance(value, bool):
                cleaned[field] = value
            elif isinstance(value, str) and value.lower() in ("true", "yes", "1"):
                cleaned[field] = True
            elif isinstance(value, str) and value.lower() in ("false", "no", "0"):
                cleaned[field] = False
            else:
                raise ValueError(f"Field '{field}' must be a boolean.")
        else:
            raise ValueError(
                f"Unknown correction field {field!r}. Allowed: {', '.join(CORRECTABLE_FIELDS)}"
            )
    return cleaned


def add_review(
    conn: sqlite3.Connection,
    inquiry_id: int,
    *,
    status: str,
    corrections: Optional[Dict[str, Any]] = None,
    reviewer: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a human review or correction record without modifying original Jev predictions."""
    if not isinstance(status, str):
        raise ValueError("Review status must be a string.")
    if isinstance(inquiry_id, bool) or not isinstance(inquiry_id, int):
        raise ValueError("inquiry id must be an integer.")
    if reviewer is not None and not isinstance(reviewer, str):
        raise ValueError("Field 'reviewer' must be a string.")
    if note is not None and not isinstance(note, str):
        raise ValueError("Field 'note' must be a string.")
    if status not in REVIEW_STATUSES:
        raise ValueError(f"Invalid review status {status!r}. Allowed: {', '.join(REVIEW_STATUSES)}")
    if not conn.execute("SELECT 1 FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone() or is_deleted(conn, inquiry_id):
        raise KeyError(f"inquiry {inquiry_id} not found")

    cls_row = conn.execute(
        "SELECT id, decision_json FROM classifications "
        "WHERE inquiry_id = ? AND scenario = 'inquiry_classification' AND is_latest = 1",
        (inquiry_id,),
    ).fetchone()
    classification_id = int(cls_row["id"]) if cls_row else None
    original_decision = json.loads(cls_row["decision_json"]) if cls_row else {}

    prev_review = conn.execute(
        "SELECT effective_decision_json FROM reviews WHERE inquiry_id = ? ORDER BY id DESC LIMIT 1",
        (inquiry_id,),
    ).fetchone()
    base_decision = (
        json.loads(prev_review["effective_decision_json"]) if prev_review else dict(original_decision)
    )

    validated = _validate_corrections(corrections)
    changed: Dict[str, Any] = {}
    effective = dict(base_decision)
    for field, new_val in validated.items():
        if base_decision.get(field) != new_val:
            changed[field] = {"from": base_decision.get(field), "to": new_val}
            effective[field] = new_val

    clean_note = (note or "").strip() or None
    clean_reviewer = (reviewer or "").strip() or None

    if status in ("approved", "rejected") and changed:
        raise ValueError(
            f"Status '{status}' cannot change classification fields ({', '.join(sorted(changed))}). "
            "Use status 'corrected' to change fields, or resubmit without changing them."
        )
    if status == "corrected" and not changed and not clean_note:
        raise ValueError("Status 'corrected' requires at least one changed field or a review note.")

    created_at = _now()
    cur = conn.execute(
        """INSERT INTO reviews (
            inquiry_id, classification_id, reviewer, status,
            corrected_fields_json, effective_decision_json, note, created_at
        ) VALUES (?,?,?,?,?,?,?,?)""",
        (
            inquiry_id,
            classification_id,
            clean_reviewer,
            status,
            json.dumps(changed, ensure_ascii=False),
            json.dumps(effective, ensure_ascii=False),
            clean_note,
            created_at,
        ),
    )
    conn.commit()
    return {
        "id": int(cur.lastrowid),
        "inquiry_id": inquiry_id,
        "classification_id": classification_id,
        "reviewer": clean_reviewer,
        "status": status,
        "corrected_fields": changed,
        "effective_decision": effective,
        "note": clean_note,
        "created_at": created_at,
    }


_LIST_SELECT = """
SELECT i.id, i.is_demo, i.demo_label, i.subject, i.sender, i.company, i.received_at, i.source_type,
       c.inquiry_type, c.customer_type, c.industry, c.product_category, c.buying_stage,
       c.purchase_intent_score, c.urgency_score, c.is_spam, c.probabilities_available,
       c.triage_inquiry_type, c.triage_next_branch, c.triage_priority, c.backend, c.version,
       c.envelope_json,
       COALESCE(r.status, 'unreviewed') AS review_status,
       (SELECT COUNT(*) FROM reviews rc WHERE rc.inquiry_id = i.id) AS review_count,
       r.effective_decision_json AS review_effective_json
FROM inquiries i
LEFT JOIN classifications c
  ON c.inquiry_id = i.id AND c.scenario = 'inquiry_classification' AND c.is_latest = 1
LEFT JOIN reviews r
  ON r.id = (SELECT MAX(r2.id) FROM reviews r2 WHERE r2.inquiry_id = i.id)
"""


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_inquiries(
    conn: sqlite3.Connection,
    *,
    q: Optional[str] = None,
    filters: Optional[Dict[str, str]] = None,
    is_spam: Optional[bool] = None,
    is_demo: Optional[bool] = None,
    review_status: Optional[str] = None,
    min_intent: Optional[int] = None,
    min_urgency: Optional[int] = None,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    where: List[str] = [_active("i")]
    params: List[Any] = []
    if q and q.strip():
        like = f"%{_escape_like(q.strip())}%"
        where.append(
            "(i.subject LIKE ? ESCAPE '\\' OR i.body LIKE ? ESCAPE '\\' OR i.company LIKE ? ESCAPE '\\' "
            "OR i.sender LIKE ? ESCAPE '\\' OR i.payload_json LIKE ? ESCAPE '\\')"
        )
        params.extend([like] * 5)
    for field, value in (filters or {}).items():
        if field not in FILTER_FIELDS:
            raise ValueError(f"Unknown filter '{field}'. Allowed: {', '.join(FILTER_FIELDS)}")
        if value:
            where.append(f"c.{field} = ?")
            params.append(value)
    if is_spam is not None:
        where.append("c.is_spam = ?")
        params.append(1 if is_spam else 0)
    if is_demo is not None:
        where.append("i.is_demo = ?")
        params.append(1 if is_demo else 0)
    if review_status is not None:
        if review_status not in REVIEW_FILTER_STATUSES:
            raise ValueError(
                f"Unknown review_status '{review_status}'. Allowed: {', '.join(REVIEW_FILTER_STATUSES)}"
            )
        where.append("COALESCE(r.status, 'unreviewed') = ?")
        params.append(review_status)
    if min_intent is not None:
        where.append("c.purchase_intent_score >= ?")
        params.append(int(min_intent))
    if min_urgency is not None:
        where.append("c.urgency_score >= ?")
        params.append(int(min_urgency))
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    order = {
        "id": "i.id ASC",
        "newest": "i.id DESC",
        "intent": "c.purchase_intent_score DESC, i.id ASC",
        "urgency": "c.urgency_score DESC, i.id ASC",
    }.get(sort)
    if order is None:
        raise ValueError("Unknown sort. Use id, newest, intent, or urgency.")
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM inquiries i "
        "LEFT JOIN classifications c "
        "  ON c.inquiry_id = i.id AND c.scenario = 'inquiry_classification' AND c.is_latest = 1 "
        "LEFT JOIN reviews r "
        "  ON r.id = (SELECT MAX(r2.id) FROM reviews r2 WHERE r2.inquiry_id = i.id)"
        + where_sql,
        params,
    ).fetchone()["n"]
    rows = conn.execute(
        _LIST_SELECT + where_sql + f" ORDER BY {order} LIMIT ? OFFSET ?", params + [limit, offset]
    ).fetchall()
    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        raw_env = d.pop("envelope_json", None)
        eff_raw = d.pop("review_effective_json", None)
        env = json.loads(raw_env) if raw_env else {}
        d["confidence"] = env.get("confidence")
        d["confidence_is_default"] = not bool(d.get("probabilities_available"))
        if eff_raw:
            eff = json.loads(eff_raw)
            d["effective_inquiry_type"] = eff.get("inquiry_type", d["inquiry_type"])
        else:
            d["effective_inquiry_type"] = d["inquiry_type"]
        items.append(d)
    return {"total": total, "limit": limit, "offset": offset, "items": items}


def get_inquiry(conn: sqlite3.Connection, inquiry_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone()
    if row is None or is_deleted(conn, inquiry_id):
        return None
    item = dict(row)
    item["edit_history"] = get_inquiry_edits(conn, inquiry_id)
    item["attachment_extractions"] = get_attachment_extractions(conn, inquiry_id)
    item["is_demo"] = bool(item["is_demo"])
    item["payload"] = json.loads(item.pop("payload_json"))
    history = conn.execute(
        "SELECT id, scenario, version, is_latest, envelope_json FROM classifications "
        "WHERE inquiry_id = ? ORDER BY scenario, version",
        (inquiry_id,),
    ).fetchall()
    item["classifications"] = [
        {
            "id": h["id"],
            "scenario": h["scenario"],
            "version": h["version"],
            "is_latest": bool(h["is_latest"]),
            "original_output": json.loads(h["envelope_json"]),
        }
        for h in history
    ]
    rev_rows = conn.execute(
        "SELECT id, inquiry_id, classification_id, reviewer, status, "
        "corrected_fields_json, effective_decision_json, note, created_at "
        "FROM reviews WHERE inquiry_id = ? ORDER BY id ASC",
        (inquiry_id,),
    ).fetchall()
    reviews = [
        {
            "id": rv["id"],
            "inquiry_id": rv["inquiry_id"],
            "classification_id": rv["classification_id"],
            "reviewer": rv["reviewer"],
            "status": rv["status"],
            "corrected_fields": json.loads(rv["corrected_fields_json"]),
            "effective_decision": json.loads(rv["effective_decision_json"]),
            "note": rv["note"],
            "created_at": rv["created_at"],
        }
        for rv in rev_rows
    ]
    item["reviews"] = reviews
    item["taxonomy"] = get_taxonomy_assignments(conn, inquiry_id)
    item["review_status"] = reviews[-1]["status"] if reviews else "unreviewed"

    latest_cls = next(
        (c for c in item["classifications"] if c["scenario"] == "inquiry_classification" and c["is_latest"]),
        None,
    )
    if reviews:
        item["effective_classification"] = {
            "source": "human_reviewed",
            "review_id": reviews[-1]["id"],
            "decision": reviews[-1]["effective_decision"],
        }
    elif latest_cls is not None:
        item["effective_classification"] = {
            "source": "ai_original",
            "review_id": None,
            "decision": latest_cls["original_output"]["decision"],
        }
    else:
        item["effective_classification"] = None
    return item


def summary(conn: sqlite3.Connection) -> Dict[str, Any]:
    total = conn.execute(f"SELECT COUNT(*) AS n FROM inquiries i WHERE {_active()}").fetchone()["n"]
    demo = conn.execute(f"SELECT COUNT(*) AS n FROM inquiries i WHERE is_demo = 1 AND {_active()}").fetchone()["n"]
    by_type = {
        r["inquiry_type"]: r["n"]
        for r in conn.execute(
            "SELECT inquiry_type, COUNT(*) AS n FROM classifications "
            f"WHERE scenario = 'inquiry_classification' AND is_latest = 1 "
            f"AND inquiry_id NOT IN (SELECT inquiry_id FROM inquiry_deletions) GROUP BY inquiry_type ORDER BY n DESC"
        )
    }
    by_review = {
        r["review_status"]: r["n"]
        for r in conn.execute(
            "SELECT COALESCE(r.status, 'unreviewed') AS review_status, COUNT(*) AS n "
            "FROM inquiries i "
            "LEFT JOIN reviews r ON r.id = (SELECT MAX(r2.id) FROM reviews r2 WHERE r2.inquiry_id = i.id) "
            f"WHERE {_active()} "
            "GROUP BY COALESCE(r.status, 'unreviewed')"
        )
    }
    reviewed = sum(v for k, v in by_review.items() if k != "unreviewed")
    return {
        "total": total,
        "demo": demo,
        "reviewed": reviewed,
        "by_inquiry_type": by_type,
        "by_review_status": by_review,
    }


# ---------------------------------------------------------------------------
# Configurable taxonomy (extra category values and custom fields)
# ---------------------------------------------------------------------------

def get_taxonomy_config(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT config_json FROM taxonomy_config WHERE id = 1").fetchone()
    return json.loads(row["config_json"]) if row else None


def _latest_classification_decision(conn: sqlite3.Connection, inquiry_id: int) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT decision_json FROM classifications "
        "WHERE inquiry_id = ? AND scenario = 'inquiry_classification' AND is_latest = 1",
        (inquiry_id,),
    ).fetchone()
    return json.loads(row["decision_json"]) if row else {}


def apply_taxonomy(
    conn: sqlite3.Connection, config: Dict[str, Any], inquiry_ids: Optional[List[int]] = None
) -> int:
    """Store config and (re)assign configured values. Human-set taxonomy values are kept."""
    from .taxonomy import assign_taxonomy, validate_taxonomy_config

    config = validate_taxonomy_config(config)
    conn.execute(
        "INSERT INTO taxonomy_config (id, config_json, updated_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET config_json = excluded.config_json, updated_at = excluded.updated_at",
        (json.dumps(config, ensure_ascii=False), _now()),
    )
    if inquiry_ids is None:
        rows = conn.execute("SELECT id, payload_json FROM inquiries WHERE id NOT IN (SELECT inquiry_id FROM inquiry_deletions) ORDER BY id").fetchall()
    else:
        rows = [
            conn.execute("SELECT id, payload_json FROM inquiries WHERE id = ?", (i,)).fetchone()
            for i in inquiry_ids
        ]
        rows = [r for r in rows if r is not None]
    configured_fields = set(config.get("extra_categories", {})) | {
        f["name"] for f in config.get("custom_fields", [])
    }
    count = 0
    for row in rows:
        inquiry_id = int(row["id"])
        assigned = assign_taxonomy(
            json.loads(row["payload_json"]), config, _latest_classification_decision(conn, inquiry_id)
        )
        existing = {
            r["field"]: r["source"]
            for r in conn.execute(
                "SELECT field, source FROM taxonomy_assignments WHERE inquiry_id = ?", (inquiry_id,)
            )
        }
        for field in existing:
            if field not in configured_fields:
                conn.execute(
                    "DELETE FROM taxonomy_assignments WHERE inquiry_id = ? AND field = ?", (inquiry_id, field)
                )
        for field, info in assigned.items():
            if existing.get(field) == "human_review":
                continue
            conn.execute(
                "INSERT INTO taxonomy_assignments (inquiry_id, field, value, source, updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(inquiry_id, field) DO UPDATE SET value = excluded.value, "
                "source = excluded.source, updated_at = excluded.updated_at",
                (inquiry_id, field, info["value"], info["source"], _now()),
            )
        count += 1
    conn.commit()
    return count


def get_taxonomy_assignments(conn: sqlite3.Connection, inquiry_id: int) -> Dict[str, Dict[str, Any]]:
    return {
        r["field"]: {"value": r["value"], "source": r["source"], "updated_at": r["updated_at"]}
        for r in conn.execute(
            "SELECT field, value, source, updated_at FROM taxonomy_assignments WHERE inquiry_id = ? ORDER BY field",
            (inquiry_id,),
        )
    }


def set_taxonomy_values(
    conn: sqlite3.Connection, inquiry_id: int, values: Dict[str, Any]
) -> Dict[str, Dict[str, Any]]:
    """Human sets configured category/custom field values for one inquiry."""
    from .taxonomy import CATEGORY_DIMENSIONS, allowed_values, custom_field_map

    if not isinstance(values, dict):
        raise ValueError("Taxonomy values must be an object of field: value.")
    config = get_taxonomy_config(conn)
    if config is None:
        raise ValueError("No taxonomy config is stored. Load one with 'inquiries taxonomy --config <file>'.")
    if not conn.execute("SELECT 1 FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone() or is_deleted(conn, inquiry_id):
        raise KeyError(f"inquiry {inquiry_id} not found")
    custom = custom_field_map(config)
    extra_dims = set(config.get("extra_categories", {}))
    cleaned: Dict[str, Optional[str]] = {}
    for field, value in values.items():
        if field in extra_dims:
            allowed = allowed_values(config, field)
        elif field in custom:
            spec = custom[field]
            allowed = tuple(spec["values"]) if spec["type"] == "enum" else None
        else:
            known = sorted(extra_dims | set(custom))
            raise ValueError(
                f"Unknown taxonomy field {field!r}. Configured fields: {', '.join(known) or '(none)'}"
            )
        if value is None or (isinstance(value, str) and not value.strip()):
            cleaned[field] = None
            continue
        if not isinstance(value, str):
            raise ValueError(f"Taxonomy field '{field}' must be a string.")
        value = value.strip()
        if allowed is not None and value not in allowed:
            raise ValueError(f"Invalid value {value!r} for taxonomy field '{field}'. Allowed: {', '.join(allowed)}")
        if allowed is None and len(value) > 2000:
            raise ValueError(f"Taxonomy field '{field}' text is longer than 2000 characters.")
        cleaned[field] = value
    for field, value in cleaned.items():
        conn.execute(
            "INSERT INTO taxonomy_assignments (inquiry_id, field, value, source, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(inquiry_id, field) DO UPDATE SET value = excluded.value, "
            "source = excluded.source, updated_at = excluded.updated_at",
            (inquiry_id, field, value, "human_review", _now()),
        )
    conn.commit()
    return get_taxonomy_assignments(conn, inquiry_id)


# ---------------------------------------------------------------------------
# MCP maintenance: edit stored inquiry fields (audited) and remove inquiries
# ---------------------------------------------------------------------------

# Stored inquiry columns a caller may edit, mapped to where the same value lives in payload_json.
EDITABLE_INQUIRY_FIELDS: Dict[str, Optional[Tuple[str, str]]] = {
    "subject": ("email", "subject"),
    "body": ("email", "body"),
    "sender": ("email", "sender"),
    "received_at": ("email", "received_at"),
    "company": ("crm", "company"),
    "crm_industry": ("crm", "industry"),
    "crm_stage": ("crm", "stage"),
    "demo_label": None,
}
_EDIT_TEXT_LIMIT = 100_000


def is_deleted(conn: sqlite3.Connection, inquiry_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM inquiry_deletions WHERE inquiry_id = ?", (inquiry_id,)
    ).fetchone() is not None


def _active(alias: str = "i") -> str:
    return f"{alias}.id NOT IN (SELECT inquiry_id FROM inquiry_deletions)"


def get_inquiry_edits(conn: sqlite3.Connection, inquiry_id: int) -> List[Dict[str, Any]]:
    return [
        {
            "id": r["id"],
            "inquiry_id": r["inquiry_id"],
            "editor": r["editor"],
            "changes": json.loads(r["changes_json"]),
            "created_at": r["created_at"],
        }
        for r in conn.execute(
            "SELECT id, inquiry_id, editor, changes_json, created_at FROM inquiry_edits "
            "WHERE inquiry_id = ? ORDER BY id", (inquiry_id,)
        )
    ]


def update_inquiry(
    conn: sqlite3.Connection,
    inquiry_id: int,
    fields: Dict[str, Any],
    *,
    editor: Optional[str] = None,
) -> Dict[str, Any]:
    """Edit stored inquiry text/metadata fields and append an audit row. Never touches
    classifications or reviews."""
    if isinstance(inquiry_id, bool) or not isinstance(inquiry_id, int):
        raise ValueError("inquiry id must be an integer.")
    if not isinstance(fields, dict) or not fields:
        raise ValueError("'fields' must be a non-empty object of field: value.")
    if editor is not None and not isinstance(editor, str):
        raise ValueError("Field 'editor' must be a string.")
    unknown = [f for f in fields if f not in EDITABLE_INQUIRY_FIELDS]
    if unknown:
        raise ValueError(
            f"Field(s) not editable: {', '.join(sorted(map(str, unknown)))}. "
            f"Editable: {', '.join(EDITABLE_INQUIRY_FIELDS)}. Classification labels are corrected "
            "with a review (status 'corrected'), not by editing."
        )
    cleaned: Dict[str, Optional[str]] = {}
    for field, value in fields.items():
        if value is None:
            cleaned[field] = None
            continue
        if not isinstance(value, str):
            raise ValueError(f"Field '{field}' must be a string or null.")
        if len(value) > _EDIT_TEXT_LIMIT:
            raise ValueError(f"Field '{field}' is longer than {_EDIT_TEXT_LIMIT} characters.")
        cleaned[field] = value.strip() or None
    row = conn.execute("SELECT * FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone()
    if row is None or is_deleted(conn, inquiry_id):
        raise KeyError(f"inquiry {inquiry_id} not found")
    if "demo_label" in cleaned and not row["is_demo"]:
        raise ValueError("Field 'demo_label' can only be set on demo records (is_demo = true).")

    payload = json.loads(row["payload_json"])
    changes: Dict[str, Dict[str, Any]] = {}
    for field, new_val in cleaned.items():
        old_val = row[field]
        if old_val != new_val:
            changes[field] = {"from": old_val, "to": new_val}
    if not changes:
        return {"inquiry_id": inquiry_id, "changed": False, "changes": {}, "edit_id": None}

    new_payload = json.loads(row["payload_json"])
    for field in changes:
        loc = EDITABLE_INQUIRY_FIELDS[field]
        if loc is None:
            continue
        section, key = loc
        value = cleaned[field]
        if isinstance(new_payload.get(section), dict) or section not in new_payload:
            if key in new_payload and not isinstance(new_payload.get(section), dict):
                pass
            target = new_payload.setdefault(section, {})
            if isinstance(target, dict):
                if value is None:
                    target.pop(key, None)
                else:
                    target[key] = value
        if key in new_payload and not isinstance(new_payload.get(key), (dict, list)):
            if value is None:
                new_payload.pop(key, None)
            else:
                new_payload[key] = value
    try:
        validate_input("inquiry_classification", new_payload)
    except JevValidationError as exc:
        raise ValueError(f"Edited inquiry would be invalid: {exc}") from exc
    digest = _content_hash(new_payload)
    other = conn.execute(
        "SELECT id FROM inquiries WHERE content_hash = ? AND id <> ?", (digest, inquiry_id)
    ).fetchone()
    if other is not None:
        raise ValueError(
            f"Edited content is identical to stored inquiry {int(other['id'])}; refusing to create a duplicate."
        )
    del payload

    sets = [f"{f} = ?" for f in changes] + ["payload_json = ?", "content_hash = ?"]
    params: List[Any] = [cleaned[f] for f in changes] + [json.dumps(new_payload, ensure_ascii=False), digest]
    conn.execute(f"UPDATE inquiries SET {', '.join(sets)} WHERE id = ?", params + [inquiry_id])
    created_at = _now()
    cur = conn.execute(
        "INSERT INTO inquiry_edits (inquiry_id, editor, changes_json, created_at) VALUES (?,?,?,?)",
        (inquiry_id, (editor or "").strip() or None, json.dumps(changes, ensure_ascii=False), created_at),
    )
    conn.commit()
    return {
        "inquiry_id": inquiry_id,
        "changed": True,
        "changes": changes,
        "edit_id": int(cur.lastrowid),
        "edited_at": created_at,
    }


def delete_inquiry(
    conn: sqlite3.Connection,
    inquiry_id: int,
    *,
    deleted_by: Optional[str] = None,
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Remove an inquiry from the active store: scrub its stored text and mark it deleted.

    The inquiry row itself is kept as a tombstone because classifications and reviews reference
    it with foreign keys and are append-only. Those rows, and their hash-chain links, are kept.
    """
    if isinstance(inquiry_id, bool) or not isinstance(inquiry_id, int):
        raise ValueError("inquiry id must be an integer.")
    for name, value in (("deleted_by", deleted_by), ("reason", reason)):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Field '{name}' must be a string.")
    row = conn.execute("SELECT id FROM inquiries WHERE id = ?", (inquiry_id,)).fetchone()
    if row is None or is_deleted(conn, inquiry_id):
        raise KeyError(f"inquiry {inquiry_id} not found")
    n_reviews = conn.execute("SELECT COUNT(*) FROM reviews WHERE inquiry_id = ?", (inquiry_id,)).fetchone()[0]
    n_cls = conn.execute("SELECT COUNT(*) FROM classifications WHERE inquiry_id = ?", (inquiry_id,)).fetchone()[0]
    conn.execute(
        "UPDATE inquiries SET sender = NULL, subject = NULL, body = NULL, company = NULL, "
        "crm_industry = NULL, crm_stage = NULL, received_at = NULL, source_location = NULL, "
        "demo_label = NULL, payload_json = '{}' WHERE id = ?",
        (inquiry_id,),
    )
    conn.execute("DELETE FROM taxonomy_assignments WHERE inquiry_id = ?", (inquiry_id,))
    conn.execute("DELETE FROM attachment_extractions WHERE inquiry_id = ?", (inquiry_id,))
    # Earlier edit-audit rows hold the old and new text; scrub those values but keep the event.
    for e in conn.execute("SELECT id, changes_json FROM inquiry_edits WHERE inquiry_id = ?", (inquiry_id,)).fetchall():
        scrubbed = {f: {"from": "[deleted]", "to": "[deleted]"} for f in json.loads(e["changes_json"])}
        conn.execute(
            "UPDATE inquiry_edits SET changes_json = ? WHERE id = ?",
            (json.dumps(scrubbed, ensure_ascii=False), e["id"]),
        )
    deleted_at = _now()
    conn.execute(
        "INSERT INTO inquiry_deletions (inquiry_id, deleted_at, deleted_by, reason, reviews_retained, "
        "classifications_retained) VALUES (?,?,?,?,?,?)",
        (inquiry_id, deleted_at, (deleted_by or "").strip() or None, (reason or "").strip() or None,
         int(n_reviews), int(n_cls)),
    )
    conn.commit()
    return {
        "inquiry_id": inquiry_id,
        "deleted": True,
        "deleted_at": deleted_at,
        "reviews_retained": int(n_reviews),
        "classifications_retained": int(n_cls),
    }
