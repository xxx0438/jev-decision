"""dba0320 挑战审核 M1：审核人无法确认按邮箱域名推导出来的公司名。

复现：导入 z@override-guess.com、询盘没有公司名，解析出的公司名是 "Override Guess"，来源 domain_candidate。
批准时提交 overrides {"company_name": "Override Guess"}，review_history 里 overridden_fields 为 '{}'，
dry-run 载荷 company 为 null。原因是复核服务只在新值与当前值不同时才记录覆盖。

修复后：当该询盘的公司名目前只是未确认的域名占位名时，审核人提交相同的公司名会被记为确认，
之后 HubSpot 载荷带上该公司名。没有人确认时，仍然不带公司并给出提示（R2 行为不变）。
"""
from __future__ import annotations

import importlib.util
import sqlite3

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装")

import re
import unittest

import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import config
    from app.main import create_app

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'confirm.db'}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def _ingest(client, email, body="Please quote 100 pcs brackets.", **extra) -> int:
    payload = {"sender_email": email, "subject": "RFQ", "raw_email_text": body}
    payload.update(extra)
    r = client.post("/api/v1/inquiries/ingest/text", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["inquiry_id"]


def _detail(client, iid):
    return client.get(f"/api/v1/inquiries/{iid}").json()


def _review(client, iid, action="approve", overrides=None):
    body = {"action": action}
    if overrides is not None:
        body["overrides"] = overrides
    r = client.post(f"/api/v1/inquiries/{iid}/review", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _history(client, iid):
    return [(h["action"], h["overridden_fields"]) for h in _detail(client, iid)["review_history"]]


def _dry_run(client, iid):
    r = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": True})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]["request_payload_sanitized"]


def _browser_form(client, iid, action="approve", **extra):
    """模拟浏览器提交详情页表单：所有预选项和预填的公司名都会一起提交。"""
    html = client.get(f"/inquiries/{iid}").text
    data = {"action": action, "reviewer_name": "founder"}
    for name, options in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', html, re.S):
        sel = re.search(r'<option value="([^"]*)"[^>]*selected', options)
        if sel:
            data[name] = sel.group(1)
    m = re.search(r'name="company_name" value="([^"]*)"', html)
    if m and m.group(1):
        data["company_name"] = m.group(1)
    data.update(extra)
    r = client.post(f"/inquiries/{iid}/review-form", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return html


def _assert_no_company(p, domain):
    assert p["company"] is None, p["company"]
    assert not p["contact"].get("company")
    assert p.get("company_name_missing") is True
    assert any("no company" in w and domain in w for w in p["hubspot_write_plan"]["warnings"])


def test_reviewer_confirming_domain_guessed_company_name_is_recorded(client):
    iid = _ingest(client, "z@override-guess.com")
    assert _detail(client, iid)["parsed_company_name"] == "Override Guess"
    _review(client, iid, overrides={"company_name": "Override Guess"})
    assert _history(client, iid) == [("approve", {"company_name": "Override Guess"})]
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "Override Guess"
    assert p["company"]["domain"] == "override-guess.com"
    assert p["contact"]["company"] == "Override Guess"
    assert p["associate_contact_to_company"] is True
    assert "company_name_missing" not in p
    assert not any("no company" in w for w in p["hubspot_write_plan"]["warnings"])


def test_confirmation_saved_as_override_only_then_approved(client):
    iid = _ingest(client, "z2@override-guess-two.com")
    _review(client, iid, action="override_only", overrides={"company_name": "Override Guess Two"})
    assert _history(client, iid) == [("override_only", {"company_name": "Override Guess Two"})]
    _review(client, iid)
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "Override Guess Two"


def test_no_confirmation_keeps_company_missing(client):
    # R2：没有人确认时，企业邮箱、没有写明公司的询盘仍然不带公司并给出提示
    iid = _ingest(client, "z@override-guess.com")
    _review(client, iid)
    assert _history(client, iid) == [("approve", {})]
    _assert_no_company(_dry_run(client, iid), "override-guess.com")


def test_detail_page_plain_approve_with_prefilled_name_is_not_a_confirmation(client):
    iid = _ingest(client, "web@override-guess-web.com")
    html = _browser_form(client, iid)
    assert 'name="confirm_company_name"' in html
    assert _history(client, iid) == [("approve", {})]
    _assert_no_company(_dry_run(client, iid), "override-guess-web.com")


def test_detail_page_checkbox_confirms_domain_guessed_name(client):
    iid = _ingest(client, "web2@override-guess-web2.com")
    _browser_form(client, iid, confirm_company_name="1")
    assert _history(client, iid) == [("approve", {"company_name": "Override Guess Web2"})]
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "Override Guess Web2"
    assert "company_name_missing" not in p
    # 确认之后，详情页不再提示待确认
    assert 'name="confirm_company_name"' not in client.get(f"/inquiries/{iid}").text


def test_detail_page_changed_company_name_still_overrides(client):
    iid = _ingest(client, "web3@override-guess-web3.com")
    _browser_form(client, iid, company_name="Web Three GmbH")
    assert _history(client, iid) == [("approve", {"company_name": "Web Three GmbH"})]
    assert _dry_run(client, iid)["company"]["name"] == "Web Three GmbH"


def test_legacy_inquiry_without_source_row_can_be_confirmed(client, tmp_path):
    iid = _ingest(client, "legacy@legacy-confirm-co.com")
    con = sqlite3.connect(tmp_path / "confirm.db")
    con.execute("DELETE FROM inquiry_company_name_sources")
    con.commit()
    con.close()
    _review(client, iid, overrides={"company_name": "Legacy Confirm Co"})
    assert _history(client, iid) == [("approve", {"company_name": "Legacy Confirm Co"})]
    assert _dry_run(client, iid)["company"]["name"] == "Legacy Confirm Co"


def test_same_company_name_on_stated_company_is_still_not_recorded(client):
    # 询盘写明了公司名时，提交相同公司名仍按“没有修改”处理
    iid = _ingest(client, "buyer@l5-co.de", company_name="L5 Co")
    _review(client, iid, overrides={"company_name": "L5 Co"})
    assert _history(client, iid) == [("approve", {})]
    assert _dry_run(client, iid)["company"]["name"] == "L5 Co"


def test_other_senders_company_name_is_not_written_but_reviewer_can_restore_it(client):
    # M2：同域名另一封邮件带来的公司名不自动写到本询盘；审核人可以确认或改回
    first = _ingest(client, "y1@rev-metals.com")
    _ingest(client, "y2@rev-metals.com", body="Please quote 50 pcs.\n\nBest regards\nYan\nRev Metals Ltd")
    _review(client, first)
    p = _dry_run(client, first)
    _assert_no_company(p, "rev-metals.com")
    assert "Rev Metals Ltd" not in str(p)
    # 审核人改回另一封邮件带来的真实公司名
    _review(client, first, action="override_only", overrides={"company_name": "Rev Metals Ltd"})
    if _detail(client, first)["review_status"] != "approved":
        _review(client, first)
    assert _dry_run(client, first)["company"]["name"] == "Rev Metals Ltd"

    # 共享名称等于域名占位名时，审核人确认该名称
    a = _ingest(client, "x1@confirm-metals.com")
    _ingest(client, "x2@confirm-metals.com", body="Quote please.\n\nCompany: Confirm Metals")
    _review(client, a, overrides={"company_name": "Confirm Metals"})
    assert _dry_run(client, a)["company"]["name"] == "Confirm Metals"
