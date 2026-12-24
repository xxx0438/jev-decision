"""人工复核与审批 API（Stage 4）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.routes_inquiries import serialize_review
from app.services.review_service import get_review_queue, submit_review

router = APIRouter(tags=["reviews"])


class ReviewSubmitRequest(BaseModel):
    action: str
    reviewer_name: str = "founder"
    overrides: dict[str, Any] = Field(default_factory=dict)
    comment: str | None = None


@router.get("/reviews/queue")
def list_review_queue(
    priority: str | None = Query(default=None),
    min_confidence: float | None = Query(default=None, ge=0.0, le=1.0),
    max_confidence: float | None = Query(default=None, ge=0.0, le=1.0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return get_review_queue(
        db,
        priority=priority,
        min_confidence=min_confidence,
        max_confidence=max_confidence,
        page=page,
        page_size=page_size,
    )


@router.post("/inquiries/{inquiry_id}/review")
def review_inquiry(
    inquiry_id: int,
    payload: ReviewSubmitRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rev, inq = submit_review(
        db,
        inquiry_id=inquiry_id,
        action=payload.action,
        reviewer_name=payload.reviewer_name,
        overrides=payload.overrides,
        comment=payload.comment,
    )
    db.commit()
    return {
        "review": serialize_review(rev),
        "inquiry_id": inq.id,
        "review_status": inq.review_status,
        "current_lead_score": inq.current_lead_score,
        "current_priority": inq.current_priority,
    }
