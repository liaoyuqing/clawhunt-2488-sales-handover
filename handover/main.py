"""FastAPI application factory."""

from __future__ import annotations

import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api import router
from .config import Settings, get_settings
from .crm import CrmClient, StubCrmClient
from .crypto import PhoneCipher
from .errors import HandoverError
from .logging_utils import install_secret_masking, register_secret
from .notifications import DbRecordingNotifier, Notifier
from .ports import FixtureDirectory, SourceDirectory


def create_app(
    settings: Settings | None = None,
    *,
    directory: SourceDirectory | None = None,
    notifier: Notifier | None = None,
    crm_client: CrmClient | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    # Every credential this process knows is registered with the log masker
    # before the first request is served, so no log line can echo a secret.
    install_secret_masking()
    register_secret(settings.event_signing_secret)
    register_secret(settings.gateway_token)
    register_secret(settings.phone_key)
    for retired in settings.phone_key_previous:
        register_secret(retired)
    app = FastAPI(title="Sales handover", version="1.0.0")
    app.state.settings = settings
    app.state.cipher = PhoneCipher(settings.phone_key, settings.phone_key_previous)
    # Replay cache for the event entry: signature -> expiry (Unix seconds).
    app.state.seen_event_signatures = {}
    app.state.directory = directory or FixtureDirectory(settings.fixture_dir)
    app.state.notifier = notifier or DbRecordingNotifier()
    app.state.crm_client = crm_client or StubCrmClient(settings.crm_stub_mode)

    @app.exception_handler(HandoverError)
    async def handover_error_handler(_: Request, exc: HandoverError) -> JSONResponse:
        error = {"code": exc.code, "message": exc.message, "details": exc.details}
        return JSONResponse(status_code=exc.status_code, content={"error": error})

    app.include_router(router)
    return app


# uvicorn entry point: handover.main:app
app = create_app() if os.environ.get("HANDOVER_DATABASE_URL") else None
