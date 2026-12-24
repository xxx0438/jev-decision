"""数据统计分析 API（Stage 6）。"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.db.models import Classification, Inquiry, ReviewHistory
from app.services.inquiry_pipeline import build_effective_decision

router = APIRouter(prefix="/analytics", tags=["analytics"])


def compute_analytics_overview(session: Session, *, days: int = 30) -> dict[str, Any]:
    stmt = select(Inquiry)
    if days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        stmt = stmt.where(Inquiry.received_at >= cutoff)
    inquiries = session.execute(stmt).scalars().all()

    total = len(inquiries)
    pending_review = sum(1 for i in inquiries if i.review_status == "pending_review")
    approved = sum(1 for i in inquiries if i.review_status == "approved")
    rejected = sum(1 for i in inquiries if i.review_status == "rejected")
    synced = sum(1 for i in inquiries if i.sync_status == "synced")
    high_intent = sum(1 for i in inquiries if (i.current_lead_score or 0) >= 60)

    by_industry: Counter[str] = Counter()
    by_product: Counter[str] = Counter()
    by_intent: Counter[str] = Counter()
    by_stage: Counter[str] = Counter()
    by_priority: Counter[str] = Counter()
    overridden_field_counts: Counter[str] = Counter()

    reviewed_count = 0
    human_modified_count = 0
    ai_agreed_count = 0

    for inq in inquiries:
        latest_cls = session.execute(
            select(Classification).where(Classification.inquiry_id == inq.id, Classification.is_latest.is_(True))
        ).scalar_one_or_none()
        reviews = session.execute(
            select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(ReviewHistory.created_at, ReviewHistory.id)
        ).scalars().all()
        eff_bundle = build_effective_decision(latest_cls, list(reviews))
        eff = eff_bundle["effective_values"]

        by_industry[str(eff.get("industry") or "unclassified")] += 1
        by_product[str(eff.get("product_category") or "unclassified")] += 1
        by_intent[str(eff.get("inquiry_intent") or "unclassified")] += 1
        by_stage[str(eff.get("buying_stage") or "unclassified")] += 1
        by_priority[str(inq.current_priority or "unscored")] += 1

        if reviews:
            reviewed_count += 1
            if eff_bundle["has_human_override"]:
                human_modified_count += 1
                for f in eff_bundle["human_overridden_fields"]:
                    overridden_field_counts[f] += 1
            else:
                ai_agreed_count += 1

    override_rate = round(human_modified_count / reviewed_count, 4) if reviewed_count > 0 else 0.0

    def _to_dist(counter: Counter[str]) -> list[dict[str, Any]]:
        return [
            {"key": k, "count": v, "ratio": round(v / total, 4) if total else 0.0}
            for k, v in counter.most_common()
        ]

    return {
        "days": days,
        "totals": {
            "total_inquiries": total,
            "pending_review": pending_review,
            "approved": approved,
            "rejected": rejected,
            "synced": synced,
            "high_intent": high_intent,
        },
        "distributions": {
            "industry": _to_dist(by_industry),
            "product_category": _to_dist(by_product),
            "inquiry_intent": _to_dist(by_intent),
            "buying_stage": _to_dist(by_stage),
            "priority": _to_dist(by_priority),
        },
        "human_review_consistency": {
            "reviewed_count": reviewed_count,
            "ai_agreed_count": ai_agreed_count,
            "human_modified_count": human_modified_count,
            "human_override_rate": override_rate,
            "most_overridden_fields": [{"field": k, "count": v} for k, v in overridden_field_counts.most_common(10)],
            "classification_accuracy_status": "unevaluated_no_labeled_dataset",
        },
    }


@router.get("/overview")
def analytics_overview(
    days: int = Query(default=30, ge=0, le=3650),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return compute_analytics_overview(db, days=days)
