"""系统健康检查：GET /api/v1/health。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app import __version__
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
def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """返回服务状态与当前运行模式。只返回模式名和“是否配置了密钥”的布尔值，绝不返回密钥。"""
    return HealthResponse(
        status="ok",
        app="inquiry-intelligence",
        version=__version__,
        stage="stage-0",
        app_env=settings.app_env,
        # Stage 1 才建立数据库；此处如实说明尚未接入，而不是假装已连通。
        database="not_configured",
        decision_engine_mode=settings.effective_decision_engine_mode,
        hubspot_sync_mode=settings.effective_hubspot_sync_mode,
        has_typesafe_key=settings.has_typesafe_key,
        has_hubspot_token=settings.has_hubspot_token,
        warnings=settings.degradation_warnings(),
    )
