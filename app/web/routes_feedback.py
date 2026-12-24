"""人工反馈页面、JSON 报告与本地标签导出（只读，不修改预测、复核或分类规则）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.config import Settings
from app.services.feedback_service import build_feedback_report, build_labels_export
from app.services.review_service import get_review_queue
from app.web.routes_pages import _base_context, _labeling_progress, templates

router = APIRouter(tags=["feedback"])


@router.get("/feedback", response_class=HTMLResponse)
def page_feedback(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "feedback")
    ctx["report"] = build_feedback_report(db)
    queue = get_review_queue(db, page=1, page_size=1)
    ctx["next_pending"] = queue["items"][0] if queue["items"] else None
    ctx["labeling_progress"] = _labeling_progress(db)
    return templates.TemplateResponse(request, "feedback.html", ctx)


@router.get("/feedback/report.json")
def feedback_report_json(db: Session = Depends(get_db)) -> dict[str, Any]:
    return build_feedback_report(db)


@router.get("/feedback/export.json")
def feedback_export_json(db: Session = Depends(get_db)) -> Response:
    payload = build_labels_export(db)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="human-review-labels-{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )
