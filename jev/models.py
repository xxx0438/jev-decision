"""Schema definitions, strict enums, and common decision envelope for Jev."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List

from .categories import INDUSTRIES, PRODUCT_CATEGORIES
from .quote_questions import QUESTION_LANGUAGES
from .quote_rules import FIELD_SOURCES, IMPORTANCE, QUOTE_FIELDS, QUOTE_REASONS, QUOTE_STATUSES, RULES

SCHEMA_VERSION = "1.0.0"
EVALUATION_STATUS_DEFAULT = "未评测"


class Scenario(str, Enum):
    INQUIRY_TRIAGE = "inquiry_triage"
    INQUIRY_CLASSIFICATION = "inquiry_classification"
    LEAD_QUALIFICATION = "lead_qualification"
    ROUTING = "routing"
    AGENT_DECISION = "agent_decision"
    CONTENT_MODERATION = "content_moderation"
    SEARCH_RAG = "search_rag"
    USER_BEHAVIOR = "user_behavior"
    WORKFLOW_BRANCH = "workflow_branch"


class BackendName(str, Enum):
    HEURISTIC = "heuristic"
    MOCK_EXAMPLE = "mock_example"
    LLM = "llm"


class EngineMode(str, Enum):
    OFFLINE_DETERMINISTIC = "offline_deterministic"
    DEMO_EXAMPLE = "demo_example"
    LLM_API = "llm_api"


# Shared enums
class TriState(str, Enum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class IntentLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"


class UrgencyLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class PriorityLevel(str, Enum):
    URGENT = "urgent"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# 1. inquiry_triage enums
class InquiryNextBranch(str, Enum):
    SALES_FOLLOW_UP = "sales_follow_up"
    NURTURE = "nurture"
    REQUEST_MORE_INFO = "request_more_info"
    HUMAN_REVIEW = "human_review"
    DISCARD_SPAM = "discard_spam"


class InquiryType(str, Enum):
    RFQ_QUOTE = "rfq_quote"
    TECHNICAL_QUESTION = "technical_question"
    PARTNERSHIP_OR_VENDOR_PITCH = "partnership_or_vendor_pitch"
    SUPPORT = "support"
    SPAM = "spam"
    OTHER = "other"


# 2. lead_qualification enums
class IcpSegment(str, Enum):
    HEAVY_EQUIPMENT = "heavy_equipment"
    INDUSTRIAL_MACHINERY = "industrial_machinery"
    CNC_MACHINING = "cnc_machining"
    PRECISION_PARTS = "precision_parts"
    INJECTION_MOLDING = "injection_molding"
    SHEET_METAL = "sheet_metal"
    NON_ICP = "non_icp"
    UNKNOWN = "unknown"


class LeadRecommendedAction(str, Enum):
    IMMEDIATE_OUTREACH = "immediate_outreach"
    QUALIFY_MORE = "qualify_more"
    NURTURE = "nurture"
    DISQUALIFY = "disqualify"


# 3. routing enums
class RoutingTargetType(str, Enum):
    LLM_FAST = "llm_fast"
    LLM_REASONING = "llm_reasoning"
    RULE_SERVICE = "rule_service"
    HUMAN_QUEUE = "human_queue"
    TOOL_WORKER = "tool_worker"


class RoutingTargetNode(str, Enum):
    FAST_LOCAL_RULES = "fast_local_rules"
    STANDARD_LLM_NODE = "standard_llm_node"
    REASONING_LLM_NODE = "reasoning_llm_node"
    SPECIALIST_SERVICE = "specialist_service"
    HUMAN_REVIEW_DESK = "human_review_desk"


class ExecutionTier(str, Enum):
    TIER_0_RULE = "tier_0_rule"
    TIER_1_FAST = "tier_1_fast"
    TIER_2_STANDARD = "tier_2_standard"
    TIER_3_HEAVY = "tier_3_heavy"
    TIER_HUMAN = "tier_human"


# 4. agent_decision enums
class AgentNextAction(str, Enum):
    CALL_TOOL = "call_tool"
    RETRY = "retry"
    ESCALATE = "escalate"
    REQUEST_HUMAN_APPROVAL = "request_human_approval"
    RESPOND_DIRECTLY = "respond_directly"
    ABORT = "abort"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RetryStrategy(str, Enum):
    NONE = "none"
    IMMEDIATE = "immediate"
    EXPONENTIAL_BACKOFF = "exponential_backoff"


class ToolCategory(str, Enum):
    NONE = "none"
    READ_ONLY = "read_only"
    WRITE_INTERNAL = "write_internal"
    EXTERNAL_ACTION = "external_action"


# 5. content_moderation enums
class ModerationVerdict(str, Enum):
    ALLOW = "allow"
    FLAG_FOR_REVIEW = "flag_for_review"
    BLOCK = "block"


class RiskCategory(str, Enum):
    NONE = "none"
    SPAM = "spam"
    PHISHING_SCAM = "phishing_scam"
    HARASSMENT_ABUSE = "harassment_abuse"
    ILLEGAL_OR_REGULATED = "illegal_or_regulated"
    PII_LEAK = "pii_leak"
    PROMPT_INJECTION = "prompt_injection"


class SeverityLevel(str, Enum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


# 6. search_rag enums
class RagRelevance(str, Enum):
    RELEVANT = "relevant"
    PARTIALLY_RELEVANT = "partially_relevant"
    IRRELEVANT = "irrelevant"


class ClaimSupport(str, Enum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    CONTRADICTED = "contradicted"
    NOT_ENOUGH_INFO = "not_enough_info"


class RagSufficiency(str, Enum):
    SUFFICIENT = "sufficient"
    NEEDS_MORE_RETRIEVAL = "needs_more_retrieval"
    DISCARD = "discard"


# 7. user_behavior enums
class ComplaintUrgencyLevel(str, Enum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class UserIntervention(str, Enum):
    NONE = "none"
    SALES_ASSIST = "sales_assist"
    RETENTION_OUTREACH = "retention_outreach"
    URGENT_SUPPORT_ESCALATION = "urgent_support_escalation"


# 8. workflow_branch enums
class WorkflowBranchName(str, Enum):
    AUTO_APPROVE = "auto_approve"
    SEND_QUOTE_PREP = "send_quote_prep"
    REQUEST_MISSING_INFO = "request_missing_info"
    HUMAN_REVIEW = "human_review"
    NURTURE_SEQUENCE = "nurture_sequence"
    ESCALATE_OPS = "escalate_ops"
    CLOSE_ARCHIVE = "close_archive"


class BlockingState(str, Enum):
    NONE = "none"
    MISSING_DATA = "missing_data"
    APPROVAL_REQUIRED = "approval_required"
    RISK_HOLD = "risk_hold"
    TERMINAL = "terminal"


class ReasonCode(str, Enum):
    # Inquiry triage & Lead qualification
    ICP_INDUSTRY_MATCH = "ICP_INDUSTRY_MATCH"
    ICP_EXPORT_SUPPLIER_SIGNAL = "ICP_EXPORT_SUPPLIER_SIGNAL"
    NON_ICP_INDUSTRY = "NON_ICP_INDUSTRY"
    INSUFFICIENT_ICP_DATA = "INSUFFICIENT_ICP_DATA"
    RFQ_KEYWORDS_PRESENT = "RFQ_KEYWORDS_PRESENT"
    TECH_SPECS_OR_DRAWING_ATTACHED = "TECH_SPECS_OR_DRAWING_ATTACHED"
    TECHNICAL_QUESTION_DETECTED = "TECHNICAL_QUESTION_DETECTED"
    SUPPORT_ISSUE_DETECTED = "SUPPORT_ISSUE_DETECTED"
    VENDOR_PITCH_OR_PARTNERSHIP = "VENDOR_PITCH_OR_PARTNERSHIP"
    SPAM_SIGNAL_DETECTED = "SPAM_SIGNAL_DETECTED"
    URGENT_DEADLINE_SIGNAL = "URGENT_DEADLINE_SIGNAL"
    CRM_STAGE_ACTIVE = "CRM_STAGE_ACTIVE"
    CRM_MISSING_CONTACT_OR_MATCH_UNCERTAIN = "CRM_MISSING_CONTACT_OR_MATCH_UNCERTAIN"
    HIGH_BUYING_INTENT = "HIGH_BUYING_INTENT"
    MEDIUM_BUYING_INTENT = "MEDIUM_BUYING_INTENT"
    LOW_BUYING_INTENT = "LOW_BUYING_INTENT"
    NO_BUYING_INTENT = "NO_BUYING_INTENT"

    # Routing
    SIMPLE_DETERMINISTIC_REQUEST = "SIMPLE_DETERMINISTIC_REQUEST"
    HIGH_COMPLEXITY_REASONING = "HIGH_COMPLEXITY_REASONING"
    TOOL_EXECUTION_REQUIRED = "TOOL_EXECUTION_REQUIRED"
    SENSITIVE_OR_COMPLIANCE_ROUTE = "SENSITIVE_OR_COMPLIANCE_ROUTE"
    LOW_LATENCY_BUDGET = "LOW_LATENCY_BUDGET"
    STANDARD_LLM_TASK = "STANDARD_LLM_TASK"

    # Agent decision
    EXTERNAL_SIDE_EFFECT_APPROVAL = "EXTERNAL_SIDE_EFFECT_APPROVAL"
    TRANSIENT_ERROR_RETRYABLE = "TRANSIENT_ERROR_RETRYABLE"
    MAX_RETRIES_EXCEEDED = "MAX_RETRIES_EXCEEDED"
    FATAL_OR_POLICY_ERROR = "FATAL_OR_POLICY_ERROR"
    MISSING_TOOL_DATA = "MISSING_TOOL_DATA"
    CONTEXT_SUFFICIENT_FOR_DIRECT_ANSWER = "CONTEXT_SUFFICIENT_FOR_DIRECT_ANSWER"

    # Content moderation
    CLEAN_BUSINESS_CONTENT = "CLEAN_BUSINESS_CONTENT"
    UNSOLICITED_PROMO_OR_SPAM = "UNSOLICITED_PROMO_OR_SPAM"
    PHISHING_OR_SCAM_PATTERN = "PHISHING_OR_SCAM_PATTERN"
    ABUSE_OR_HARASSMENT_PATTERN = "ABUSE_OR_HARASSMENT_PATTERN"
    PII_EXPOSURE_DETECTED = "PII_EXPOSURE_DETECTED"
    PROMPT_INJECTION_DETECTED = "PROMPT_INJECTION_DETECTED"
    ILLEGAL_OR_REGULATED_CONTENT = "ILLEGAL_OR_REGULATED_CONTENT"

    # Search & RAG
    HIGH_LEXICAL_OVERLAP = "HIGH_LEXICAL_OVERLAP"
    LOW_LEXICAL_OVERLAP = "LOW_LEXICAL_OVERLAP"
    CLAIM_DIRECTLY_SUPPORTED = "CLAIM_DIRECTLY_SUPPORTED"
    CLAIM_PARTIALLY_SUPPORTED = "CLAIM_PARTIALLY_SUPPORTED"
    CLAIM_CONTRADICTED = "CLAIM_CONTRADICTED"
    EVIDENCE_INSUFFICIENT = "EVIDENCE_INSUFFICIENT"

    # User behavior
    CHURN_CANCELLATION_SIGNAL = "CHURN_CANCELLATION_SIGNAL"
    INACTIVE_ACCOUNT_SIGNAL = "INACTIVE_ACCOUNT_SIGNAL"
    PRICING_OR_QUOTE_ACTIVITY = "PRICING_OR_QUOTE_ACTIVITY"
    COMPLAINT_ESCALATION_SIGNAL = "COMPLAINT_ESCALATION_SIGNAL"
    HEALTHY_ENGAGEMENT_SIGNAL = "HEALTHY_ENGAGEMENT_SIGNAL"

    # Workflow branch
    ALL_PREREQUISITES_MET = "ALL_PREREQUISITES_MET"
    MISSING_REQUIRED_FIELDS = "MISSING_REQUIRED_FIELDS"
    MANUAL_APPROVAL_REQUIRED = "MANUAL_APPROVAL_REQUIRED"
    RISK_OR_COMPLIANCE_HOLD = "RISK_OR_COMPLIANCE_HOLD"
    QUOTE_READY_FOR_PREP = "QUOTE_READY_FOR_PREP"
    OPS_ESCALATION_TRIGGERED = "OPS_ESCALATION_TRIGGERED"
    TERMINAL_STATE_ARCHIVE = "TERMINAL_STATE_ARCHIVE"
    NURTURE_ELIGIBLE = "NURTURE_ELIGIBLE"

    # Demo / fallback
    DEMO_EXAMPLE_PRESET = "DEMO_EXAMPLE_PRESET"

    # InquiryOS classification
    INQUIRYOS_RULE_CLASSIFICATION = "INQUIRYOS_RULE_CLASSIFICATION"
    PROBABILITIES_UNAVAILABLE = "PROBABILITIES_UNAVAILABLE"
    INQUIRYOS_DIMENSION_UNKNOWN = "INQUIRYOS_DIMENSION_UNKNOWN"


def _enum_values(enum_cls: type[Enum]) -> List[str]:
    return [member.value for member in enum_cls]


# Decision fields that Jev's own rules fill in for every backend (jev.quote_readiness). A model is
# never asked for them. They are optional so that decisions stored by older versions stay valid.
RULE_COMPUTED_FIELDS = ("missing_fields", "quote_readiness")
_QUOTE_SCHEMA: Dict[str, Dict[str, Any]] = {
    "missing_fields": {
        "type": "list",
        "optional": True,
        "items": {
            "type": "object",
            "fields": {
                "field": {"type": "enum", "enum": list(QUOTE_FIELDS)},
                "importance": {"type": "enum", "enum": list(IMPORTANCE)},
                "why_it_matters": {"type": "str"},
                "suggested_question": {"type": "str"},
                # Rows of the buyer's parts list without this value, when other rows have it.
                "incomplete_rows": {"type": "int", "min": 1, "optional": True},
            },
        },
    },
    "quote_readiness": {
        "type": "object",
        "optional": True,
        "fields": {
            "status": {"type": "enum", "enum": list(QUOTE_STATUSES)},
            "score": {"type": "int", "min": 0, "max": 100},
            "reasons": {"type": "list", "items": {"type": "enum", "enum": list(QUOTE_REASONS)}},
            "rule_set": {"type": "enum", "enum": list(RULES), "nullable": True},
            "provided_fields": {
                "type": "list",
                "items": {
                    "type": "object",
                    "fields": {
                        "field": {"type": "enum", "enum": list(QUOTE_FIELDS)},
                        "sources": {"type": "list", "items": {"type": "enum", "enum": list(FIELD_SOURCES)}},
                    },
                },
            },
            "question_language": {"type": "enum", "enum": list(QUESTION_LANGUAGES)},
        },
    },
}

SCENARIO_SCHEMAS: Dict[str, Dict[str, Any]] = {
    Scenario.INQUIRY_TRIAGE.value: {
        "description": "询盘/RFQ 邮件与 CRM 记录分拣（v1 核心功能），并给出缺失信息与可报价状态",
        "fields": {
            "is_icp": {"type": "enum", "enum": _enum_values(TriState)},
            "intent_level": {"type": "enum", "enum": _enum_values(IntentLevel)},
            "urgency": {"type": "enum", "enum": _enum_values(UrgencyLevel)},
            "worth_follow_up": {"type": "bool"},
            "next_branch": {"type": "enum", "enum": _enum_values(InquiryNextBranch)},
            "inquiry_type": {"type": "enum", "enum": _enum_values(InquiryType)},
            "priority": {"type": "enum", "enum": _enum_values(PriorityLevel)},
            **_QUOTE_SCHEMA,
        },
    },
    Scenario.LEAD_QUALIFICATION.value: {
        "description": "客户线索筛选：ICP 匹配、采购意向强弱、是否值得跟进",
        "fields": {
            "is_icp": {"type": "enum", "enum": _enum_values(TriState)},
            "icp_segment": {"type": "enum", "enum": _enum_values(IcpSegment)},
            "purchase_intent": {"type": "enum", "enum": _enum_values(IntentLevel)},
            "worth_follow_up": {"type": "bool"},
            "recommended_action": {"type": "enum", "enum": _enum_values(LeadRecommendedAction)},
            "priority": {"type": "enum", "enum": _enum_values(PriorityLevel)},
        },
    },
    Scenario.ROUTING.value: {
        "description": "智能路由：决定请求交给哪个模型、服务或执行节点",
        "fields": {
            "target_type": {"type": "enum", "enum": _enum_values(RoutingTargetType)},
            "target_node": {"type": "enum", "enum": _enum_values(RoutingTargetNode)},
            "execution_tier": {"type": "enum", "enum": _enum_values(ExecutionTier)},
            "requires_fallback": {"type": "bool"},
            "timeout_ms": {"type": "int", "min": 500, "max": 120000},
        },
    },
    Scenario.AGENT_DECISION.value: {
        "description": "Agent 决策：判断是否调用工具、重试、升级或请求人工审批",
        "fields": {
            "next_action": {"type": "enum", "enum": _enum_values(AgentNextAction)},
            "requires_human_approval": {"type": "bool"},
            "risk_level": {"type": "enum", "enum": _enum_values(RiskLevel)},
            "retry_strategy": {"type": "enum", "enum": _enum_values(RetryStrategy)},
            "recommended_tool_category": {"type": "enum", "enum": _enum_values(ToolCategory)},
        },
    },
    Scenario.CONTENT_MODERATION.value: {
        "description": "内容审核：垃圾信息、违规信息与风险类别判定",
        "fields": {
            "verdict": {"type": "enum", "enum": _enum_values(ModerationVerdict)},
            "is_spam": {"type": "bool"},
            "is_violation": {"type": "bool"},
            "risk_category": {"type": "enum", "enum": _enum_values(RiskCategory)},
            "severity": {"type": "enum", "enum": _enum_values(SeverityLevel)},
        },
    },
    Scenario.SEARCH_RAG.value: {
        "description": "搜索与 RAG：检索结果相关性与文档是否支持某项结论",
        "fields": {
            "relevance": {"type": "enum", "enum": _enum_values(RagRelevance)},
            "claim_support": {"type": "enum", "enum": _enum_values(ClaimSupport)},
            "should_cite": {"type": "bool"},
            "sufficiency": {"type": "enum", "enum": _enum_values(RagSufficiency)},
        },
    },
    Scenario.USER_BEHAVIOR.value: {
        "description": "用户行为分析：流失风险、购买意向、投诉紧急程度评分",
        "fields": {
            "churn_risk_score": {"type": "int", "min": 0, "max": 100},
            "churn_risk_level": {"type": "enum", "enum": _enum_values(RiskLevel)},
            "purchase_intent_score": {"type": "int", "min": 0, "max": 100},
            "purchase_intent_level": {"type": "enum", "enum": _enum_values(IntentLevel)},
            "complaint_urgency_score": {"type": "int", "min": 0, "max": 100},
            "complaint_urgency_level": {"type": "enum", "enum": _enum_values(ComplaintUrgencyLevel)},
            "recommended_intervention": {"type": "enum", "enum": _enum_values(UserIntervention)},
        },
    },
    Scenario.WORKFLOW_BRANCH.value: {
        "description": "自动化工作流：根据状态决定进入哪个工作流分支",
        "fields": {
            "branch": {"type": "enum", "enum": _enum_values(WorkflowBranchName)},
            "can_auto_proceed": {"type": "bool"},
            "blocking_state": {"type": "enum", "enum": _enum_values(BlockingState)},
            "next_sla_hours": {"type": "int", "min": 1, "max": 720},
        },
    },
}



SCENARIO_SCHEMAS["inquiry_classification"] = {
    "description": (
        "InquiryOS 工业询盘多维分类：询盘类型、客户类型、行业、产品大类、采购阶段、"
        "采购意向分 1-5、紧急度分 1-5、是否垃圾邮件、缺失信息与可报价状态；同时保留 inquiry_triage 原始结论"
    ),
    "fields": {
        "inquiry_type": {"type": "enum", "enum": [
            "rfq", "product_inquiry", "quote_follow_up", "order_status", "delivery_inquiry",
            "technical_support", "partnership", "marketing", "spam", "other", "unknown"]},
        "customer_type": {"type": "enum", "enum": [
            "manufacturer", "distributor", "trading_company", "end_user", "procurement_agent",
            "service_provider", "other", "unknown"]},
        "industry": {"type": "enum", "enum": list(INDUSTRIES)},
        "product_category": {"type": "enum", "enum": list(PRODUCT_CATEGORIES)},
        "buying_stage": {"type": "enum", "enum": [
            "early_research", "comparing_suppliers", "requesting_quotation", "negotiation",
            "ready_to_order", "existing_order", "after_sales", "unknown"]},
        "purchase_intent_score": {"type": "int", "min": 1, "max": 5},
        "urgency_score": {"type": "int", "min": 1, "max": 5},
        "is_spam": {"type": "bool"},
        "probabilities_available": {"type": "bool"},
        "triage_inquiry_type": {"type": "enum", "enum": _enum_values(InquiryType)},
        "triage_next_branch": {"type": "enum", "enum": _enum_values(InquiryNextBranch)},
        "triage_priority": {"type": "enum", "enum": _enum_values(PriorityLevel)},
        **_QUOTE_SCHEMA,
    },
}

VALID_REASON_CODES = set(_enum_values(ReasonCode))
VALID_SCENARIOS = set(SCENARIO_SCHEMAS.keys())
VALID_BACKENDS = set(_enum_values(BackendName))
VALID_MODES = set(_enum_values(EngineMode))


def get_schema_registry() -> Dict[str, Any]:
    """Return a JSON-serializable schema registry for envelope and all scenarios."""
    return {
        "schema_version": SCHEMA_VERSION,
        "envelope": {
            "schema_version": {"type": "str", "const": SCHEMA_VERSION},
            "scenario": {"type": "enum", "enum": sorted(VALID_SCENARIOS)},
            "decision_id": {"type": "str"},
            "decision": {"type": "object", "note": "Scenario-specific fixed fields"},
            "confidence": {"type": "float", "min": 0.0, "max": 1.0},
            "reason_codes": {"type": "list[enum]", "enum": sorted(VALID_REASON_CODES)},
            "engine": {
                "type": "object",
                "fields": {
                    "backend": {"type": "enum", "enum": sorted(VALID_BACKENDS)},
                    "mode": {"type": "enum", "enum": sorted(VALID_MODES)},
                    "model": {"type": "str|null"},
                    "fallback_from": {"type": "str|null"},
                },
            },
            "evaluated": {"type": "bool"},
            "evaluation_status": {"type": "str"},
        },
        "scenarios": SCENARIO_SCHEMAS,
    }
