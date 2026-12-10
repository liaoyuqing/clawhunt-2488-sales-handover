"""Identity and data scope, stubbed ahead of the S2-IAM ticket.

The real gateway injects ``X-Actor-Id`` / ``X-Actor-Role`` / ``X-Org-Id`` /
``X-Site-Ids`` and signs the request; here the signature step is replaced by a
shared-secret check. ``HANDOVER_IDENTITY_MODE=dev`` trusts the same headers
without the secret and is refused when ``APP_ENV=production``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Iterable, Mapping

from .config import Settings
from .errors import ForbiddenError, UnauthenticatedError

ROLE_SALES_REP = "sales_rep"
ROLE_MEMBER_MANAGER = "member_manager"
ROLE_SALES_ADMIN = "sales_admin"
ALL_ROLES = (ROLE_SALES_REP, ROLE_MEMBER_MANAGER, ROLE_SALES_ADMIN)

HEADER_ACTOR = "x-actor-id"
HEADER_ROLE = "x-actor-role"
HEADER_ORG = "x-org-id"
HEADER_SITES = "x-site-ids"
HEADER_GATEWAY_TOKEN = "x-gateway-token"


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
    """Build the caller identity, or fail closed."""

    if settings.identity_mode == "gateway":
        if not settings.gateway_token:
            raise UnauthenticatedError(
                "gateway mode requires HANDOVER_GATEWAY_TOKEN to be configured"
            )
        supplied = headers.get(HEADER_GATEWAY_TOKEN, "")
        if supplied != settings.gateway_token:
            raise UnauthenticatedError("gateway token mismatch")
        via = "gateway"
    else:
        via = "dev"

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
