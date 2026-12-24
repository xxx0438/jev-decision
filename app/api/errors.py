"""统一 API 业务异常与标准错误体。"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.services.decision.base import DecisionEngineConfigError, DecisionEngineError


class AppError(Exception):
    """可预期业务异常，统一渲染为标准 JSON 错误体。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def error_payload(
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        }
    }


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message, exc.details, request_id),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        return JSONResponse(
            status_code=422,
            content=error_payload(
                "VALIDATION_ERROR",
                "请求参数校验失败。",
                {"errors": exc.errors()},
                request_id,
            ),
        )

    @app.exception_handler(DecisionEngineError)
    async def handle_decision_engine_error(request: Request, exc: DecisionEngineError) -> JSONResponse:
        # 例如 typesafe_jev 配置了密钥但缺少 pydantic-ai-slim[typesafe]：返回明确错误而不是 500。
        request_id = getattr(request.state, "request_id", None)
        is_config = isinstance(exc, DecisionEngineConfigError)
        return JSONResponse(
            status_code=503 if is_config else 502,
            content=error_payload(
                "DECISION_ENGINE_NOT_AVAILABLE" if is_config else "DECISION_ENGINE_ERROR",
                f"决策引擎不可用：{exc}",
                {},
                request_id,
            ),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        detail = exc.detail
        if isinstance(detail, dict) and "error" in detail:
            return JSONResponse(status_code=exc.status_code, content=detail)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                f"HTTP_{exc.status_code}",
                str(detail),
                {},
                request_id,
            ),
        )
