"""Stage 0 测试：健康检查、默认 Mock 模式、缺失密钥不崩溃、日志脱敏、环境变量加载。

注意：本文件使用 pytest 风格。现有 Jev 测试用 `python3 -m unittest discover -s tests` 运行，
该命令会导入 tests/ 下所有 test_*.py；为避免系统 Python 没有安装 pytest 时导入失败，
这里在缺少 pytest 时跳过本模块（pytest 运行时不受影响）。
"""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ENV_KEYS = [
    "APP_ENV", "APP_HOST", "APP_PORT", "LOG_LEVEL", "APP_SECRET_KEY", "DATABASE_URL",
    "DECISION_ENGINE_MODE", "LOCAL_JEV_PATH", "TYPESAFE_API_KEY", "TYPESAFE_MODEL_NAME",
    "DECISION_TIMEOUT_SECONDS", "HUBSPOT_SYNC_MODE", "HUBSPOT_API_BASE_URL",
    "HUBSPOT_ACCESS_TOKEN", "HUBSPOT_MAX_RETRIES", "HUBSPOT_TIMEOUT_SECONDS",
    "MAX_UPLOAD_SIZE_MB", "CSV_MAX_ROWS_PER_IMPORT",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """每个测试都从“没有任何相关环境变量、也不读取项目 .env”的干净状态开始。"""
    from app import config

    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(config.Settings.model_config, "env_file", None)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def make_client() -> TestClient:
    from app.main import create_app

    return TestClient(create_app())


# ---------- 健康检查 ----------

def test_health_returns_200_and_expected_fields():
    with make_client() as client:
        resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["decision_engine_mode"] == "mock"
    assert data["hubspot_sync_mode"] == "mock"
    assert data["database"] == "not_configured"
    assert "X-Request-ID" in resp.headers


def test_unknown_api_path_returns_404():
    with make_client() as client:
        assert client.get("/api/v1/does-not-exist").status_code == 404


# ---------- 默认 Mock 模式 / 缺失密钥 ----------

def test_default_mock_mode_without_credentials():
    from app.config import Settings

    s = Settings()
    assert s.decision_engine_mode == "mock"
    assert s.hubspot_sync_mode == "mock"
    assert s.effective_decision_engine_mode == "mock"
    assert s.effective_hubspot_sync_mode == "mock"
    assert s.has_typesafe_key is False
    assert s.has_hubspot_token is False
    assert s.degradation_warnings() == []


def test_missing_keys_do_not_crash_and_fall_back_to_mock(monkeypatch):
    monkeypatch.setenv("DECISION_ENGINE_MODE", "typesafe_jev")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "live")
    with make_client() as client:
        resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["decision_engine_mode"] == "mock"
    assert data["hubspot_sync_mode"] == "mock"
    assert len(data["warnings"]) == 2


def test_blank_keys_count_as_missing(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("DECISION_ENGINE_MODE", "typesafe_jev")
    monkeypatch.setenv("TYPESAFE_API_KEY", "   ")
    s = Settings()
    assert s.has_typesafe_key is False
    assert s.effective_decision_engine_mode == "mock"


def test_real_modes_kept_when_credentials_present(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("DECISION_ENGINE_MODE", "typesafe_jev")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-fake-key-for-test-123")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "live")
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "pat-na1-fake-token-for-test")
    s = Settings()
    assert s.effective_decision_engine_mode == "typesafe_jev"
    assert s.effective_hubspot_sync_mode == "live"
    # SecretStr：打印对象时不显示原文
    assert "ts-fake-key-for-test-123" not in repr(s)
    assert "pat-na1-fake-token-for-test" not in str(s)


def test_app_starts_in_subprocess_without_any_credentials():
    env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    code = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app) as c:\n"
        "    r = c.get('/api/v1/health')\n"
        "    print(r.status_code, r.json()['decision_engine_mode'], r.json()['hubspot_sync_mode'])\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=PROJECT_ROOT, env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "200 mock mock" in proc.stdout


# ---------- 环境变量加载 ----------

def test_settings_load_from_environment(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("APP_PORT", "8123")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "LOCAL_JEV")
    monkeypatch.setenv("HUBSPOT_MAX_RETRIES", "5")
    monkeypatch.setenv("MAX_UPLOAD_SIZE_MB", "25")
    s = Settings()
    assert s.app_env == "testing"
    assert s.app_port == 8123
    assert s.log_level == "DEBUG"
    assert s.decision_engine_mode == "local_jev"
    assert s.hubspot_max_retries == 5
    assert s.max_upload_size_mb == 25


def test_settings_load_from_env_file(monkeypatch, tmp_path):
    from app.config import Settings

    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_ENV=from-file\nDECISION_ENGINE_MODE=local_jev\nCSV_MAX_ROWS_PER_IMPORT=42\n",
        encoding="utf-8",
    )
    s = Settings(_env_file=env_file)
    assert s.app_env == "from-file"
    assert s.decision_engine_mode == "local_jev"
    assert s.csv_max_rows_per_import == 42


def test_env_var_overrides_env_file(monkeypatch, tmp_path):
    from app.config import Settings

    env_file = tmp_path / ".env"
    env_file.write_text("APP_PORT=8001\n", encoding="utf-8")
    monkeypatch.setenv("APP_PORT", "9002")
    assert Settings(_env_file=env_file).app_port == 9002


def test_env_example_exists_and_has_no_secrets():
    text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip()
    assert values["TYPESAFE_API_KEY"] == ""
    assert values["HUBSPOT_ACCESS_TOKEN"] == ""
    assert values["DECISION_ENGINE_MODE"] == "mock"
    assert values["HUBSPOT_SYNC_MODE"] == "mock"


# ---------- 日志脱敏 ----------

@pytest.mark.parametrize(
    "raw, leaked",
    [
        ("Authorization: Bearer abcdef1234567890", "abcdef1234567890"),
        ('{"authorization": "Bearer zzzz9999yyyy8888"}', "zzzz9999yyyy8888"),
        ("TYPESAFE_API_KEY=ts-secret-value-001", "ts-secret-value-001"),
        ("HUBSPOT_ACCESS_TOKEN=hubspot-secret-002", "hubspot-secret-002"),
        ('payload {"api_key": "json-secret-003", "x": 1}', "json-secret-003"),
        ("GET https://api.example.com/v1?api_key=query-secret-004&x=1", "query-secret-004"),
        ("password=hunter2secret", "hunter2secret"),
        ("calling hubspot with Bearer standalone-token-005", "standalone-token-005"),
        ("token pat-na1-1234abcd-5678-efgh", "pat-na1-1234abcd-5678-efgh"),
    ],
)
def test_redact_text_removes_sensitive_values(raw, leaked):
    from app.logging_config import REDACTED, redact_text

    out = redact_text(raw)
    assert leaked not in out
    assert REDACTED in out


def test_redact_text_keeps_normal_messages():
    from app.logging_config import redact_text

    msg = "Inquiry 42 classified as rfq_quote, lead_score=85"
    assert redact_text(msg) == msg


def test_logging_filter_redacts_message_and_args():
    from app.logging_config import RedactingFilter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter(secret_values=["raw-config-secret-777"]))
    lg = logging.getLogger("stage0.redaction.test")
    lg.handlers = [handler]
    lg.propagate = False
    lg.setLevel(logging.INFO)
    lg.info("auth header Authorization: Bearer leaked-token-111")
    lg.info("key=%s token=%s", "TYPESAFE_API_KEY", "arg-secret-222")
    lg.info("configured secret is raw-config-secret-777")
    out = stream.getvalue()
    for leaked in ("leaked-token-111", "arg-secret-222", "raw-config-secret-777"):
        assert leaked not in out


def test_app_startup_logs_do_not_contain_secrets(monkeypatch, caplog):
    monkeypatch.setenv("TYPESAFE_API_KEY", "startup-ts-secret-888")
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "startup-hs-secret-999")
    with caplog.at_level(logging.INFO):
        with make_client() as client:
            resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.text
    assert "startup-ts-secret-888" not in body
    assert "startup-hs-secret-999" not in body
    assert resp.json()["has_typesafe_key"] is True
    assert resp.json()["has_hubspot_token"] is True


def test_existing_jev_package_still_importable():
    import jev  # noqa: F401
    from jev.engine import JevEngine  # noqa: F401


def test_boolean_flags_are_not_redacted_in_startup_log():
    from app.logging_config import redact_text

    msg = "{'has_typesafe_key': False, 'has_hubspot_token': True}"
    assert redact_text(msg) == msg


def test_uvicorn_access_log_still_formats_and_redacts_query_token():
    import logging as _logging
    from uvicorn.logging import AccessFormatter
    from app.logging_config import RedactingFilter

    stream = io.StringIO()
    handler = _logging.StreamHandler(stream)
    handler.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
    handler.addFilter(RedactingFilter())
    lg = _logging.getLogger("uvicorn.access")
    old_handlers, old_prop, old_level = lg.handlers, lg.propagate, lg.level
    lg.handlers, lg.propagate = [handler], False
    lg.setLevel(_logging.INFO)
    try:
        lg.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/api/v1/health?token=access-secret-555", "1.1", 200)
    finally:
        lg.handlers, lg.propagate = old_handlers, old_prop
        lg.setLevel(old_level)
    out = stream.getvalue()
    assert "Logging error" not in out
    assert "GET /api/v1/health" in out
    assert "200" in out
    assert "access-secret-555" not in out
