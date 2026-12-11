"""HTTP routes for the handover module."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Query, Request, Response

from .config import Settings
from .crm import CrmClient
from .crypto import PhoneCipher
from .db import get_session_factory
from .errors import ReplayedEventError, UnauthenticatedError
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
from .security import Actor, actor_from_headers, verify_request_signature
from .service import EventRequest, HandoverService

router = APIRouter()

HEADER_SIGNATURE = "x-signature"
HEADER_TIMESTAMP = "x-timestamp"


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_actor(request: Request) -> Actor:
    """Resolve the caller identity.

    In ``gateway`` mode the gateway signs the request and this service
    verifies that signature before it trusts the injected identity headers;
    in ``dev`` mode (local only, refused in production) the headers are read
    as they are.
    """

    settings: Settings = request.app.state.settings
    if settings.identity_mode == "gateway":
        raw_body = await request.body()
        verify_request_signature(
            secret=settings.gateway_token,
            raw_body=raw_body,
            signature=request.headers.get(HEADER_SIGNATURE),
            timestamp=request.headers.get(HEADER_TIMESTAMP),
            scope="gateway identity",
            window_seconds=settings.replay_window_seconds,
        )
    return actor_from_headers(settings, request.headers)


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


async def require_signed_event(request: Request) -> str:
    """Authenticate the event ingestion call and return the request signature.

    The producer signs the raw body with the shared secret:

        X-Signature = hex(hmac_sha256(secret, x_timestamp + "." + raw_body))

    The service verifies the signature in constant time and only accepts a
    timestamp inside the replay window, so a captured request cannot be
    replayed later. A missing signature, a wrong signature or a timestamp
    outside the window are all 401.
    """

    settings: Settings = request.app.state.settings
    secret = settings.event_signing_secret
    if not secret:
        raise UnauthenticatedError(
            "HANDOVER_EVENT_SIGNING_SECRET is not configured; event ingestion is disabled"
        )
    raw_body = await request.body()
    return verify_request_signature(
        secret=secret,
        raw_body=raw_body,
        signature=request.headers.get(HEADER_SIGNATURE),
        timestamp=request.headers.get(HEADER_TIMESTAMP),
        scope="event ingestion",
        window_seconds=settings.replay_window_seconds,
    )


def reject_replay(request: Request, event_id: uuid.UUID, signature: str) -> None:
    """Refuse a replay of an already processed signed request (fast path).

    The signature covers the timestamp and the body, so one signature identifies
    one signed request. This in-process cache rejects an immediate resend without
    touching the database; the authoritative check is the unique
    ``sales_handover_events.signature`` column, which survives a restart and
    also covers a second process behind the same load balancer (see
    ``HandoverService.signature_seen``).
    """

    seen: dict[str, int] = request.app.state.seen_event_signatures
    now = int(time.time())
    for stale in [key for key, expiry in seen.items() if expiry < now]:
        seen.pop(stale, None)
    if signature in seen:
        raise ReplayedEventError(
            "this signed request was already processed",
            event_id=str(event_id),
        )
    seen[signature] = now + request.app.state.settings.replay_window_seconds


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/api/v1/events", response_model=EventResponse)
def consume_event(
    request: Request,
    response: Response,
    envelope: EventEnvelope,
    signature: str = Depends(require_signed_event),
    service: HandoverService = Depends(get_service),
) -> EventResponse:
    reject_replay(request, envelope.id, signature)
    result = service.handle_event(
        EventRequest(
            event_id=envelope.id,
            event_type=envelope.type,
            org_id=envelope.org_id,
            payload=envelope.payload,
            occurred_at=envelope.occurred_at,
            signature=signature,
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
