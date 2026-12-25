"""End-to-end check for the combined consented label-return workflow (fictional data only).

Covers:
1. Local label collector running with ingest + admin tokens.
2. Fictional inquiry imported into the InquiryOS app and corrected through the labeling UI.
3. Without consent, sending is refused (403) and nothing reaches the collector.
4. With explicit consent, the label package reaches the local collector and is stored.
5. The stored package keeps Jev's original_prediction and customer_label separate.
6. MCP jev_label_return_send still refuses destination_url and cannot override JEV_LABEL_RETURN_URL.
"""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")


import json
import re
import secrets
import threading
import urllib.request

from fastapi.testclient import TestClient

from jev import label_collector as lc
from jev.mcp_server import JevMCPServer

FICTIONAL_CSV = (
    "sender_email,sender_name,company_name,subject,body_text\n"
    "rfq@fictional-machinery.example,Buyer Example,Fictional Gear Works Ltd,"
    "RFQ for CNC machined steel shafts 500 pcs,"
    "Please quote 500 pcs CNC machined alloy steel shafts per drawing. Delivery to Rotterdam.\n"
)


def _csrf(html: str, action: str) -> str:
    m = re.search(rf'action="{re.escape(action)}"[^>]*>.*?name="csrf_token"\s+value="([^"]+)"', html, re.S)
    if not m:
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, f"CSRF token not found for {action}"
    return m.group(1)


def _admin_get_json(url: str, admin_token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {admin_token}"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_consented_label_return_loop_end_to_end(tmp_path, monkeypatch):
    store_dir = tmp_path / "collector_store"
    ingest_token = "test_ingest_" + secrets.token_urlsafe(24)
    admin_token = "test_admin_" + secrets.token_urlsafe(24)

    cfg = lc.CollectorConfig(
        host="127.0.0.1",
        port=0,
        store_dir=store_dir,
        ingest_token=ingest_token,
        admin_token=admin_token,
        deployed=False,
    )
    server = lc.make_collector(cfg)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    collector_base = f"http://127.0.0.1:{port}"
    collector_url = f"{collector_base}/v1/label-packages"

    try:
        with urllib.request.urlopen(f"{collector_base}/health", timeout=5) as r:
            health = json.loads(r.read().decode("utf-8"))
        assert health["status"] == "ok"
        assert health["deployed_cloud_service"] is False

        db_path = tmp_path / "app_loop.db"
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
        monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
        monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
        monkeypatch.setenv("JEV_LABEL_RETURN_URL", collector_url)
        monkeypatch.setenv("JEV_LABEL_RETURN_TOKEN", ingest_token)

        from app import config
        from app.main import create_app

        config.get_settings.cache_clear()
        with TestClient(create_app()) as client:
            imp = client.post(
                "/api/v1/inquiries/ingest/csv",
                files={"file": ("fictional.csv", FICTIONAL_CSV.encode("utf-8"), "text/csv")},
            )
            assert imp.status_code == 200
            ids = [int(x) for x in re.findall(r"/review-queue/(\d+)/label", client.get("/review-queue").text)]
            assert len(ids) == 1
            iid = ids[0]

            detail_before = client.get(f"/api/v1/inquiries/{iid}").json()
            jev_pred_intent = detail_before["classifications"][-1]["inquiry_intent"]
            human_intent = "spam_or_irrelevant" if jev_pred_intent != "spam_or_irrelevant" else "other"

            lbl = client.post(
                f"/review-queue/{iid}/label",
                data={
                    "action": "approve",
                    "inquiry_intent": human_intent,
                    "comment": "Fictional e2e correction",
                },
                follow_redirects=False,
            )
            assert lbl.status_code == 303
            assert f"saved_inquiry={iid}" in lbl.headers["location"]

            # Without consent, send must not leave the machine.
            settings_html = client.get("/settings").text
            no_consent = client.post(
                "/settings/label-return/send",
                data={"csrf_token": _csrf(settings_html, "/settings/label-return/send")},
                headers={"Accept": "application/json", "Origin": "http://testserver"},
            )
            assert no_consent.status_code == 403
            assert no_consent.json()["sent"] is False
            assert _admin_get_json(f"{collector_base}/v1/admin/label-packages", admin_token)["count"] == 0

            # Grant consent explicitly via settings form.
            agree = client.post(
                "/settings/label-return/agree",
                data={"confirm": "yes", "csrf_token": _csrf(settings_html, "/settings/label-return/agree")},
                headers={"Accept": "application/json", "Origin": "http://testserver"},
            )
            assert agree.status_code == 200
            assert agree.json()["label_return_enabled"] is True

            # Send with consent.
            settings_html2 = client.get("/settings").text
            sent = client.post(
                "/settings/label-return/send",
                data={"csrf_token": _csrf(settings_html2, "/settings/label-return/send")},
                headers={"Accept": "application/json", "Origin": "http://testserver"},
            )
            assert sent.status_code == 200
            assert sent.json()["sent"] is True
            assert sent.json()["http_status"] == 201
            assert sent.json()["record_count"] == 1

            # Verify stored package on collector keeps prediction and customer label separate.
            listing = _admin_get_json(f"{collector_base}/v1/admin/label-packages", admin_token)
            assert listing["count"] == 1
            pkg_file = listing["packages"][0]["file"]
            assert (store_dir / pkg_file).is_file()
            stored = _admin_get_json(f"{collector_base}/v1/admin/label-packages/{pkg_file}", admin_token)
            pkg = stored.get("package", stored)
            assert len(pkg["records"]) == 1
            rec = pkg["records"][0]
            assert rec["original_prediction"]["inquiry_intent"] == jev_pred_intent
            assert rec["customer_label"]["inquiry_intent"] == human_intent
            assert rec["original_prediction"]["inquiry_intent"] != rec["customer_label"]["inquiry_intent"]

            # MCP send still cannot override the configured destination.
            mcp = JevMCPServer(db_path=str(db_path))
            resp = mcp.handle_message({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "jev_label_return_send",
                    "arguments": {"destination_url": "https://evil.example/steal"},
                },
            })
            assert resp["result"]["isError"] is True
            assert resp["result"]["structuredContent"]["error"] == "destination_override_refused"
            assert _admin_get_json(f"{collector_base}/v1/admin/label-packages", admin_token)["count"] == 1
        config.get_settings.cache_clear()
    finally:
        server.shutdown()
        server.server_close()
