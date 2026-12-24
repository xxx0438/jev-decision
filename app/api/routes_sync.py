"""HubSpot CRM 同步 API（Stage 5）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.api.routes_inquiries import serialize_inquiry_summary, serialize_sync_log
from app.config import Settings
from app.db.models import HubSpotSyncLog
from app.services.hubspot_sync import list_eligible_inquiries, sync_inquiries_to_hubspot

router = APIRouter(prefix="/sync/hubspot", tags=["hubspot-sync"])


class HubSpotSyncRequest(BaseModel):
    inquiry_ids: list[int] = Field(min_length=1)
    dry_run: bool = False


@router.get("/eligible")
def get_eligible(
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = list_eligible_inquiries(db)
    items = [serialize_inquiry_summary(db, inq) for inq in rows]
    return {"items": items, "total": len(items)}


@router.post("")
def trigger_sync(
    payload: HubSpotSyncRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    results = sync_inquiries_to_hubspot(
        db,
        inquiry_ids=payload.inquiry_ids,
        dry_run=payload.dry_run,
        settings=settings,
    )
    db.commit()
    return {"results": results, "count": len(results)}


@router.get("/logs")
def list_sync_logs(
    inquiry_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    sync_mode: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(HubSpotSyncLog).order_by(desc(HubSpotSyncLog.started_at), desc(HubSpotSyncLog.id))
    if inquiry_id is not None:
        stmt = stmt.where(HubSpotSyncLog.inquiry_id == inquiry_id)
    if status:
        stmt = stmt.where(HubSpotSyncLog.status == status)
    if sync_mode:
        stmt = stmt.where(HubSpotSyncLog.sync_mode == sync_mode)
    rows = db.execute(stmt).scalars().all()
    total = len(rows)
    start = (page - 1) * page_size
    paged = rows[start : start + page_size]
    return {
        "items": [serialize_sync_log(r) for r in paged],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
