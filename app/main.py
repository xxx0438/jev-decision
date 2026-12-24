"""FastAPI 应用入口（Inquiry Intelligence）。

运行：
    uvicorn app.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import logging
import os
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.errors import register_exception_handlers
from app.api.routes_analytics import router as analytics_router
from app.api.routes_health import router as health_router
from app.api.routes_inquiries import router as inquiries_router
from app.api.routes_reviews import router as reviews_router
from app.api.routes_settings import router as settings_router
from app.api.routes_sync import router as sync_router
from app.web.routes_pages import router as web_router
from app.web.routes_export_consent import router as export_consent_router
from app.config import get_settings
from app.db.session import create_db_engine, init_database, make_session_factory
from app.logging_config import configure_logging

logger = logging.getLogger("inquiry_intelligence")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    engine = create_db_engine(settings.database_url)
    init_database(engine, seed=True)
    app.state.db_engine = engine
    app.state.session_factory = make_session_factory(engine)
    logger.info("Inquiry Intelligence starting: %s", settings.public_summary())
    # Optional automatic mailbox collection. The thread only acts when the user turned the
    # interval on and the IMAP mailbox is authorized; both are off/absent by default.
    app.state.mailbox_scheduler = None
    if os.environ.get("JEV_MAILBOX_SCHEDULER", "1") != "0":
        from app.services.consented_export import consent_db_key
        from app.services.mailbox_fetch import AutoFetchScheduler

        app.state.mailbox_scheduler = AutoFetchScheduler(
            lambda: consent_db_key(engine),
            lambda: app.state.session_factory,
            get_settings,
        )
        app.state.mailbox_scheduler.start()
    for warning in settings.degradation_warnings():
        logger.warning(warning)
    try:
        yield
    finally:
        if app.state.mailbox_scheduler is not None:
            app.state.mailbox_scheduler.stop()
        engine.dispose()
        app.state.db_engine = None
        app.state.session_factory = None
        logger.info("Inquiry Intelligence stopped")


def create_app() -> FastAPI:
    app = FastAPI(
        title="Inquiry Intelligence",
        version=__version__,
        description="工业询盘智能分拣与 CRM 情报平台（个人使用、非商用）",
        lifespan=lifespan,
    )
    register_exception_handlers(app)
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(inquiries_router, prefix="/api/v1")
    app.include_router(reviews_router, prefix="/api/v1")
    app.include_router(sync_router, prefix="/api/v1")
    app.include_router(analytics_router, prefix="/api/v1")
    app.include_router(settings_router, prefix="/api/v1")
    app.include_router(web_router)
    app.include_router(export_consent_router)
    from app.web.routes_label_return import router as label_return_router

    app.include_router(label_return_router)
    from app.web.routes_feedback import router as feedback_router

    app.include_router(feedback_router)
    from app.web.routes_connections import router as connections_router

    app.include_router(connections_router)

    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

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
