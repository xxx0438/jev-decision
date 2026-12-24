"""FastAPI 依赖：数据库会话与运行时配置。"""

from __future__ import annotations

from typing import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.session import create_db_engine, init_database, make_session_factory


def ensure_db_initialized(app) -> None:
    """若 lifespan 尚未初始化数据库（例如直接调用依赖时），则惰性初始化。"""
    if getattr(app.state, "session_factory", None) is None:
        settings = get_settings()
        engine = create_db_engine(settings.database_url)
        init_database(engine, seed=True)
        app.state.db_engine = engine
        app.state.session_factory = make_session_factory(engine)


def get_db(request: Request) -> Iterator[Session]:
    ensure_db_initialized(request.app)
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


def get_app_settings() -> Settings:
    return get_settings()
