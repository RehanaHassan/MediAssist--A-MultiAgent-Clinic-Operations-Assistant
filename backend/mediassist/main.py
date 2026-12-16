"""App factory. Run with: uvicorn mediassist.main:create_app --factory --reload"""

import logging
import time
import uuid
from collections.abc import Sequence
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from mediassist import __version__
from mediassist.activity_log import ActivityLogHook
from mediassist.api import activity_log as activity_log_routes
from mediassist.api import appointments as appointment_routes
from mediassist.api import auth as auth_routes
from mediassist.api import health
from mediassist.api import scheduling
from mediassist.appointments import AppointmentHook
from mediassist.auth import FirebaseTokenVerifier, TokenVerifier
from mediassist.clock import ClinicClock
from mediassist.config import Settings, get_settings
from mediassist.db import build_engine, build_session_factory, init_db
from mediassist.logging import configure_logging

log = logging.getLogger("mediassist")


def create_app(
    settings: Settings | None = None,
    token_verifier: TokenVerifier | None = None,
    appointment_hooks: Sequence[AppointmentHook] = (),
) -> FastAPI:
    """Build the app. Tests pass fakes for the external services (here: the token verifier).

    Every Appointment change is recorded in the Activity Log; `appointment_hooks`
    run after that on every change (Notification Emails in MA-09)."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = build_engine(settings.database_url)
    init_db(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(title="MediAssist", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    app.state.clock = ClinicClock(settings.clinic_timezone)
    app.state.token_verifier = token_verifier or FirebaseTokenVerifier(settings.firebase_service_account_path)
    app.state.appointment_hooks = [ActivityLogHook(), *appointment_hooks]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        start = time.perf_counter()
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        log.info(
            "request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )
        return response

    app.include_router(health.router)
    app.include_router(auth_routes.router)
    app.include_router(scheduling.router)
    app.include_router(appointment_routes.router)
    app.include_router(activity_log_routes.router)
    appointment_routes.register_error_handler(app)

    log.info("app_started", extra={"env": settings.app_env, "database": str(settings.database_path)})
    return app
