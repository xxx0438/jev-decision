"""决策引擎工厂：按有效配置模式返回对应适配器。"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.services.decision.base import DecisionEngine
from app.services.decision.local_jev_adapter import LocalJevV01Adapter
from app.services.decision.mock_engine import MockDecisionEngine
from app.services.decision.typesafe_adapter import TypeSafeJevAdapter, TypeSafeRunner


def get_decision_engine(
    settings: Settings | None = None,
    *,
    typesafe_runner: TypeSafeRunner | None = None,
) -> DecisionEngine:
    cfg = settings or get_settings()
    mode = cfg.effective_decision_engine_mode
    if mode == "local_jev":
        return LocalJevV01Adapter()
    if mode == "typesafe_jev":
        api_key = cfg.typesafe_api_key.get_secret_value() if cfg.typesafe_api_key else None
        return TypeSafeJevAdapter(
            api_key=api_key,
            model_name=cfg.typesafe_model_name,
            timeout_seconds=cfg.decision_timeout_seconds,
            runner=typesafe_runner,
        )
    return MockDecisionEngine()
