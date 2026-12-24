"""Stage 6 测试：统计分析 API、动态类目增删改与新类目立即生效、打分权重与安全运行时视图。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db_file = tmp_path / "ii_stage6.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-secret-should-never-appear-in-runtime")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def test_custom_category_immediately_used_by_classifier_and_deactivation_preserves_history(client):
    # 新增自定义行业和产品大类
    c1 = client.post(
        "/api/v1/settings/categories",
        json={
            "category_type": "industry",
            "code": "wind_turbine_offshore",
            "label": "海上风电",
            "description": "offshore wind turbine, wind blade hub, 海上风电",
        },
    )
    assert c1.status_code == 201
    cat_id = c1.json()["category"]["id"]

    c2 = client.post(
        "/api/v1/settings/categories",
        json={
            "category_type": "product_category",
            "code": "large_slewing_bearing",
            "label": "大型回转支承",
            "description": "slewing bearing, yaw bearing, 回转支承",
        },
    )
    assert c2.status_code == 201

    # 新导入询盘无需重启即可命中自定义类目
    ing = client.post(
        "/api/v1/inquiries/ingest/text",
        json={
            "sender_email": "buyer@nordic-wind.dk",
            "subject": "RFQ offshore wind turbine slewing bearing",
            "raw_email_text": "Need quote for 12 sets large yaw slewing bearing for offshore wind turbine.",
        },
    )
    assert ing.status_code == 201
    cls = ing.json()["classification"]
    assert cls["industry"] == "wind_turbine_offshore"
    assert cls["product_category"] == "large_slewing_bearing"
    iid = ing.json()["inquiry_id"]

    # 停用该行业类目后，历史询盘仍保留原 code 不报错
    patch = client.patch(f"/api/v1/settings/categories/{cat_id}", json={"is_active": False})
    assert patch.status_code == 200
    assert patch.json()["category"]["is_active"] is False
    detail = client.get(f"/api/v1/inquiries/{iid}").json()
    assert detail["latest_classification"]["industry"] == "wind_turbine_offshore"

    # Analytics 聚合统计
    client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve", "overrides": {"urgency": "high"}})
    ov = client.get("/api/v1/analytics/overview", params={"days": 30}).json()
    assert ov["totals"]["total_inquiries"] == 1
    assert ov["totals"]["approved"] == 1
    assert ov["human_review_consistency"]["reviewed_count"] == 1
    assert ov["human_review_consistency"]["human_modified_count"] == 1
    assert ov["human_review_consistency"]["classification_accuracy_status"] == "unevaluated_no_labeled_dataset"


def test_scoring_weights_validation_and_runtime_no_secret_leak(client):
    # 权重之和不为 100 时返回 422
    bad = client.put(
        "/api/v1/settings/scoring-weights",
        json={"intent": 50, "buying_stage": 25, "urgency": 15, "icp_and_business_email": 15, "completeness": 10},
    )
    assert bad.status_code == 422

    ok = client.put(
        "/api/v1/settings/scoring-weights",
        json={"intent": 40, "buying_stage": 20, "urgency": 15, "icp_and_business_email": 15, "completeness": 10},
    )
    assert ok.status_code == 200
    assert ok.json()["weights"]["intent"] == 40

    rt = client.get("/api/v1/settings/runtime")
    assert rt.status_code == 200
    assert rt.json()["has_typesafe_key"] is True
    assert rt.json()["hubspot_live_writes_enabled"] is False
    assert "ts-secret-should-never-appear-in-runtime" not in rt.text
