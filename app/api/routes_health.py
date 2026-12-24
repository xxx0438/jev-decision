"""系统健康检查：GET /api/v1/health。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import text

from app import __version__
from app.api.deps import ensure_db_initialized
from app.config import Settings, get_settings

router = APIRouter(tags=["system"])


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    stage: str
    app_env: str
    database: str
    decision_engine_mode: str
    hubspot_sync_mode: str
    has_typesafe_key: bool
    has_hubspot_token: bool
    warnings: list[str]


@router.get("/health", response_model=HealthResponse)
def health(request: Request, settings: Settings = Depends(get_settings)) -> HealthResponse:
    """返回服务状态、数据库连通性与当前运行模式。绝不返回任何密钥。"""
    db_status = "error"
    try:
        ensure_db_initialized(request.app)
        engine = request.app.state.db_engine
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception:
        db_status = "error"

    return HealthResponse(
        status="ok" if db_status == "ok" else "degraded",
        app="inquiry-intelligence",
        version=__version__,
        stage="stage-6",
        app_env=settings.app_env,
        database=db_status,
        decision_engine_mode=settings.effective_decision_engine_mode,
        hubspot_sync_mode=settings.effective_hubspot_sync_mode,
        has_typesafe_key=settings.has_typesafe_key,
        has_hubspot_token=settings.has_hubspot_token,
        warnings=settings.degradation_warnings(),
    )
