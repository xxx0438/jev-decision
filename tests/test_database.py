"""Inquiry Intelligence Stage 1：数据库模型、约束、追加保护与类目种子测试。

所有测试都使用临时数据库，不接触 data/inquiryos.db 或 data/inquiry_intelligence.db。
"""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
import unittest
from pathlib import Path

if importlib.util.find_spec("pytest") is None or importlib.util.find_spec("sqlalchemy") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 或 SQLAlchemy 未安装：请在 .venv 中运行 pytest")

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.db.models import (
    EXPECTED_TABLES,
    AppSetting,
    Classification,
    Company,
    Contact,
    HubSpotSyncLog,
    Inquiry,
    ReviewHistory,
    TaxonomyCategory,
)
from app.db.seed import DEFAULT_SCORING_WEIGHTS, SEED_INDUSTRIES, SEED_PRODUCT_CATEGORIES, main as seed_main, seed_defaults
from app.db.session import DatabaseConfigError, create_db_engine, init_database, resolve_database_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INQUIRYOS_DB = PROJECT_ROOT / "data" / "inquiryos.db"


@pytest.fixture()
def engine(tmp_path):
    eng = create_db_engine(f"sqlite:///{tmp_path / 'ii.db'}")
    init_database(eng, seed=True)
    yield eng
    eng.dispose()


def _inquiry(n: int = 1, **overrides) -> Inquiry:
    data = dict(
        source_type="manual_text",
        message_id=f"msg-{n}@example.com",
        content_hash=hashlib.sha256(f"inquiry-{n}".encode()).hexdigest(),
        sender_email=f"buyer{n}@acme-cnc.de",
        sender_domain="acme-cnc.de",
        subject=f"RFQ {n}",
        body_text="Please quote 500 pcs aluminum housing.",
        raw_content="From: buyer\nSubject: RFQ",
    )
    data.update(overrides)
    return Inquiry(**data)


def _classification(inquiry_id: int, version: int = 1, **overrides) -> Classification:
    data = dict(
        inquiry_id=inquiry_id,
        version=version,
        is_latest=True,
        engine_name="mock",
        model_version="mock-0",
        inquiry_intent="rfq",
        customer_type="manufacturer",
        industry="automotive",
        product_category="precision_cnc_machining",
        buying_stage="requesting_quotation",
        urgency="medium",
        is_icp="yes",
        worth_follow_up=True,
        overall_confidence=0.8,
        field_confidences={"industry": 0.8},
        reason_codes=["rfq_keyword"],
        ai_lead_score=70,
        ai_priority="high",
        score_breakdown={"intent": 30},
        raw_engine_output={"mock": True},
    )
    data.update(overrides)
    return Classification(**data)


def _add_inquiry(engine, n=1, **overrides) -> int:
    with Session(engine) as s, s.begin():
        inq = _inquiry(n, **overrides)
        s.add(inq)
        s.flush()
        return inq.id


# ---------------------------------------------------------------- 表结构与 PRAGMA

def test_all_eight_tables_created(engine):
    names = set(inspect(engine).get_table_names())
    assert set(EXPECTED_TABLES) <= names
    assert len(EXPECTED_TABLES) == 8


def test_sqlite_wal_foreign_keys_and_recursive_triggers(engine):
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
        assert conn.exec_driver_sql("PRAGMA recursive_triggers").scalar() == 1


def test_planned_columns_exist(engine):
    insp = inspect(engine)
    expected = {
        "inquiries": {"message_id", "content_hash", "raw_content", "contact_id", "company_id", "review_status", "sync_status"},
        "classifications": {"version", "is_latest", "engine_name", "model_version", "raw_engine_output", "score_breakdown"},
        "review_history": {"classification_id", "overridden_fields", "previous_values", "final_values", "action"},
        "hubspot_sync_logs": {"idempotency_key", "request_payload_sanitized", "is_dry_run"},
        "taxonomy_categories": {"category_type", "code", "label", "is_active", "sort_order"},
        "app_settings": {"key", "value", "updated_at"},
    }
    for table, cols in expected.items():
        have = {c["name"] for c in insp.get_columns(table)}
        assert cols <= have, (table, cols - have)


def test_init_is_idempotent_and_keeps_data(engine):
    inq_id = _add_inquiry(engine)
    result = init_database(engine, seed=True)
    assert result["created_tables"] == []
    assert result["seed"] == {"categories_inserted": 0, "settings_inserted": 0}
    with Session(engine) as s:
        assert s.get(Inquiry, inq_id) is not None


def test_timestamps_stored_as_utc_iso(engine):
    inq_id = _add_inquiry(engine)
    with engine.connect() as conn:
        raw = conn.execute(text("SELECT created_at FROM inquiries WHERE id=:i"), {"i": inq_id}).scalar()
    assert raw.endswith("+00:00")
    with Session(engine) as s:
        assert s.get(Inquiry, inq_id).created_at.utcoffset().total_seconds() == 0


# ---------------------------------------------------------------- 外键与级联

def test_foreign_key_rejects_orphan_classification(engine):
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(_classification(9999))


def test_delete_inquiry_cascades_children(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        c = _classification(inq_id)
        s.add(c)
        s.flush()
        s.add(ReviewHistory(inquiry_id=inq_id, classification_id=c.id, action="approve", final_values={"industry": "automotive"}))
        s.add(HubSpotSyncLog(inquiry_id=inq_id, idempotency_key="hs-1", sync_mode="mock", status="dry_run_ok",
                             is_dry_run=True, request_payload_sanitized={}))
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM inquiries WHERE id=:i"), {"i": inq_id})
    with engine.connect() as conn:
        for table in ("classifications", "review_history", "hubspot_sync_logs"):
            assert conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar() == 0, table
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []


def test_delete_company_sets_contact_and_inquiry_null(engine):
    with Session(engine) as s, s.begin():
        co = Company(name="Acme CNC", domain="acme-cnc.de")
        s.add(co)
        s.flush()
        ct = Contact(company_id=co.id, email="buyer@acme-cnc.de")
        s.add(ct)
        s.flush()
        inq = _inquiry(1, company_id=co.id, contact_id=ct.id)
        s.add(inq)
        s.flush()
        co_id, ct_id, inq_id = co.id, ct.id, inq.id
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM companies WHERE id=:i"), {"i": co_id})
    with Session(engine) as s:
        assert s.get(Contact, ct_id).company_id is None
        assert s.get(Inquiry, inq_id).company_id is None
        assert s.get(Inquiry, inq_id).contact_id == ct_id


def test_delete_contact_sets_inquiry_contact_null(engine):
    with Session(engine) as s, s.begin():
        ct = Contact(email="x@example.org")
        s.add(ct)
        s.flush()
        inq = _inquiry(1, contact_id=ct.id)
        s.add(inq)
        s.flush()
        ct_id, inq_id = ct.id, inq.id
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM contacts WHERE id=:i"), {"i": ct_id})
    with Session(engine) as s:
        assert s.get(Inquiry, inq_id).contact_id is None


def test_delete_classification_sets_review_classification_null(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        c = _classification(inq_id)
        s.add(c)
        s.flush()
        r = ReviewHistory(inquiry_id=inq_id, classification_id=c.id, action="override_only", final_values={})
        s.add(r)
        s.flush()
        c_id, r_id = c.id, r.id
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM classifications WHERE id=:i"), {"i": c_id})
    with Session(engine) as s:
        review = s.get(ReviewHistory, r_id)
        assert review is not None
        assert review.classification_id is None
        assert review.action == "override_only"


# ---------------------------------------------------------------- 去重唯一约束

def test_duplicate_content_hash_rejected(engine):
    h = hashlib.sha256(b"same").hexdigest()
    _add_inquiry(engine, 1, content_hash=h, message_id=None)
    with pytest.raises(IntegrityError):
        _add_inquiry(engine, 2, content_hash=h, message_id=None)


def test_duplicate_message_id_rejected(engine):
    _add_inquiry(engine, 1, message_id="<dup@example.com>")
    with pytest.raises(IntegrityError):
        _add_inquiry(engine, 2, message_id="<dup@example.com>")


def test_multiple_null_message_ids_allowed(engine):
    _add_inquiry(engine, 1, message_id=None)
    _add_inquiry(engine, 2, message_id=None)
    with Session(engine) as s:
        assert len(s.execute(select(Inquiry)).scalars().all()) == 2


def test_contact_email_and_company_domain_unique(engine):
    with Session(engine) as s, s.begin():
        s.add(Contact(email="a@example.com"))
        s.add(Company(name="A", domain="example.com"))
        s.add(Company(name="No domain 1", domain=None))
        s.add(Company(name="No domain 2", domain=None))
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(Contact(email="a@example.com"))
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(Company(name="B", domain="example.com"))


def test_sync_log_idempotency_key_unique(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        s.add(HubSpotSyncLog(inquiry_id=inq_id, idempotency_key="k", sync_mode="mock", status="success",
                             request_payload_sanitized={}))
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(HubSpotSyncLog(inquiry_id=inq_id, idempotency_key="k", sync_mode="mock", status="success",
                                 request_payload_sanitized={}))


def test_status_check_constraints(engine):
    with pytest.raises(IntegrityError):
        _add_inquiry(engine, 1, review_status="maybe")
    with pytest.raises(IntegrityError):
        _add_inquiry(engine, 2, source_type="gmail")


# ---------------------------------------------------------------- classifications 追加版本

def test_classification_versions_append_and_unique(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        s.add(_classification(inq_id, 1))
    with Session(engine) as s, s.begin():
        old = s.execute(select(Classification).where(Classification.inquiry_id == inq_id, Classification.is_latest.is_(True))).scalar_one()
        old.is_latest = False
        s.add(_classification(inq_id, 2, industry="electronics"))
    with Session(engine) as s:
        rows = s.execute(select(Classification).where(Classification.inquiry_id == inq_id).order_by(Classification.version)).scalars().all()
        assert [(r.version, r.is_latest, r.industry) for r in rows] == [(1, False, "automotive"), (2, True, "electronics")]
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(_classification(inq_id, 2))


def test_classification_prediction_cannot_be_rewritten(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        s.add(_classification(inq_id, 1))
    for sql in (
        "UPDATE classifications SET industry='electronics'",
        "UPDATE classifications SET ai_lead_score=1",
        "UPDATE classifications SET is_latest=0, urgency='high'",
        "UPDATE classifications SET version=5",
    ):
        with pytest.raises((OperationalError, IntegrityError)) as exc:
            with engine.begin() as conn:
                conn.execute(text(sql))
        assert "append-only" in str(exc.value)
    with engine.connect() as conn:
        row = conn.execute(text("SELECT industry, ai_lead_score, is_latest, version FROM classifications")).one()
    assert tuple(row) == ("automotive", 70, 1, 1)


def test_classification_is_latest_cannot_be_flipped_back(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        s.add(_classification(inq_id, 1, is_latest=False))
    with pytest.raises((OperationalError, IntegrityError)):
        with engine.begin() as conn:
            conn.execute(text("UPDATE classifications SET is_latest=1"))


def test_classification_insert_or_replace_blocked(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        c = _classification(inq_id, 1)
        s.add(c)
        s.flush()
        c_id = c.id
    raw = sqlite3.connect(engine.url.database)
    try:
        cols = "id, inquiry_id, version, is_latest, engine_name, model_version, inquiry_intent, customer_type, industry, product_category, buying_stage, urgency, is_icp, worth_follow_up, overall_confidence, field_confidences, reason_codes, ai_lead_score, ai_priority, score_breakdown, raw_engine_output, created_at"
        with pytest.raises(sqlite3.DatabaseError) as exc:
            raw.execute(
                f"INSERT OR REPLACE INTO classifications ({cols}) SELECT ?, inquiry_id, version, is_latest, engine_name, model_version, inquiry_intent, customer_type, 'electronics', product_category, buying_stage, urgency, is_icp, worth_follow_up, overall_confidence, field_confidences, reason_codes, ai_lead_score, ai_priority, score_breakdown, raw_engine_output, created_at FROM classifications WHERE id=?",
                (c_id, c_id),
            )
        assert "append-only" in str(exc.value)
        with pytest.raises(sqlite3.DatabaseError):
            raw.execute(
                f"INSERT OR REPLACE INTO classifications ({cols}) SELECT NULL, inquiry_id, version, is_latest, engine_name, model_version, inquiry_intent, customer_type, 'electronics', product_category, buying_stage, urgency, is_icp, worth_follow_up, overall_confidence, field_confidences, reason_codes, ai_lead_score, ai_priority, score_breakdown, raw_engine_output, created_at FROM classifications WHERE id=?",
                (c_id,),
            )
        assert raw.execute("SELECT industry FROM classifications").fetchone()[0] == "automotive"
    finally:
        raw.close()


# ---------------------------------------------------------------- review_history 独立性

def _classification_snapshot(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT * FROM classifications ORDER BY id")).fetchall()


def test_review_history_does_not_change_classifications(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        c = _classification(inq_id, 1)
        s.add(c)
        s.flush()
        c_id = c.id
    before = _classification_snapshot(engine)
    with Session(engine) as s, s.begin():
        s.add(ReviewHistory(
            inquiry_id=inq_id, classification_id=c_id, reviewer_name="connie", action="override_only",
            overridden_fields={"industry": "electronics"}, previous_values={"industry": "automotive"},
            final_values={"industry": "electronics"}, comment="人工修正",
        ))
        s.add(ReviewHistory(inquiry_id=inq_id, classification_id=c_id, action="approve", final_values={"industry": "electronics"}))
    assert _classification_snapshot(engine) == before
    with Session(engine) as s:
        reviews = s.execute(select(ReviewHistory).order_by(ReviewHistory.id)).scalars().all()
        assert [r.action for r in reviews] == ["override_only", "approve"]
        assert reviews[0].overridden_fields == {"industry": "electronics"}
        assert reviews[0].previous_values == {"industry": "automotive"}
        assert s.get(Classification, c_id).industry == "automotive"


def test_review_history_rows_cannot_be_rewritten(engine):
    inq_id = _add_inquiry(engine)
    with Session(engine) as s, s.begin():
        r = ReviewHistory(inquiry_id=inq_id, action="reject", final_values={}, comment="orig")
        s.add(r)
    with pytest.raises((OperationalError, IntegrityError)) as exc:
        with engine.begin() as conn:
            conn.execute(text("UPDATE review_history SET comment='changed'"))
    assert "append-only" in str(exc.value)


def test_review_history_requires_existing_inquiry(engine):
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(ReviewHistory(inquiry_id=4242, action="approve", final_values={}))


# ---------------------------------------------------------------- 种子类目

def test_seed_categories_loaded(engine):
    with Session(engine) as s:
        rows = s.execute(select(TaxonomyCategory)).scalars().all()
        industries = {r.code for r in rows if r.category_type == "industry"}
        products = {r.code for r in rows if r.category_type == "product_category"}
    assert industries == {c for c, _, _ in SEED_INDUSTRIES}
    assert products == {c for c, _, _ in SEED_PRODUCT_CATEGORIES}
    assert {"automotive", "heavy_equipment", "other", "unknown"} <= industries
    assert {"precision_cnc_machining", "sheet_metal_fabrication", "injection_molding", "spare_parts"} <= products


def test_seed_does_not_overwrite_user_edits(engine):
    with Session(engine) as s, s.begin():
        row = s.execute(select(TaxonomyCategory).where(TaxonomyCategory.code == "automotive")).scalar_one()
        row.label = "汽车（已改名）"
        row.is_active = False
        s.delete(s.execute(select(TaxonomyCategory).where(TaxonomyCategory.code == "aerospace")).scalar_one())
        s.add(TaxonomyCategory(category_type="industry", code="plastics", label="塑料"))
        setting = s.get(AppSetting, "scoring_weights_json")
        setting.value = {"intent": 40}
    result = seed_defaults(engine)
    assert result["categories_inserted"] == 1  # 只补回被删除的 aerospace
    with Session(engine) as s:
        row = s.execute(select(TaxonomyCategory).where(TaxonomyCategory.code == "automotive")).scalar_one()
        assert row.label == "汽车（已改名）"
        assert row.is_active is False
        assert s.execute(select(TaxonomyCategory).where(TaxonomyCategory.code == "plastics")).scalar_one()
        assert s.get(AppSetting, "scoring_weights_json").value == {"intent": 40}


def test_default_scoring_weights_stored_not_computed(engine):
    with Session(engine) as s:
        assert s.get(AppSetting, "scoring_weights_json").value == DEFAULT_SCORING_WEIGHTS
    assert sum(DEFAULT_SCORING_WEIGHTS.values()) == 100


def test_taxonomy_type_code_unique_and_type_checked(engine):
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(TaxonomyCategory(category_type="industry", code="automotive", label="dup"))
    with pytest.raises(IntegrityError):
        with Session(engine) as s, s.begin():
            s.add(TaxonomyCategory(category_type="region", code="eu", label="EU"))
    # 同一 code 可以分别作为行业和产品类目存在
    with Session(engine) as s, s.begin():
        s.add(TaxonomyCategory(category_type="industry", code="spare_parts", label="备件行业"))


# ---------------------------------------------------------------- 与现有 InquiryOS 库隔离

def test_refuses_inquiryos_database():
    for url in (f"sqlite:///{INQUIRYOS_DB}", "sqlite:///./data/inquiryos.db", "sqlite:///data/../data/inquiryos.db"):
        with pytest.raises(DatabaseConfigError):
            resolve_database_url(url)


def test_default_database_is_separate_from_inquiryos():
    resolved = resolve_database_url(None)
    assert resolved.endswith("/data/inquiry_intelligence.db")


def test_existing_inquiryos_schema_is_not_modified_if_pointed_by_copy(tmp_path):
    """即使把 InquiryOS 库复制到别处并指向它，结构检查也会停止，且不修改该文件。"""
    target = tmp_path / "legacy.db"
    src = sqlite3.connect(target)
    src.executescript(
        "CREATE TABLE inquiries (id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL);"
        "CREATE TABLE classifications (id INTEGER PRIMARY KEY, inquiry_id INTEGER, scenario TEXT);"
        "INSERT INTO inquiries VALUES (1, 'abc', '{}');"
    )
    src.commit()
    src.close()
    before = target.read_bytes()
    eng = create_db_engine(f"sqlite:///{target}")
    try:
        with pytest.raises(DatabaseConfigError):
            init_database(eng, seed=True)
    finally:
        eng.dispose()
    con = sqlite3.connect(target)
    try:
        assert con.execute("SELECT COUNT(*) FROM inquiries").fetchone()[0] == 1
        cols = {r[1] for r in con.execute("PRAGMA table_info(inquiries)")}
        assert cols == {"id", "content_hash", "payload_json"}
    finally:
        con.close()
    assert target.read_bytes() == before  # 文件逐字节未变


def test_seed_cli_creates_database(tmp_path, capsys):
    db = tmp_path / "cli.db"
    assert seed_main(["--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert '"ok": true' in out
    assert seed_main(["--db", str(db)]) == 0  # 第二次幂等
    con = sqlite3.connect(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM taxonomy_categories").fetchone()[0] == len(SEED_INDUSTRIES) + len(SEED_PRODUCT_CATEGORIES)
    finally:
        con.close()
    assert seed_main(["--db", str(INQUIRYOS_DB)]) == 2
