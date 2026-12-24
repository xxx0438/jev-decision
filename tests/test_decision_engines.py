"""Stage 3 测试：决策引擎适配层（mock / local_jev / typesafe_jev stub）、动态类目与防护。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from app.schemas.classification import ClassificationResult, InquiryIntent
from app.services.decision.base import (
    DecisionContext,
    DecisionEngineConfigError,
    TaxonomyOption,
    truncate_for_decision,
    validate_taxonomy_options,
)
from app.services.decision.local_jev_adapter import LocalJevV01Adapter
from app.services.decision.mock_engine import MockDecisionEngine
from app.services.decision.typesafe_adapter import TypeSafeJevAdapter


def _base_options():
    industries = [
        TaxonomyOption("automotive", "汽车及零部件", "automotive, EV, car parts"),
        TaxonomyOption("semiconductor_fab", "半导体设备", "semiconductor, wafer, cleanroom, 半导体"),
        TaxonomyOption("other", "其他行业", ""),
        TaxonomyOption("unknown", "无法判断", ""),
    ]
    products = [
        TaxonomyOption("precision_cnc_machining", "精密 CNC 加工件", "CNC machining, 5-axis, milling"),
        TaxonomyOption("vacuum_chamber", "真空腔体", "vacuum chamber, wafer chuck, 真空腔体"),
        TaxonomyOption("other", "其他产品", ""),
        TaxonomyOption("unknown", "无法判断", ""),
    ]
    return industries, products


def test_mock_engine_hits_custom_dynamic_categories():
    industries, products = _base_options()
    ctx = DecisionContext(
        subject="RFQ for semiconductor vacuum chamber",
        body_text="We need 20 pcs wafer vacuum chamber for cleanroom semiconductor equipment. Urgent quote.",
        sender_email="buyer@semi-equip.com",
        sender_domain="semi-equip.com",
        is_free_email=False,
        industry_options=industries,
        product_category_options=products,
    )
    res = MockDecisionEngine().classify(ctx)
    assert isinstance(res, ClassificationResult)
    assert res.inquiry_intent == InquiryIntent.RFQ_QUOTE
    assert res.industry == "semiconductor_fab"
    assert res.product_category == "vacuum_chamber"
    assert res.engine_name == "mock"
    assert res.is_simulation is True
    assert res.evaluation_status == "unevaluated"


def test_local_jev_adapter_reuses_jev_engine_and_matches_taxonomy():
    industries, products = _base_options()
    ctx = DecisionContext(
        subject="Urgent RFQ: 5-axis CNC aluminum parts for EV",
        body_text="Need quote for 500 pcs 5-axis CNC milling automotive EV housings with CAD drawings ASAP.",
        sender_email="eng@ev-motors.de",
        sender_domain="ev-motors.de",
        is_free_email=False,
        company_name="EV Motors GmbH",
        industry_options=industries,
        product_category_options=products,
    )
    res = LocalJevV01Adapter().classify(ctx)
    assert res.engine_name == "local_jev_v01"
    assert res.model_version == "heuristic-v0.1"
    assert res.industry == "automotive"
    assert res.product_category == "precision_cnc_machining"
    assert res.is_simulation is True
    assert res.evaluation_status == "unevaluated"
    assert "jev_envelope" in res.raw_output


def test_typesafe_adapter_contract_with_stub_and_missing_key_error():
    industries, products = _base_options()
    captured: dict = {}

    def stub_runner(payload: dict) -> dict:
        captured["payload"] = payload
        return {
            "inquiry_intent": "rfq_quote",
            "customer_type": "engineering_buyer",
            "industry": "semiconductor_fab",
            "product_category": "vacuum_chamber",
            "buying_stage": "quoting_rfq",
            "urgency": "high",
            "is_icp": "yes",
            "worth_follow_up": True,
            "field_confidences": {"inquiry_intent": 0.91, "industry": 0.88},
            "reason_codes": ["STUB_CONTRACT_OK"],
            "model_version": "jev-1.13.0",
        }

    ctx = DecisionContext(
        subject="RFQ vacuum chamber",
        body_text="Need quote for 10 pcs vacuum chamber",
        sender_email="buyer@semi.io",
        sender_domain="semi.io",
        is_free_email=False,
        industry_options=industries,
        product_category_options=products,
    )
    adapter = TypeSafeJevAdapter(runner=stub_runner)
    res = adapter.classify(ctx)
    assert res.engine_name == "typesafe_jev"
    assert res.model_version == "jev-1.13.0"
    assert res.industry == "semiconductor_fab"
    assert res.product_category == "vacuum_chamber"
    assert any(opt["code"] == "semiconductor_fab" for opt in captured["payload"]["schema"]["industry"])

    # 无真实 Key 且无 Stub 时明确报错
    live_no_key = TypeSafeJevAdapter(api_key=None, runner=None)
    with pytest.raises(DecisionEngineConfigError):
        live_no_key.classify(ctx)


def test_255_option_limit_and_long_text_truncation():
    too_many = [TaxonomyOption(f"cat_{i}", f"Cat {i}") for i in range(256)]
    with pytest.raises(DecisionEngineConfigError):
        validate_taxonomy_options(too_many, kind="industry")

    long_body = ("A" * 20000) + ("B" * 10000) + "\nSignature: Precision GmbH"
    subj, body, truncated = truncate_for_decision("Long RFQ", long_body, max_chars=2000)
    assert truncated is True
    assert len(body) <= 2100
    assert "Precision GmbH" in body
