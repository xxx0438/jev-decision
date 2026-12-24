"""Stage 2 单元测试：确定性邮件解析器（Manual / EML / CSV）。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from email.message import EmailMessage

from app.services.email_parser import (
    EmailParseError,
    compute_content_hash,
    html_to_plain_text,
    is_free_email_domain,
    parse_csv_bytes,
    parse_eml_bytes,
    parse_manual_text,
)


def test_parse_manual_text_extracts_headers_company_and_phone():
    raw = (
        "From: Hans Weber <h.weber@precision-gmbh.de>\n"
        "Subject: RFQ 5-axis CNC aluminum housing\n"
        "Date: Wed, 23 Dec 2026 09:30:00 +0000\n"
        "Message-ID: <msg-001@precision-gmbh.de>\n\n"
        "Hello, we need 500 pcs CNC aluminum housing with STEP drawings.\n"
        "Tel: +49 89 12345678\n"
        "Precision Engineering GmbH\n"
    )
    parsed = parse_manual_text(raw)
    assert parsed.sender_name == "Hans Weber"
    assert parsed.sender_email == "h.weber@precision-gmbh.de"
    assert parsed.sender_domain == "precision-gmbh.de"
    assert parsed.is_free_email is False
    assert parsed.company_name == "Precision Engineering GmbH"
    assert parsed.company_name_source == "signature"
    assert parsed.phone == "+49 89 12345678"
    assert parsed.subject == "RFQ 5-axis CNC aluminum housing"
    assert parsed.message_id == "<msg-001@precision-gmbh.de>"
    assert parsed.raw_content == raw
    assert len(parsed.content_hash) == 64


def test_free_email_does_not_derive_domain_company():
    parsed = parse_manual_text(
        "Hello, looking for injection molding quote for 1000 pcs.",
        sender_email="buyer123@gmail.com",
        subject="Injection molding quote",
    )
    assert parsed.is_free_email is True
    assert is_free_email_domain(parsed.sender_domain) is True
    assert parsed.company_name is None


def test_parse_eml_html_and_chinese_with_attachment():
    msg = EmailMessage()
    msg["From"] = "张伟 <zhangwei@huadong-machinery.cn>"
    msg["To"] = "sales@machineryaeo.com"
    msg["Subject"] = "询价：精密五轴CNC加工件 200件"
    msg["Date"] = "Thu, 24 Dec 2026 04:00:00 +0800"
    msg["Message-ID"] = "<cn-eml-001@huadong-machinery.cn>"
    msg.set_content(
        "<html><body><script>alert(1)</script><p>您好，请报200件铝合金CNC加工件价格。</p>"
        "<p>电话：+86 138 0013 8000</p><p>华东精密机械有限公司</p></body></html>",
        subtype="html",
    )
    msg.add_attachment(b"STEP-DATA", maintype="application", subtype="octet-stream", filename="housing.step")

    raw_bytes = msg.as_bytes()
    parsed = parse_eml_bytes(raw_bytes, filename="cn_rfq.eml")
    assert parsed.sender_email == "zhangwei@huadong-machinery.cn"
    assert "alert(1)" not in parsed.body_text
    assert "铝合金CNC加工件" in parsed.body_text
    assert parsed.company_name == "华东精密机械有限公司"
    assert parsed.phone == "+86 138 0013 8000"
    assert len(parsed.attachments_meta) == 1
    assert parsed.attachments_meta[0]["filename"] == "housing.step"
    assert parsed.message_id == "<cn-eml-001@huadong-machinery.cn>"


def test_parse_malformed_inputs_raise_clean_error():
    with pytest.raises(EmailParseError):
        parse_manual_text("No email address here at all")
    with pytest.raises(EmailParseError):
        parse_eml_bytes(b"")
    with pytest.raises(EmailParseError):
        parse_csv_bytes(b"")


def test_parse_csv_bilingual_and_partial_row_failure():
    csv_text = (
        "发件人,邮箱,公司,主题,正文\n"
        "李明,liming@acme-metal.com,Acme Metal Co.,钣金报价,需要500件激光切割钣金件\n"
        "坏行,not-an-email,Bad Corp,无邮箱,正文内容\n"
        "Anna,anna@nordic-pump.se,Nordic Pump AB,RFQ Pump Shaft,Need 100 pcs stainless steel shafts\n"
    )
    rows = parse_csv_bytes(csv_text.encode("utf-8"))
    assert len(rows) == 3
    assert rows[0].parsed is not None and rows[0].error is None
    assert rows[1].parsed is None and rows[1].error is not None
    assert rows[2].parsed is not None and rows[2].parsed.sender_domain == "nordic-pump.se"


def test_html_to_plain_text_and_content_hash_normalization():
    txt = html_to_plain_text("<div>Hello <b>World</b><style>.x{}</style><script>bad()</script></div>")
    assert txt == "Hello World"
    h1 = compute_content_hash("USER@Example.COM ", "  RFQ   Part ", "Need  100  pcs")
    h2 = compute_content_hash("user@example.com", "rfq part", "need 100 pcs")
    assert h1 == h2
