"""应用配置（Pydantic Settings）。

- 所有配置只从环境变量或项目根目录的 `.env` 读取，代码里不写任何真实密钥。
- 密钥字段使用 ``SecretStr``，即使对象被打印或写进日志，也只会显示 ``**********``。
- 没有密钥时自动使用 Mock 模式；如果配置要求真实模式但缺少密钥，启动时降级为 Mock，
  并记录警告，绝不假装已经连接了真实服务。
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DecisionEngineMode = Literal["mock", "local_jev", "typesafe_jev"]
HubSpotSyncMode = Literal["mock", "live"]

logger = logging.getLogger("inquiry_intelligence.config")


def _secret_present(value: SecretStr | None) -> bool:
    return value is not None and bool(value.get_secret_value().strip())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 应用基础配置
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    log_level: str = "INFO"
    app_secret_key: SecretStr = SecretStr("change-me-to-a-random-local-secret")

    # 数据库（Stage 1 才启用）
    database_url: str = "sqlite:///./data/inquiry_intelligence.db"

    # 决策引擎
    decision_engine_mode: DecisionEngineMode = "mock"
    local_jev_path: str = str(PROJECT_ROOT)
    typesafe_api_key: SecretStr | None = None
    typesafe_model_name: str = "typesafe:jev-latest"
    decision_timeout_seconds: float = Field(default=30, gt=0)

    # HubSpot 同步
    hubspot_sync_mode: HubSpotSyncMode = "mock"
    hubspot_api_base_url: str = "https://api.hubapi.com"
    hubspot_access_token: SecretStr | None = None
    hubspot_max_retries: int = Field(default=3, ge=0)
    hubspot_timeout_seconds: float = Field(default=20, gt=0)

    # 上传与批量限制
    max_upload_size_mb: int = Field(default=10, gt=0)
    csv_max_rows_per_import: int = Field(default=1000, gt=0)

    # 附件内容提取（本机受限进程；与 jev 命令行和 MCP 使用同名环境变量）
    jev_attachment_extraction: bool = True
    jev_attachment_ocr: bool = False

    @field_validator("decision_engine_mode", "hubspot_sync_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_level(cls, value: object) -> object:
        if isinstance(value, str):
            level = value.strip().upper()
            return level if level in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} else "INFO"
        return value

    # ---- 派生状态（只返回布尔值或模式名，绝不返回密钥内容）----
    @property
    def has_typesafe_key(self) -> bool:
        return _secret_present(self.typesafe_api_key)

    @property
    def has_hubspot_token(self) -> bool:
        return _secret_present(self.hubspot_access_token)

    @property
    def effective_decision_engine_mode(self) -> DecisionEngineMode:
        if self.decision_engine_mode == "typesafe_jev" and not self.has_typesafe_key:
            return "mock"
        return self.decision_engine_mode

    @property
    def effective_hubspot_sync_mode(self) -> HubSpotSyncMode:
        if self.hubspot_sync_mode == "live" and not self.has_hubspot_token:
            return "mock"
        return self.hubspot_sync_mode

    def degradation_warnings(self) -> list[str]:
        warnings: list[str] = []
        if self.decision_engine_mode != self.effective_decision_engine_mode:
            warnings.append(
                "DECISION_ENGINE_MODE=typesafe_jev but TYPESAFE_API_KEY is missing; "
                "falling back to mock decision engine."
            )
        if self.hubspot_sync_mode != self.effective_hubspot_sync_mode:
            warnings.append(
                "HUBSPOT_SYNC_MODE=live but HUBSPOT_ACCESS_TOKEN is missing; "
                "falling back to mock HubSpot sync."
            )
        return warnings

    def secret_values(self) -> list[str]:
        """已配置的敏感值，仅供日志脱敏过滤器使用，不要输出到任何地方。"""
        values = []
        for secret in (self.typesafe_api_key, self.hubspot_access_token, self.app_secret_key):
            if _secret_present(secret):
                raw = secret.get_secret_value().strip()
                if len(raw) >= 6 and raw != "change-me-to-a-random-local-secret":
                    values.append(raw)
        return values

    def public_summary(self) -> dict[str, object]:
        """可以安全写进日志或接口响应的配置摘要（不含密钥）。"""
        return {
            "app_env": self.app_env,
            "log_level": self.log_level,
            "decision_engine_mode": self.effective_decision_engine_mode,
            "requested_decision_engine_mode": self.decision_engine_mode,
            "hubspot_sync_mode": self.effective_hubspot_sync_mode,
            "requested_hubspot_sync_mode": self.hubspot_sync_mode,
            "has_typesafe_key": self.has_typesafe_key,
            "has_hubspot_token": self.has_hubspot_token,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
