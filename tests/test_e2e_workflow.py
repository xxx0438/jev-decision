"""Stage 7 端到端回归测试：自定义类目 -> 三通道导入 -> 分类 -> 人工修改与批准 -> Mock 同步 -> Analytics 统计。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from email.message import EmailMessage
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db_file = tmp_path / "ii_e2e.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "local_jev")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def test_full_e2e_workflow_without_external_keys(client):
    # 1. 健康检查确认 local_jev + mock + db ok
    h = client.get("/api/v1/health").json()
    assert h["status"] == "ok"
    assert h["database"] == "ok"
    assert h["decision_engine_mode"] == "local_jev"
    assert h["hubspot_sync_mode"] == "mock"

    # 2. Settings 新增自定义行业与产品大类
    assert client.post(
        "/api/v1/settings/categories",
        json={"category_type": "industry", "code": "mining_machinery", "label": "矿山机械", "description": "mining, crusher, quarry, 矿山机械"},
    ).status_code == 201
    assert client.post(
        "/api/v1/settings/categories",
        json={"category_type": "product_category", "code": "wear_liner_plate", "label": "耐磨衬板", "description": "wear liner, crusher liner, 耐磨衬板"},
    ).status_code == 201

    # 3. 通过 EML 导入询盘并验证命中新类目
    msg = EmailMessage()
    msg["From"] = "Carlos Mendez <carlos@andes-mining.cl>"
    msg["Subject"] = "Urgent RFQ: Crusher wear liner plate 400 pcs"
    msg["Message-ID"] = "<e2e-mining-001@andes-mining.cl>"
    msg.set_content("Hello, we need an urgent quote for 400 pcs quarry crusher wear liner plates for mining machinery. Tel: +56 2 2345 6789\nAndes Mining Equipment S.A.")
    eml_resp = client.post(
        "/api/v1/inquiries/ingest/eml",
        files={"file": ("mining.eml", msg.as_bytes(), "message/rfc822")},
    )
    assert eml_resp.status_code == 201
    eml_data = eml_resp.json()
    iid = eml_data["inquiry_id"]
    assert eml_data["classification"]["engine_name"] == "local_jev_v01"
    assert eml_data["classification"]["industry"] == "mining_machinery"
    assert eml_data["classification"]["product_category"] == "wear_liner_plate"

    # 4. 未批准前尝试同步 -> 409 拦截
    blocked = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": False})
    assert blocked.status_code == 409

    # 5. 通过详情页表单人工覆盖字段并批准
    form_resp = client.post(
        f"/inquiries/{iid}/review-form",
        data={
            "action": "approve",
            "reviewer_name": "Connie",
            "buying_stage": "ready_to_buy",
            "urgency": "high",
            "comment": "高价值矿山客户，批准同步",
        },
        follow_redirects=False,
    )
    assert form_resp.status_code == 303

    # 6. 通过 CRM Sync HTMX 局部路由执行 Dry-Run 预览与 Mock 同步
    dry_html = client.post(
        "/partials/sync-action",
        data={"inquiry_ids": [str(iid)], "dry_run": "true"},
    )
    assert dry_html.status_code == 200
    assert "dry_run_ok" in dry_html.text

    sync_html = client.post(
        "/partials/sync-action",
        data={"inquiry_ids": [str(iid)], "dry_run": "false"},
    )
    assert sync_html.status_code == 200
    assert "mock-co-" in sync_html.text
    assert "mock-ct-" in sync_html.text

    # 7. 验证 Analytics 统计与 Dashboard 页面反映最新数据
    ov = client.get("/api/v1/analytics/overview", params={"days": 30}).json()
    assert ov["totals"]["total_inquiries"] == 1
    assert ov["totals"]["approved"] == 1
    assert ov["totals"]["synced"] == 1
    dash = client.get("/")
    assert dash.status_code == 200
    assert "Crusher wear liner plate" in dash.text
