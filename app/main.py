"""FastAPI 应用入口（Stage 0）。

运行：
    uvicorn app.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import __version__
from app.api.routes_health import router as health_router
from app.config import get_settings
from app.logging_config import configure_logging

logger = logging.getLogger("inquiry_intelligence")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    logger.info("Inquiry Intelligence starting: %s", settings.public_summary())
    for warning in settings.degradation_warnings():
        logger.warning(warning)
    yield
    logger.info("Inquiry Intelligence stopped")


def create_app() -> FastAPI:
    app = FastAPI(
        title="Inquiry Intelligence",
        version=__version__,
        description="工业询盘智能分拣与 CRM 情报平台（Stage 0 骨架）",
        lifespan=lifespan,
    )
    app.include_router(health_router, prefix="/api/v1")

    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or f"req-{uuid.uuid4().hex[:8]}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        request_id = getattr(request.state, "request_id", None)
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "服务器内部错误，请稍后重试。",
                    "details": {},
                    "request_id": request_id,
                }
            },
        )

    return app


app = create_app()
