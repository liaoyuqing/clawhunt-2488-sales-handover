"""Identity, request signing and data scope for the handover module.

Two authentication layers are in play and they are independent:

* **Event entry (service to service).** The producer signs the request with
  the shared secret and sends the signature plus a timestamp:
  ``X-Signature = hex(hmac_sha256(secret, x_timestamp + "." + raw_body))``.
  The service verifies it in constant time (``hmac.compare_digest``) and only
  accepts requests whose ``X-Timestamp`` is inside a +/-300 second window, so
  a captured request cannot be replayed later.
* **User identity.** In ``gateway`` mode the gateway signs the request and
  this service verifies that signature before it trusts the injected
  ``X-Actor-*`` headers. In ``dev`` mode the headers are trusted without a
  secret; that mode is refused when ``APP_ENV=production``.

Secrets are read from the environment only and are masked in every log line.
"""

from __future__ import annotations

import hmac
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Iterable, Mapping

from .config import Settings
from .errors import ForbiddenError, UnauthenticatedError
from .logging_utils import mask_secret
from .signing import (
    REPLAY_WINDOW_SECONDS,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    parse_timestamp,
    sign_body,
)

logger = logging.getLogger("handover.security")

ROLE_SALES_REP = "sales_rep"
ROLE_MEMBER_MANAGER = "member_manager"
ROLE_SALES_ADMIN = "sales_admin"
ALL_ROLES = (ROLE_SALES_REP, ROLE_MEMBER_MANAGER, ROLE_SALES_ADMIN)

HEADER_ACTOR = "x-actor-id"
HEADER_ROLE = "x-actor-role"
HEADER_ORG = "x-org-id"
HEADER_SITES = "x-site-ids"


@dataclass(frozen=True)
class Actor:
    actor_id: uuid.UUID
    role: str
    org_id: uuid.UUID
    site_ids: frozenset[uuid.UUID]
    via: str = "gateway"

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_SALES_ADMIN


def verify_request_signature(
    *,
    secret: str,
    raw_body: bytes,
    signature: str | None,
    timestamp: str | None,
    scope: str,
    now: int | None = None,
    window_seconds: int = REPLAY_WINDOW_SECONDS,
) -> str:
    """Verify the HMAC signature and the freshness window of one request.

    Returns the expected signature so the caller can record it and detect an
    exact replay later. Every failure raises ``UnauthenticatedError`` (HTTP
    401): a missing signature, a timestamp outside the window, or a signature
    that does not match the body.
    """

    if not secret:
        raise UnauthenticatedError(f"{scope} signing secret is not configured")
    supplied = (signature or "").strip()
    if not supplied:
        logger.warning("%s rejected: the %s header is missing", scope, SIGNATURE_HEADER)
        raise UnauthenticatedError(
            "X-Signature header is missing", field="x-signature"
        )
    sent_at = parse_timestamp(timestamp)
    current = int(now if now is not None else time.time())
    drift = abs(current - sent_at)
    if drift > window_seconds:
        logger.warning(
            "%s rejected: the %s header is %s seconds outside the %s second window",
            scope,
            TIMESTAMP_HEADER,
            drift,
            window_seconds,
        )
        raise UnauthenticatedError(
            "X-Timestamp is outside the accepted window", field="x-timestamp"
        )
    expected = sign_body(secret, raw_body, sent_at)
    if not hmac.compare_digest(expected, supplied.lower()):
        logger.warning(
            "%s rejected: the %s header does not match the body (supplied %s)",
            scope,
            SIGNATURE_HEADER,
            mask_secret(supplied),
        )
        raise UnauthenticatedError("X-Signature does not match the request body")
    logger.info("%s accepted: %s=%s", scope, SIGNATURE_HEADER, mask_secret(supplied))
    return expected


def _uuid(value: str | None, field: str) -> uuid.UUID:
    if not value:
        raise UnauthenticatedError(f"{field} header is missing", field=field)
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise UnauthenticatedError(f"{field} header is not a UUID", field=field) from exc


def _sites(raw: str | None) -> frozenset[uuid.UUID]:
    if not raw:
        return frozenset()
    sites: list[uuid.UUID] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            sites.append(uuid.UUID(part))
        except ValueError as exc:
            raise UnauthenticatedError("X-Site-Ids contains a non-UUID", field="x-site-ids") from exc
    return frozenset(sites)


def actor_from_headers(settings: Settings, headers: Mapping[str, str]) -> Actor:
    """Build the caller identity from the headers injected by the gateway.

    The caller must have passed the signature check first; this function only
    reads the identity headers and fails closed on anything unexpected.
    """

    via = settings.identity_mode
    role = (headers.get(HEADER_ROLE) or "").strip()
    if role not in ALL_ROLES:
        raise UnauthenticatedError(
            "X-Actor-Role is missing or unknown", field="x-actor-role"
        )
    return Actor(
        actor_id=_uuid(headers.get(HEADER_ACTOR), "X-Actor-Id"),
        role=role,
        org_id=_uuid(headers.get(HEADER_ORG), "X-Org-Id"),
        site_ids=_sites(headers.get(HEADER_SITES)),
        via=via,
    )


def site_allowed(actor: Actor, site_id: uuid.UUID) -> bool:
    """Admin sees the whole org; a member manager sees granted sites only."""

    if actor.role == ROLE_SALES_ADMIN:
        return True
    return site_id in actor.site_ids


def require_scope(actor: Actor, *, org_id: uuid.UUID, site_id: uuid.UUID) -> None:
    if actor.org_id != org_id:
        raise ForbiddenError("actor is outside the organisation")
    if not site_allowed(actor, site_id):
        raise ForbiddenError("actor has no grant for this site")


def require_role(actor: Actor, roles: Iterable[str]) -> None:
    allowed = tuple(roles)
    if actor.role not in allowed:
        raise ForbiddenError("actor role cannot perform this action", role=actor.role)
