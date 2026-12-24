"""数据库引擎与会话（Stage 1）。

- 默认数据库：``DATABASE_URL``，Stage 0 默认 ``sqlite:///./data/inquiry_intelligence.db``。
  相对路径按项目根目录 ``/workspace/jev-decision`` 解析，不依赖当前工作目录。
- 每个 SQLite 连接自动执行 ``PRAGMA foreign_keys = ON``、``PRAGMA recursive_triggers = ON``，
  文件数据库开启 ``PRAGMA journal_mode = WAL``。
- 安全保护：拒绝把 Inquiry Intelligence 表建到现有 InquiryOS 库 ``data/inquiryos.db``
  （两者都有 ``inquiries`` / ``classifications`` 表，但结构不同）。
- ``init_database()`` 只做 ``CREATE TABLE IF NOT EXISTS`` 式的增量建表，不删除、不改写已有表。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import PROJECT_ROOT, get_settings
from app.db import models  # noqa: F401  确保模型注册到 Base.metadata
from app.db.base import Base
from app.db.models import APPEND_ONLY_TRIGGERS

logger = logging.getLogger("inquiry_intelligence.db")

INQUIRYOS_DB_PATH = (PROJECT_ROOT / "data" / "inquiryos.db").resolve()


class DatabaseConfigError(ValueError):
    """数据库地址不安全或不受支持。"""


def resolve_database_url(url: str | None = None) -> str:
    """返回规范化后的数据库 URL；相对 SQLite 路径按项目根目录解析。"""
    raw = url or get_settings().database_url
    parsed = make_url(raw)
    if not parsed.drivername.startswith("sqlite"):
        raise DatabaseConfigError("Stage 1 只支持 SQLite 数据库地址（sqlite:///...）。")
    db = parsed.database
    if db and db != ":memory:" and not db.startswith("file:"):
        path = Path(db)
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        parsed = parsed.set(database=str(path))
    _guard_not_inquiryos(parsed.database)
    return parsed.render_as_string(hide_password=False)


def _sqlite_file(database: str | None) -> Path | None:
    if not database or database == ":memory:":
        return None
    if database.startswith("file:"):
        database = database[len("file:"):].split("?", 1)[0]
    return Path(database)


def _guard_not_inquiryos(database: str | None) -> None:
    path = _sqlite_file(database)
    if path is None:
        return
    resolved = path.resolve()
    same = resolved == INQUIRYOS_DB_PATH
    if not same and resolved.exists() and INQUIRYOS_DB_PATH.exists():
        try:
            same = os.path.samefile(resolved, INQUIRYOS_DB_PATH)
        except OSError:
            same = False
    if same:
        raise DatabaseConfigError(
            "拒绝使用 data/inquiryos.db：这是现有 InquiryOS 询盘库，表结构与 Inquiry Intelligence 不同。"
            "请使用 DATABASE_URL 指向 data/inquiry_intelligence.db。"
        )


def _is_memory(engine_url) -> bool:
    db = engine_url.database
    return not db or db == ":memory:" or (db.startswith("file:") and "mode=memory" in db)


def create_db_engine(url: str | None = None, *, echo: bool = False) -> Engine:
    """创建 SQLAlchemy 引擎，并为 SQLite 连接设置外键、递归触发器和 WAL。"""
    resolved = resolve_database_url(url)
    parsed = make_url(resolved)
    kwargs: dict = {"echo": echo, "future": True}
    if _is_memory(parsed):
        # 内存库每个连接都是独立数据库，必须共用同一个连接。
        kwargs.update(poolclass=StaticPool, connect_args={"check_same_thread": False})
    else:
        file_path = _sqlite_file(parsed.database)
        if file_path is not None:
            file_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(resolved, **kwargs)

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - exercised via tests
        if not isinstance(dbapi_connection, sqlite3.Connection):
            return
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA recursive_triggers = ON")
            cursor.execute("PRAGMA busy_timeout = 5000")
            if not _is_memory(parsed):
                cursor.execute("PRAGMA journal_mode = WAL")
        finally:
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def init_database(engine: Engine, *, seed: bool = True) -> dict:
    """增量创建缺失的表、索引和追加保护触发器，并（默认）加载类目种子。

    已存在的表不会被删除或重建；如果已有同名表缺少方案要求的列，则报错并停止，
    不会自动迁移。
    """
    _verify_columns_readonly(engine)
    before = set(inspect(engine).get_table_names())
    # 先检查已有同名表的结构，避免在不兼容的数据库里新建任何表。
    _verify_columns(engine)
    Base.metadata.create_all(engine, checkfirst=True)
    with engine.begin() as conn:
        for ddl in APPEND_ONLY_TRIGGERS:
            conn.execute(text(ddl))
    after = set(inspect(engine).get_table_names())
    result: dict = {"created_tables": sorted(after - before), "tables": sorted(after)}
    if seed:
        from app.db.seed import seed_defaults

        result["seed"] = seed_defaults(engine)
    return result


def _verify_columns(engine: Engine) -> None:
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    problems = []
    for table in Base.metadata.sorted_tables:
        if table.name not in existing:
            continue
        have = {c["name"] for c in inspector.get_columns(table.name)}
        missing = [c.name for c in table.columns if c.name not in have]
        if missing:
            problems.append(f"{table.name}: missing columns {missing}")
    if problems:
        raise DatabaseConfigError(
            "数据库中已有同名表，但结构与 Inquiry Intelligence 方案不一致，已停止且未做任何修改："
            + "; ".join(problems)
        )


def _verify_columns_readonly(engine: Engine) -> None:
    """在任何写入之前，用只读连接检查已有同名表。

    连接时会设置 ``journal_mode = WAL``，这会改写 SQLite 文件头；如果目标其实是别的应用的数据库，
    必须在第一次连接之前就拒绝，保证该文件逐字节不变。
    """
    path = _sqlite_file(engine.url.database)
    if path is None or not path.exists() or path.stat().st_size == 0:
        return
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        problems = []
        for table in Base.metadata.sorted_tables:
            if table.name not in tables:
                continue
            have = {r[1] for r in conn.execute(f'PRAGMA table_info("{table.name}")')}
            missing = [c.name for c in table.columns if c.name not in have]
            if missing:
                problems.append(f"{table.name}: missing columns {missing}")
    finally:
        conn.close()
    if problems:
        raise DatabaseConfigError(
            "数据库中已有同名表，但结构与 Inquiry Intelligence 方案不一致，已停止且未做任何修改："
            + "; ".join(problems)
        )


def get_session(engine: Engine) -> Iterator[Session]:
    """会话生成器（后续阶段的 FastAPI 依赖可直接使用）。"""
    factory = make_session_factory(engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()
