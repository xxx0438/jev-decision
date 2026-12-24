"""Stage 3 测试：Python 线索评分器规则公式与 score_breakdown 一致性。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from app.services.lead_scorer import LeadScorer, ScoreInput, has_spec_clues, score_to_priority


def test_perfect_rfq_scores_100_urgent():
    scorer = LeadScorer()
    res = scorer.score(
        ScoreInput(
            inquiry_intent="rfq_quote",
            buying_stage="ready_to_buy",
            urgency="high",
            is_icp="yes",
            is_free_email=False,
            has_company_name=True,
            has_phone=True,
            has_spec_clues=True,
        )
    )
    assert res.lead_score == 100
    assert res.priority == "urgent"
    comp = res.score_breakdown["components"]
    assert comp["intent"]["points"] == 35
    assert comp["buying_stage"]["points"] == 25
    assert comp["urgency"]["points"] == 15
    assert comp["icp_and_business_email"]["points"] == 15
    assert comp["completeness"]["points"] == 10
    assert sum(c["points"] for c in comp.values()) == res.lead_score


def test_spam_is_capped_at_5_low():
    scorer = LeadScorer()
    res = scorer.score(
        ScoreInput(
            inquiry_intent="spam_or_irrelevant",
            buying_stage="ready_to_buy",
            urgency="high",
            is_icp="yes",
            is_free_email=False,
            has_company_name=True,
            has_phone=True,
            has_spec_clues=True,
        )
    )
    assert res.lead_score == 5
    assert res.priority == "low"
    assert res.score_breakdown["spam_capped"] is True


def test_medium_technical_inquiry_and_spec_clues():
    scorer = LeadScorer()
    res = scorer.score(
        ScoreInput(
            inquiry_intent="technical_inquiry",
            buying_stage="evaluating_options",
            urgency="medium",
            is_icp="unknown",
            is_free_email=True,
            has_company_name=False,
            has_phone=False,
            has_spec_clues=True,
        )
    )
    # 20 + 12 + 8 + 0 + 3 = 43 -> medium
    assert res.lead_score == 43
    assert res.priority == "medium"
    assert has_spec_clues("Quote", "Need 3D STEP drawing tolerance +/-0.01mm") is True
    assert has_spec_clues("Hello", "Just saying hi") is False
    assert score_to_priority(80) == "urgent"
    assert score_to_priority(60) == "high"
    assert score_to_priority(35) == "medium"
    assert score_to_priority(34) == "low"
