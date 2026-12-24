"""TypeSafe (Jev) 决策引擎适配器（Stage 3）。

- 动态注入当前启用的 industry 与 product_category 选项（校验 <= 255 上限）。
- 送入前对超长正文做安全截断。
- 支持注入 runner / stub 用于无真实 API Key 环境下的自动化契约测试。
- 无真实 Key 且未注入 stub 时显式抛 DecisionEngineConfigError，绝不静默假装已调用云端模型。
"""

from __future__ import annotations

from typing import Any, Callable

from app.schemas.classification import (
    BuyingStage,
    ClassificationResult,
    CustomerType,
    InquiryIntent,
    IsIcp,
    Urgency,
)
from app.services.decision.base import (
    DecisionContext,
    DecisionEngine,
    DecisionEngineConfigError,
    DecisionEngineError,
    ensure_allowed_code,
    truncate_for_decision,
    validate_taxonomy_options,
)

TypeSafeRunner = Callable[[dict[str, Any]], dict[str, Any]]


class TypeSafeJevAdapter(DecisionEngine):
    engine_name = "typesafe_jev"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str = "typesafe:jev-latest",
        timeout_seconds: float = 30.0,
        runner: TypeSafeRunner | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip() or None
        self._model_name = model_name
        self._timeout_seconds = timeout_seconds
        self._runner = runner

    def build_request_payload(self, ctx: DecisionContext) -> dict[str, Any]:
        """构造包含动态类目枚举与截断正文的强类型请求契约。"""
        industries = validate_taxonomy_options(ctx.industry_options, kind="industry")
        products = validate_taxonomy_options(ctx.product_category_options, kind="product_category")
        subject, body, was_truncated = truncate_for_decision(ctx.subject, ctx.body_text)
        return {
            "model": self._model_name,
            "timeout_seconds": self._timeout_seconds,
            "input": {
                "subject": subject,
                "body_text": body,
                "sender_email": ctx.sender_email,
                "sender_domain": ctx.sender_domain,
                "is_free_email": ctx.is_free_email,
                "company_name": ctx.company_name,
                "was_truncated": was_truncated,
            },
            "schema": {
                "inquiry_intent": [e.value for e in InquiryIntent],
                "customer_type": [e.value for e in CustomerType],
                "industry": [{"code": o.code, "label": o.label, "description": o.description} for o in industries],
                "product_category": [{"code": o.code, "label": o.label, "description": o.description} for o in products],
                "buying_stage": [e.value for e in BuyingStage],
                "urgency": [e.value for e in Urgency],
                "is_icp": [e.value for e in IsIcp],
            },
        }

    def _invoke_pydantic_ai(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            raise DecisionEngineConfigError("TYPESAFE_API_KEY is required for live typesafe_jev calls.")
        try:
            from pydantic_ai import Agent  # type: ignore[import-not-found]
            from pydantic_ai.models.typesafe import TypeSafeModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise DecisionEngineConfigError(
                "pydantic-ai-slim[typesafe] is not installed; install it or use mock/local_jev mode."
            ) from exc

        model = TypeSafeModel(self._model_name.replace("typesafe:", ""), api_key=self._api_key)
        agent = Agent(model=model, output_type=ClassificationResult)
        prompt = f"Classify this B2B manufacturing inquiry according to the provided taxonomy: {payload}"
        run_result = agent.run_sync(prompt)
        data = run_result.output.model_dump()
        data["model_version"] = getattr(run_result, "model_name", None) or self._model_name
        return data

    def classify(self, ctx: DecisionContext) -> ClassificationResult:
        payload = self.build_request_payload(ctx)
        if self._runner is not None:
            raw = self._runner(payload)
        else:
            raw = self._invoke_pydantic_ai(payload)

        if not isinstance(raw, dict):
            raise DecisionEngineError("TypeSafe runner must return a dict payload.")

        industry = ensure_allowed_code(str(raw.get("industry", "unknown")), ctx.industry_options)
        product = ensure_allowed_code(str(raw.get("product_category", "unknown")), ctx.product_category_options)
        model_version = str(raw.get("model_version") or self._model_name)
        field_conf = raw.get("field_confidences") or {}
        overall = raw.get("overall_confidence")
        if overall is None:
            overall = sum(field_conf.values()) / len(field_conf) if field_conf else 0.75

        return ClassificationResult(
            inquiry_intent=InquiryIntent(raw["inquiry_intent"]),
            customer_type=CustomerType(raw["customer_type"]),
            industry=industry,
            product_category=product,
            buying_stage=BuyingStage(raw["buying_stage"]),
            urgency=Urgency(raw["urgency"]),
            is_icp=IsIcp(raw.get("is_icp", "unknown")),
            worth_follow_up=bool(raw.get("worth_follow_up", True)),
            field_confidences=field_conf,
            overall_confidence=float(overall),
            reason_codes=list(raw.get("reason_codes", [])),
            engine_name=self.engine_name,
            model_version=model_version,
            is_simulation=bool(raw.get("is_simulation", self._runner is not None)),
            evaluation_status=str(raw.get("evaluation_status", "unevaluated")),
            raw_output={"response": raw, "was_truncated": payload["input"]["was_truncated"]},
        )
