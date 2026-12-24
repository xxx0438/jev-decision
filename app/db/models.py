"""Inquiry Intelligence 数据表模型（Stage 1）。

按 /workspace/inquiry-intelligence/docs/02-database-schema.md 落地 8 张表：

核心表（6）：``companies``、``contacts``、``inquiries``、``classifications``、
``review_history``、``hubspot_sync_logs``。
配置表（2）：``taxonomy_categories``、``app_settings``。

- ``classifications`` 只追加：每次 AI 分类新增一个版本，旧版本只允许把 ``is_latest`` 从 1 改为 0。
  数据库触发器阻止改写或替换已有预测（见 ``APPEND_ONLY_TRIGGERS``）。
- 人工复核单独写入 ``review_history``，不修改 ``classifications``。
- 时间统一按 UTC ISO-8601 存储。

这些表建在 Inquiry Intelligence 自己的 SQLite 文件里（默认 ``data/inquiry_intelligence.db``，
由 ``DATABASE_URL`` 配置），不写入现有 InquiryOS 库 ``data/inquiryos.db``。原因见
``docs/STAGE1_DATABASE.md``。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UTCDateTime, utcnow


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow)


class Company(TimestampMixin, Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    domain: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    industry: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    country: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    hubspot_company_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    contacts: Mapped[list["Contact"]] = relationship(back_populates="company", passive_deletes=True)

    __table_args__ = (
        Index("ix_companies_domain", "domain", unique=True),
        Index("ix_companies_hubspot_id", "hubspot_company_id", unique=True),
        Index("ix_companies_name", "name"),
    )


class Contact(TimestampMixin, Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), nullable=True
    )
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    job_title: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    is_free_email: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    hubspot_contact_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    company: Mapped[Optional[Company]] = relationship(back_populates="contacts")

    __table_args__ = (
        Index("ix_contacts_email", "email", unique=True),
        Index("ix_contacts_company_id", "company_id"),
        Index("ix_contacts_hubspot_id", "hubspot_contact_id", unique=True),
    )


class Inquiry(TimestampMixin, Base):
    __tablename__ = "inquiries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contact_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), nullable=True
    )
    company_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), nullable=True
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    message_id: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sender_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sender_email: Mapped[str] = mapped_column(String(320), nullable=False)
    sender_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    parsed_company_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    parsed_phone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    raw_content: Mapped[str] = mapped_column(Text, nullable=False)
    attachments_meta: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    processing_status: Mapped[str] = mapped_column(String(32), nullable=False, default="ingested", server_default="ingested")
    review_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_review", server_default="pending_review"
    )
    sync_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_synced", server_default="not_synced")
    current_lead_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    current_priority: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    classifications: Mapped[list["Classification"]] = relationship(
        back_populates="inquiry", passive_deletes=True, order_by="Classification.version"
    )
    reviews: Mapped[list["ReviewHistory"]] = relationship(back_populates="inquiry", passive_deletes=True)

    __table_args__ = (
        # message_id 可为空；SQLite 的 UNIQUE 允许多个 NULL，另加部分唯一索引与方案中的名字一致。
        Index("uq_inquiries_message_id", "message_id", unique=True, sqlite_where=text("message_id IS NOT NULL")),
        Index("uq_inquiries_content_hash", "content_hash", unique=True),
        Index("ix_inquiries_review_sync", "review_status", "sync_status", text("current_lead_score DESC")),
        Index("ix_inquiries_received_at", "received_at"),
        Index("ix_inquiries_contact_id", "contact_id"),
        Index("ix_inquiries_company_id", "company_id"),
        CheckConstraint(
            "source_type IN ('manual_text', 'eml_upload', 'csv_import')", name="source_type"
        ),
        CheckConstraint(
            "processing_status IN ('ingested', 'classified', 'failed')", name="processing_status"
        ),
        CheckConstraint(
            "review_status IN ('pending_review', 'approved', 'rejected')", name="review_status"
        ),
        CheckConstraint(
            "sync_status IN ('not_synced', 'syncing', 'synced', 'failed')", name="sync_status"
        ),
        CheckConstraint(
            "current_priority IS NULL OR current_priority IN ('urgent', 'high', 'medium', 'low')",
            name="current_priority",
        ),
        CheckConstraint(
            "current_lead_score IS NULL OR (current_lead_score >= 0 AND current_lead_score <= 100)",
            name="current_lead_score",
        ),
    )


class Classification(Base):
    """AI 预测历史：只追加，永不覆盖。"""

    __tablename__ = "classifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inquiry_id: Mapped[int] = mapped_column(ForeignKey("inquiries.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    is_latest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("1"))
    engine_name: Mapped[str] = mapped_column(String(64), nullable=False)
    model_version: Mapped[str] = mapped_column(String(128), nullable=False)
    inquiry_intent: Mapped[str] = mapped_column(String(64), nullable=False)
    customer_type: Mapped[str] = mapped_column(String(64), nullable=False)
    industry: Mapped[str] = mapped_column(String(100), nullable=False)
    product_category: Mapped[str] = mapped_column(String(100), nullable=False)
    buying_stage: Mapped[str] = mapped_column(String(64), nullable=False)
    urgency: Mapped[str] = mapped_column(String(32), nullable=False)
    is_icp: Mapped[str] = mapped_column(String(16), nullable=False)
    worth_follow_up: Mapped[bool] = mapped_column(Boolean, nullable=False)
    overall_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    field_confidences: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    reason_codes: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    ai_lead_score: Mapped[int] = mapped_column(Integer, nullable=False)
    ai_priority: Mapped[str] = mapped_column(String(16), nullable=False)
    score_breakdown: Mapped[Any] = mapped_column(JSON, nullable=False, default=dict)
    raw_engine_output: Mapped[Any] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    inquiry: Mapped[Inquiry] = relationship(back_populates="classifications")

    __table_args__ = (
        UniqueConstraint("inquiry_id", "version", name="uq_classifications_inquiry_version"),
        Index("ix_classifications_latest", "inquiry_id", "is_latest"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("is_icp IN ('yes', 'no', 'unknown')", name="is_icp"),
        CheckConstraint("ai_lead_score >= 0 AND ai_lead_score <= 100", name="ai_lead_score"),
    )


class ReviewHistory(Base):
    """人工复核与纠偏记录，与 AI 预测分开存储。"""

    __tablename__ = "review_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inquiry_id: Mapped[int] = mapped_column(ForeignKey("inquiries.id", ondelete="CASCADE"), nullable=False)
    classification_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("classifications.id", ondelete="SET NULL"), nullable=True
    )
    reviewer_name: Mapped[str] = mapped_column(String(100), nullable=False, default="founder", server_default="founder")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    overridden_fields: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, server_default=text("'{}'")
    )
    previous_values: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict, server_default=text("'{}'")
    )
    final_values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    recalculated_lead_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    recalculated_priority: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    inquiry: Mapped[Inquiry] = relationship(back_populates="reviews")

    __table_args__ = (
        Index("ix_review_history_inquiry_created", "inquiry_id", text("created_at DESC")),
        Index("ix_review_history_classification_id", "classification_id"),
        CheckConstraint(
            "action IN ('override_only', 'approve', 'reject', 'reopen')", name="action"
        ),
    )


class HubSpotSyncLog(Base):
    __tablename__ = "hubspot_sync_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inquiry_id: Mapped[int] = mapped_column(ForeignKey("inquiries.id", ondelete="CASCADE"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    sync_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    is_dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    hubspot_company_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    hubspot_contact_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    association_created: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    request_payload_sanitized: Mapped[Any] = mapped_column(JSON, nullable=False, default=dict)
    response_summary: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)

    __table_args__ = (
        Index("uq_hubspot_sync_logs_idempotency_key", "idempotency_key", unique=True),
        Index("ix_sync_logs_inquiry_started", "inquiry_id", text("started_at DESC")),
        Index("ix_sync_logs_status", "status"),
        CheckConstraint("sync_mode IN ('mock', 'live')", name="sync_mode"),
        CheckConstraint("status IN ('success', 'failed', 'dry_run_ok')", name="status"),
    )


class TaxonomyCategory(TimestampMixin, Base):
    """可配置的行业 / 产品类目。种子只在首次缺失时插入，之后可编辑、停用。"""

    __tablename__ = "taxonomy_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_type: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("1"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))

    __table_args__ = (
        UniqueConstraint("category_type", "code", name="uq_taxonomy_type_code"),
        CheckConstraint("category_type IN ('industry', 'product_category')", name="category_type"),
    )


class AppSetting(Base):
    """非敏感运行时业务配置。严禁存放任何 API Key 或密码。"""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow)


class ReviewUndo(Base):
    """人工标注界面「撤销」的结构化记录。

    一行表示 review_history 中的 undo_review_id（撤销时追加的 reopen 记录）作废了
    同一询盘的 target_review_id（被撤销的那一次标注）。撤销与普通「重新打开」的区别
    只看这张表，不解析备注文本；普通 reopen 不会写入这张表。
    """

    __tablename__ = "review_undos"

    undo_review_id: Mapped[int] = mapped_column(
        ForeignKey("review_history.id", ondelete="CASCADE"), primary_key=True
    )
    inquiry_id: Mapped[int] = mapped_column(ForeignKey("inquiries.id", ondelete="CASCADE"), nullable=False)
    target_review_id: Mapped[int] = mapped_column(
        ForeignKey("review_history.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("target_review_id", name="uq_review_undos_target"),
        Index("ix_review_undos_inquiry_id", "inquiry_id"),
    )


# ---------------------------------------------------------------------------
# 追加保护触发器（SQLite）
# ---------------------------------------------------------------------------
# classifications：只允许在追加新版本时把旧版本的 is_latest 由 1 改为 0；其余列不可改。
# 删除询盘时的外键级联删除属于方案设计的一部分，因此不阻止 DELETE。
# review_history：记录本身不可改写；只允许外键动作把 classification_id 置空
# （对应分类被删除时 ON DELETE SET NULL）。

_CLASSIFICATION_IMMUTABLE_COLUMNS = (
    "id", "inquiry_id", "version", "engine_name", "model_version", "inquiry_intent",
    "customer_type", "industry", "product_category", "buying_stage", "urgency", "is_icp",
    "worth_follow_up", "overall_confidence", "field_confidences", "reason_codes",
    "ai_lead_score", "ai_priority", "score_breakdown", "raw_engine_output", "created_at",
)

_REVIEW_IMMUTABLE_COLUMNS = (
    "id", "inquiry_id", "reviewer_name", "action", "overridden_fields", "previous_values",
    "final_values", "recalculated_lead_score", "recalculated_priority", "comment", "created_at",
)


def _unchanged(columns: tuple[str, ...]) -> str:
    return "\n      AND ".join(f"NEW.{c} IS OLD.{c}" for c in columns)


APPEND_ONLY_TRIGGERS: tuple[str, ...] = (
    f"""
CREATE TRIGGER IF NOT EXISTS classifications_append_only_update
BEFORE UPDATE ON classifications
WHEN NOT (((OLD.is_latest = 1 AND NEW.is_latest = 0) OR (OLD.is_latest = 0 AND NEW.is_latest = 0))
      AND {_unchanged(_CLASSIFICATION_IMMUTABLE_COLUMNS)})
BEGIN
    SELECT RAISE(ABORT, 'classifications are append-only: only superseding an older version (is_latest 1 -> 0) is allowed');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS classifications_no_replace_insert
BEFORE INSERT ON classifications
WHEN (NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM classifications WHERE id = NEW.id))
  OR EXISTS (SELECT 1 FROM classifications WHERE inquiry_id = NEW.inquiry_id AND version = NEW.version)
BEGIN
    SELECT RAISE(ABORT, 'classifications are append-only: INSERT OR REPLACE would rewrite an existing classification');
END
""",
    f"""
CREATE TRIGGER IF NOT EXISTS review_history_append_only_update
BEFORE UPDATE ON review_history
WHEN NOT ((NEW.classification_id IS NULL OR NEW.classification_id IS OLD.classification_id)
      AND {_unchanged(_REVIEW_IMMUTABLE_COLUMNS)})
BEGIN
    SELECT RAISE(ABORT, 'review_history is append-only: UPDATE is not allowed');
END
""",
    """
CREATE TRIGGER IF NOT EXISTS review_history_no_replace_insert
BEFORE INSERT ON review_history
WHEN NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM review_history WHERE id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'review_history is append-only: INSERT OR REPLACE would rewrite an existing review');
END
""",
)

EXPECTED_TABLES = (
    "companies",
    "contacts",
    "inquiries",
    "classifications",
    "review_history",
    "hubspot_sync_logs",
    "taxonomy_categories",
    "app_settings",
)
