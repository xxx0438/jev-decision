"""强类型分类输出 Schema（Stage 3）。"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator

MAX_TAXONOMY_OPTIONS = 255
DEFAULT_SIMULATION_CONFIDENCE = 0.84


class InquiryIntent(str, Enum):
    RFQ_QUOTE = "rfq_quote"
    SAMPLE_REQUEST = "sample_request"
    TECHNICAL_INQUIRY = "technical_inquiry"
    SUPPLIER_PARTNERSHIP = "supplier_partnership"
    AFTER_SALES_SUPPORT = "after_sales_support"
    SPAM_OR_IRRELEVANT = "spam_or_irrelevant"
    OTHER = "other"


class CustomerType(str, Enum):
    OEM_MANUFACTURER = "oem_manufacturer"
    DISTRIBUTOR_OR_TRADER = "distributor_or_trader"
    ENGINEERING_BUYER = "engineering_buyer"
    END_USER = "end_user"
    COMPETITOR_OR_VENDOR = "competitor_or_vendor"
    UNKNOWN = "unknown"


class BuyingStage(str, Enum):
    READY_TO_BUY = "ready_to_buy"
    QUOTING_RFQ = "quoting_rfq"
    EVALUATING_OPTIONS = "evaluating_options"
    EARLY_RESEARCH = "early_research"
    NOT_APPLICABLE = "not_applicable"


class Urgency(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class IsIcp(str, Enum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class Priority(str, Enum):
    URGENT = "urgent"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ClassificationResult(BaseModel):
    """所有决策引擎后端必须返回的统一强类型结构。"""

    inquiry_intent: InquiryIntent
    customer_type: CustomerType
    industry: str = Field(min_length=1, max_length=100)
    product_category: str = Field(min_length=1, max_length=100)
    buying_stage: BuyingStage
    urgency: Urgency
    is_icp: IsIcp
    worth_follow_up: bool
    field_confidences: dict[str, float] = Field(default_factory=dict)
    overall_confidence: float = Field(ge=0.0, le=1.0)
    reason_codes: list[str] = Field(default_factory=list)
    engine_name: str = Field(min_length=1, max_length=64)
    model_version: str = Field(min_length=1, max_length=128)
    is_simulation: bool = True
    evaluation_status: str = "unevaluated"
    raw_output: dict[str, Any] = Field(default_factory=dict)

    @field_validator("field_confidences")
    @classmethod
    def _validate_confidences(cls, value: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for k, v in value.items():
            fv = float(v)
            if not (0.0 <= fv <= 1.0):
                raise ValueError(f"field_confidences[{k!r}] must be between 0.0 and 1.0")
            cleaned[str(k)] = round(fv, 4)
        return cleaned

    @field_validator("overall_confidence")
    @classmethod
    def _round_overall(cls, value: float) -> float:
        return round(float(value), 4)
