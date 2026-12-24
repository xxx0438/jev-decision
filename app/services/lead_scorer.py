"""Python 透明可解释线索评分引擎（Stage 3）。

规则公式与 01-architecture.md §7 严格对齐：
- 询盘意图（默认最高 35 分）：rfq_quote(+35), sample_request(+30), technical_inquiry(+20),
  supplier_partnership(+15), after_sales_support(+5), other(+5), spam_or_irrelevant(总分封顶 5 分)
- 采购阶段（默认最高 25 分）：ready_to_buy(+25), quoting_rfq(+20), evaluating_options(+12), early_research(+5)
- 紧急程度（默认最高 15 分）：high(+15), medium(+8), low(+2)
- ICP 与企业邮箱（默认最高 15 分）：is_icp==yes(+10) + 非免费域名(+5)
- 信息完整度（默认最高 10 分）：公司名(+4) + 电话(+3) + 规格线索(+3)
- 优先级映射：80-100 urgent, 60-79 high, 35-59 medium, 0-34 low
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AppSetting
from app.db.seed import DEFAULT_SCORING_WEIGHTS

_SPEC_CLUE_RE = re.compile(
    r"(?:\b(?:qty|quantity|pcs|pieces|units|drawing|step|stp|cad|3d|tolerance|material|alloy|aluminum|aluminium|steel|stainless|titanium|lead\s*time|delivery|moq|fob|cif)\b|数量|图纸|公差|材质|铝|不锈钢|交期|交货期|批量|试产)",
    re.IGNORECASE,
)

_INTENT_RATIOS: dict[str, float] = {
    "rfq_quote": 35 / 35,
    "sample_request": 30 / 35,
    "technical_inquiry": 20 / 35,
    "supplier_partnership": 15 / 35,
    "after_sales_support": 5 / 35,
    "other": 5 / 35,
    "spam_or_irrelevant": 0.0,
}

_BUYING_STAGE_RATIOS: dict[str, float] = {
    "ready_to_buy": 25 / 25,
    "quoting_rfq": 20 / 25,
    "evaluating_options": 12 / 25,
    "early_research": 5 / 25,
    "not_applicable": 0.0,
}

_URGENCY_RATIOS: dict[str, float] = {
    "high": 15 / 15,
    "medium": 8 / 15,
    "low": 2 / 15,
}


@dataclass(frozen=True)
class ScoreInput:
    inquiry_intent: str
    buying_stage: str
    urgency: str
    is_icp: str
    is_free_email: bool
    has_company_name: bool
    has_phone: bool
    has_spec_clues: bool


@dataclass(frozen=True)
class ScoreResult:
    lead_score: int
    priority: str
    score_breakdown: dict[str, Any]


def has_spec_clues(subject: str, body_text: str) -> bool:
    return bool(_SPEC_CLUE_RE.search(f"{subject or ''}\n{body_text or ''}"))


def score_to_priority(score: int) -> str:
    if score >= 80:
        return "urgent"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def load_scoring_weights(session: Session | None = None) -> dict[str, int]:
    weights = dict(DEFAULT_SCORING_WEIGHTS)
    if session is not None:
        row = session.execute(
            select(AppSetting).where(AppSetting.key == "scoring_weights_json")
        ).scalar_one_or_none()
        if row is not None and isinstance(row.value, dict):
            for key in DEFAULT_SCORING_WEIGHTS:
                if key in row.value:
                    weights[key] = int(row.value[key])
    return weights


class LeadScorer:
    """透明可解释线索打分器。"""

    def __init__(self, weights: dict[str, int] | None = None) -> None:
        self.weights = dict(DEFAULT_SCORING_WEIGHTS)
        if weights:
            for k in DEFAULT_SCORING_WEIGHTS:
                if k in weights:
                    self.weights[k] = int(weights[k])

    def score(self, data: ScoreInput) -> ScoreResult:
        w_intent = self.weights["intent"]
        w_stage = self.weights["buying_stage"]
        w_urgency = self.weights["urgency"]
        w_icp = self.weights["icp_and_business_email"]
        w_comp = self.weights["completeness"]

        intent_pts = round(w_intent * _INTENT_RATIOS.get(data.inquiry_intent, 0.0))
        stage_pts = round(w_stage * _BUYING_STAGE_RATIOS.get(data.buying_stage, 0.0))
        urgency_pts = round(w_urgency * _URGENCY_RATIOS.get(data.urgency, 0.0))

        icp_part = round(w_icp * (10 / 15)) if data.is_icp == "yes" else 0
        email_part = round(w_icp * (5 / 15)) if not data.is_free_email else 0
        icp_pts = min(w_icp, icp_part + email_part)

        comp_company = round(w_comp * (4 / 10)) if data.has_company_name else 0
        comp_phone = round(w_comp * (3 / 10)) if data.has_phone else 0
        comp_spec = round(w_comp * (3 / 10)) if data.has_spec_clues else 0
        comp_pts = min(w_comp, comp_company + comp_phone + comp_spec)

        raw_total = intent_pts + stage_pts + urgency_pts + icp_pts + comp_pts
        spam_capped = data.inquiry_intent == "spam_or_irrelevant"
        total = min(5, raw_total) if spam_capped else max(0, min(100, raw_total))
        priority = score_to_priority(total)

        breakdown = {
            "weights": dict(self.weights),
            "components": {
                "intent": {"value": data.inquiry_intent, "points": intent_pts, "max_points": w_intent},
                "buying_stage": {"value": data.buying_stage, "points": stage_pts, "max_points": w_stage},
                "urgency": {"value": data.urgency, "points": urgency_pts, "max_points": w_urgency},
                "icp_and_business_email": {
                    "is_icp": data.is_icp,
                    "is_free_email": data.is_free_email,
                    "icp_points": icp_part,
                    "business_email_points": email_part,
                    "points": icp_pts,
                    "max_points": w_icp,
                },
                "completeness": {
                    "has_company_name": data.has_company_name,
                    "has_phone": data.has_phone,
                    "has_spec_clues": data.has_spec_clues,
                    "company_points": comp_company,
                    "phone_points": comp_phone,
                    "spec_points": comp_spec,
                    "points": comp_pts,
                    "max_points": w_comp,
                },
            },
            "raw_total": raw_total,
            "spam_capped": spam_capped,
            "total": total,
            "priority": priority,
        }
        return ScoreResult(lead_score=total, priority=priority, score_breakdown=breakdown)
