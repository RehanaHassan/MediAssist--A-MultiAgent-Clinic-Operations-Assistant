"""App factory. Run with: uvicorn mediassist.main:create_app --factory --reload"""

import logging
import time
import uuid
from collections.abc import Sequence
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from mediassist import __version__
from mediassist import appointments_agent, clinical_info_agent, soap_draft
from mediassist import llm as llm_layer
from mediassist.accounts import AccountService, FirebaseAccounts
from mediassist.activity_log import ActivityLogHook
from mediassist.api import activity_log as activity_log_routes
from mediassist.api import appointments as appointment_routes
from mediassist.api import auth as auth_routes
from mediassist.api import chat as chat_routes
from mediassist.api import health
from mediassist.api import patients as patient_routes
from mediassist.api import profile as profile_routes
from mediassist.api import reference_documents as reference_document_routes
from mediassist.api import scheduling
from mediassist.api import leave as leave_routes
from mediassist.api import staff as staff_routes
from mediassist.api import visit_notes as visit_note_routes
from mediassist.appointments import AppointmentHook
from mediassist.auth import FirebaseTokenVerifier, TokenVerifier
from mediassist.chat import ChatAgent, ChatService
from mediassist.clock import ClinicClock
from mediassist.config import Settings, get_settings
from mediassist.db import build_engine, build_session_factory, init_db
from mediassist.llm import LLMFactory
from mediassist.logging import configure_logging
from mediassist.notifications import ClinicContact, EmailWorker, Mailer, NotificationHook, build_mailer
from mediassist.reference_documents import E5Embedder, Embedder, ReferenceIndex
from mediassist.visit_notes import VisitNoteApprovals

log = logging.getLogger("mediassist")


def create_app(
    settings: Settings | None = None,
    token_verifier: TokenVerifier | None = None,
    appointment_hooks: Sequence[AppointmentHook] = (),
    mailer: Mailer | None = None,
    accounts: AccountService | None = None,
    llm: LLMFactory | None = None,
    embedder: Embedder | None = None,
) -> FastAPI:
    """Build the app. Tests pass fakes for the external services (token verifier,
    mailer, Firebase accounts, the LLM chain, the embedding model).

    Every Appointment change is recorded in the Activity Log and queues its
    Notification Email; extra `appointment_hooks` run after those on every change."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = build_engine(settings.database_url)
    init_db(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if settings.email_worker_enabled:
            email_worker.start()
        yield
        email_worker.stop()
        app.state.chat.close()
        app.state.reference_index.close()
        engine.dispose()

    app = FastAPI(title="MediAssist", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    app.state.clock = ClinicClock(settings.clinic_timezone)
    app.state.token_verifier = token_verifier or FirebaseTokenVerifier(settings.firebase_service_account_path)
    app.state.accounts = accounts or FirebaseAccounts(settings.firebase_service_account_path)
    app.state.llm = llm or LLMFactory.from_settings(settings)
    if mailer is None:
        password = settings.gmail_app_password.get_secret_value() if settings.gmail_app_password else None
        mailer = build_mailer(settings.gmail_address, password, settings.clinic_name)
    email_worker = EmailWorker(
        app.state.session_factory,
        mailer,
        ClinicContact(settings.clinic_name, settings.clinic_phone),
        clock=lambda: app.state.clock,
        poll_seconds=settings.email_poll_seconds,
    )
    app.state.email_worker = email_worker
    app.state.appointment_hooks = [ActivityLogHook(), NotificationHook(email_worker.wake), *appointment_hooks]
    app.state.visit_note_approvals = VisitNoteApprovals()
    # The search index over Reference Documents only: Visit Notes never go in (ADR 0004)
    app.state.reference_index = ReferenceIndex(settings.chroma_path, embedder or E5Embedder())
    # Specialist agents the chat coordinator routes to.
    app.state.chat_agents: list[ChatAgent] = [appointments_agent.AGENT, clinical_info_agent.AGENT, soap_draft.AGENT]
    app.state.chat = ChatService(app, settings.database_path)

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
    app.include_router(profile_routes.router)
    app.include_router(scheduling.router)
    app.include_router(appointment_routes.router)
    app.include_router(patient_routes.router)
    app.include_router(staff_routes.router)
    app.include_router(leave_routes.router)
    app.include_router(activity_log_routes.router)
    app.include_router(visit_note_routes.router)
    app.include_router(chat_routes.router)
    app.include_router(reference_document_routes.router)
    appointment_routes.register_error_handler(app)
    patient_routes.register_error_handler(app)
    staff_routes.register_error_handlers(app)
    leave_routes.register_error_handler(app)
    chat_routes.register_error_handler(app)
    reference_document_routes.register_error_handler(app)
    llm_layer.register_error_handler(app)

    log.info(
        "app_started",
        extra={
            "env": settings.app_env,
            "database": str(settings.database_path),
            "llm_chain": app.state.llm.labels,
            "eval_cache": app.state.llm.eval_cache is not None,
        },
    )
    return app
