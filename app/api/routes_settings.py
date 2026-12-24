"""类目与系统设置 API（Stage 6）。"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.api.errors import AppError
from app.config import Settings
from app.db.models import AppSetting, TaxonomyCategory
from app.db.seed import DEFAULT_SCORING_WEIGHTS
from app.schemas.classification import MAX_TAXONOMY_OPTIONS
from app.services.lead_scorer import load_scoring_weights

router = APIRouter(prefix="/settings", tags=["settings"])

_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
SAFE_ACTIVE_CATEGORY_CAP = 200


class CategoryCreateRequest(BaseModel):
    category_type: str
    code: str
    label: str = Field(min_length=1, max_length=128)
    description: str = ""
    sort_order: int = 100
    is_active: bool = True


class CategoryPatchRequest(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class ScoringWeightsRequest(BaseModel):
    intent: int = Field(ge=0, le=100)
    buying_stage: int = Field(ge=0, le=100)
    urgency: int = Field(ge=0, le=100)
    icp_and_business_email: int = Field(ge=0, le=100)
    completeness: int = Field(ge=0, le=100)


def serialize_category(cat: TaxonomyCategory) -> dict[str, Any]:
    return {
        "id": cat.id,
        "category_type": cat.category_type,
        "code": cat.code,
        "label": cat.label,
        "description": cat.description or "",
        "is_active": bool(cat.is_active),
        "sort_order": cat.sort_order,
    }


@router.get("/categories")
def list_categories(
    type: str | None = Query(default=None, alias="type"),
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(TaxonomyCategory).order_by(
        TaxonomyCategory.category_type, TaxonomyCategory.sort_order, TaxonomyCategory.id
    )
    if type:
        if type not in {"industry", "product_category"}:
            raise AppError(422, "INVALID_CATEGORY_TYPE", "type 仅支持 industry 或 product_category。")
        stmt = stmt.where(TaxonomyCategory.category_type == type)
    if not include_inactive:
        stmt = stmt.where(TaxonomyCategory.is_active.is_(True))
    rows = db.execute(stmt).scalars().all()
    return {
        "items": [serialize_category(r) for r in rows],
        "total": len(rows),
        "max_active_limit": SAFE_ACTIVE_CATEGORY_CAP,
        "hard_engine_limit": MAX_TAXONOMY_OPTIONS,
    }


@router.post("/categories", status_code=201)
def create_category(
    payload: CategoryCreateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload.category_type not in {"industry", "product_category"}:
        raise AppError(422, "INVALID_CATEGORY_TYPE", "category_type 仅支持 industry 或 product_category。")
    code = payload.code.strip().lower()
    if not _CODE_RE.fullmatch(code):
        raise AppError(422, "INVALID_CATEGORY_CODE", "code 需为小写字母开头，仅含字母/数字/下划线（2-63字符）。")

    dup = db.execute(
        select(TaxonomyCategory.id).where(
            TaxonomyCategory.category_type == payload.category_type,
            TaxonomyCategory.code == code,
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError(409, "CATEGORY_CODE_EXISTS", f"类目 code={code} 已存在。")

    if payload.is_active:
        active_count = db.execute(
            select(func.count(TaxonomyCategory.id)).where(
                TaxonomyCategory.category_type == payload.category_type,
                TaxonomyCategory.is_active.is_(True),
            )
        ).scalar_one()
        if int(active_count) >= SAFE_ACTIVE_CATEGORY_CAP:
            raise AppError(
                409,
                "CATEGORY_LIMIT_EXCEEDED",
                f"启用类目数量已达安全上限（{SAFE_ACTIVE_CATEGORY_CAP}，引擎硬上限 {MAX_TAXONOMY_OPTIONS}）。",
            )

    cat = TaxonomyCategory(
        category_type=payload.category_type,
        code=code,
        label=payload.label.strip(),
        description=payload.description.strip(),
        sort_order=payload.sort_order,
        is_active=payload.is_active,
    )
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return {"category": serialize_category(cat)}


@router.patch("/categories/{category_id}")
def patch_category(
    category_id: int,
    payload: CategoryPatchRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cat = db.get(TaxonomyCategory, category_id)
    if cat is None:
        raise AppError(404, "CATEGORY_NOT_FOUND", f"未找到类目 #{category_id}。")

    if payload.is_active is True and not cat.is_active:
        active_count = db.execute(
            select(func.count(TaxonomyCategory.id)).where(
                TaxonomyCategory.category_type == cat.category_type,
                TaxonomyCategory.is_active.is_(True),
            )
        ).scalar_one()
        if int(active_count) >= SAFE_ACTIVE_CATEGORY_CAP:
            raise AppError(409, "CATEGORY_LIMIT_EXCEEDED", f"启用类目数量已达安全上限（{SAFE_ACTIVE_CATEGORY_CAP}）。")

    if payload.label is not None:
        cat.label = payload.label.strip()
    if payload.description is not None:
        cat.description = payload.description.strip()
    if payload.sort_order is not None:
        cat.sort_order = payload.sort_order
    if payload.is_active is not None:
        cat.is_active = payload.is_active

    db.commit()
    db.refresh(cat)
    return {"category": serialize_category(cat)}


@router.get("/runtime")
def runtime_settings(settings: Settings = Depends(get_app_settings)) -> dict[str, Any]:
    """只读运行环境状态，绝不返回任何密钥原文或掩码片段。"""
    return {
        "app_env": settings.app_env,
        "decision_engine_mode": settings.effective_decision_engine_mode,
        "requested_decision_engine_mode": settings.decision_engine_mode,
        "typesafe_model_name": settings.typesafe_model_name,
        "hubspot_sync_mode": settings.effective_hubspot_sync_mode,
        "requested_hubspot_sync_mode": settings.hubspot_sync_mode,
        "hubspot_live_writes_enabled": False,
        "has_typesafe_key": settings.has_typesafe_key,
        "has_hubspot_token": settings.has_hubspot_token,
        "max_upload_size_mb": settings.max_upload_size_mb,
        "csv_max_rows_per_import": settings.csv_max_rows_per_import,
        "warnings": settings.degradation_warnings(),
    }


@router.get("/scoring-weights")
def get_scoring_weights(db: Session = Depends(get_db)) -> dict[str, Any]:
    weights = load_scoring_weights(db)
    return {"weights": weights, "defaults": dict(DEFAULT_SCORING_WEIGHTS), "total": sum(weights.values())}


@router.put("/scoring-weights")
def update_scoring_weights(
    payload: ScoringWeightsRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    weights = payload.model_dump()
    total = sum(weights.values())
    if total != 100:
        raise AppError(422, "INVALID_WEIGHTS_SUM", f"五项权重之和必须等于 100（当前为 {total}）。")

    row = db.get(AppSetting, "scoring_weights_json")
    if row is None:
        row = AppSetting(key="scoring_weights_json", value=weights)
        db.add(row)
    else:
        row.value = weights
    db.commit()
    return {"weights": weights, "total": total}
