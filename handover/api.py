"""HTTP routes for the handover module."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Query, Request, Response

from .config import Settings
from .crm import CrmClient
from .crypto import PhoneCipher
from .db import get_session_factory
from .errors import UnauthenticatedError
from .notifications import Notifier
from .ports import SourceDirectory
from .schemas import (
    CancelRequest,
    ClaimRequest,
    EventEnvelope,
    EventResponse,
    HandoverListOut,
    HandoverOut,
    IntakeRequest,
    PhoneOut,
    ReturnRequest,
)
from .security import Actor, actor_from_headers
from .service import EventRequest, HandoverService

router = APIRouter()

HEADER_SERVICE_TOKEN = "x-service-token"


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_actor(request: Request) -> Actor:
    return actor_from_headers(request.app.state.settings, request.headers)


def get_cipher(request: Request) -> PhoneCipher:
    return request.app.state.cipher


def get_directory(request: Request) -> SourceDirectory:
    return request.app.state.directory


def get_notifier(request: Request) -> Notifier:
    return request.app.state.notifier


def get_crm_client(request: Request) -> CrmClient:
    return request.app.state.crm_client


def get_service(
    request: Request,
    directory: SourceDirectory = Depends(get_directory),
    cipher: PhoneCipher = Depends(get_cipher),
    notifier: Notifier = Depends(get_notifier),
    crm_client: CrmClient = Depends(get_crm_client),
) -> Iterator[HandoverService]:
    session = get_session_factory()()
    try:
        yield HandoverService(
            session,
            directory=directory,
            cipher=cipher,
            notifier=notifier,
            crm_client=crm_client,
        )
    finally:
        session.close()


def require_service_token(request: Request) -> None:
    """Event ingestion is a service-to-service call, not a user call."""

    settings: Settings = request.app.state.settings
    expected = settings.event_token
    if not expected:
        raise UnauthenticatedError(
            "HANDOVER_EVENT_TOKEN is not configured; event ingestion is disabled"
        )
    supplied = request.headers.get(HEADER_SERVICE_TOKEN, "")
    if supplied != expected:
        raise UnauthenticatedError("service token mismatch")


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/api/v1/events", response_model=EventResponse)
def consume_event(
    envelope: EventEnvelope,
    response: Response,
    _: None = Depends(require_service_token),
    service: HandoverService = Depends(get_service),
) -> EventResponse:
    result = service.handle_event(
        EventRequest(
            event_id=envelope.id,
            event_type=envelope.type,
            org_id=envelope.org_id,
            payload=envelope.payload,
            occurred_at=envelope.occurred_at,
        )
    )
    if not result.created:
        response.status_code = 200
    else:
        response.status_code = 201
    return EventResponse(
        outcome=result.outcome,
        created=result.created,
        handover_id=result.handover.id if result.handover is not None else None,
    )


@router.get("/api/v1/handovers", response_model=HandoverListOut)
def list_handovers(
    status: str | None = Query(default=None),
    site_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1),
    offset: int = Query(default=0, ge=0),
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
    settings: Settings = Depends(get_settings),
) -> HandoverListOut:
    capped = min(limit, settings.max_page_size)
    rows, total = service.list_handovers(
        actor, status=status, site_id=site_id, limit=capped, offset=offset
    )
    return HandoverListOut(
        items=[HandoverOut.model_validate(row) for row in rows],
        total=total,
        limit=capped,
        offset=offset,
    )


@router.get("/api/v1/handovers/{handover_id}", response_model=HandoverOut)
def read_handover(
    handover_id: uuid.UUID,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> HandoverOut:
    return HandoverOut.model_validate(service.get(handover_id, actor))


@router.post("/api/v1/handovers/{handover_id}/claim", response_model=HandoverOut)
def claim_handover(
    handover_id: uuid.UUID,
    body: ClaimRequest | None = None,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> HandoverOut:
    payload = body or ClaimRequest()
    result = service.claim(
        handover_id,
        actor,
        target_member_manager_id=payload.target_member_manager_id,
    )
    return HandoverOut.model_validate(result.handover)


@router.post("/api/v1/handovers/{handover_id}/return", response_model=HandoverOut)
def return_handover(
    handover_id: uuid.UUID,
    body: ReturnRequest,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> HandoverOut:
    result = service.return_for_info(handover_id, actor, reason=body.reason)
    return HandoverOut.model_validate(result.handover)


@router.post("/api/v1/handovers/{handover_id}/intake", response_model=HandoverOut)
def supplement_intake(
    handover_id: uuid.UUID,
    body: IntakeRequest,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> HandoverOut:
    submitted = body.model_dump(exclude_unset=True)
    result = service.submit_intake(handover_id, actor, submitted)
    return HandoverOut.model_validate(result.handover)


@router.post("/api/v1/handovers/{handover_id}/cancel", response_model=HandoverOut)
def cancel_handover(
    handover_id: uuid.UUID,
    body: CancelRequest,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> HandoverOut:
    result = service.cancel(handover_id, actor, reason=body.reason)
    return HandoverOut.model_validate(result.handover)


@router.post("/api/v1/handovers/{handover_id}/crm-sync", response_model=HandoverOut)
def retry_crm_sync(
    handover_id: uuid.UUID,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> HandoverOut:
    result = service.retry_crm_sync(handover_id, actor)
    return HandoverOut.model_validate(result.handover)


@router.get(
    "/api/v1/handovers/{handover_id}/contacts/{index}/phone", response_model=PhoneOut
)
def read_contact_phone(
    handover_id: uuid.UUID,
    index: int,
    actor: Actor = Depends(get_actor),
    service: HandoverService = Depends(get_service),
) -> PhoneOut:
    phone = service.contact_phone(handover_id, index, actor)
    return PhoneOut(handover_id=handover_id, index=index, phone=phone)
