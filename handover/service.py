"""Handover domain service: event consumption, lifecycle and package refresh."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .assembly import (
    assert_no_commercial_terms,
    build_package,
    redact_commercial_terms,
)
from .constants import (
    ALL_STATUSES,
    CRM_FAILED,
    CRM_PENDING,
    CRM_SYNCED,
    EVENT_CONTRACT_SIGNED,
    EVENT_ROUTING_FIELDS,
    NOTIFICATION_AUDIENCE_ADVISOR,
    NOTIFICATION_AUDIENCE_MANAGER_GROUP,
    NOTIFICATION_HANDOVER_CREATED,
    NOTIFICATION_HANDOVER_READY,
    NOTIFICATION_MISSING_FIELDS,
    STATUS_CANCELLED,
    STATUS_CLAIMED,
    STATUS_PENDING_CLAIM,
    STATUS_RETURNED_FOR_INFO,
    VOID_EVENT_TYPES,
)
from .crm import CrmClient
from .crypto import PhoneCipher
from .errors import (
    CrmSyncError,
    ForbiddenError,
    HandoverIncomplete,
    IntakeValidationError,
    InvalidTransition,
    NotFoundError,
    PackageRedactionError,
    ReplayedEventError,
)
from .intake import compute_missing, normalise_intake, prefill_intake
from .models import HandoverEvent, SalesHandover
from .notifications import Notifier
from .ports import SourceDirectory
from .routing import Routing, assert_owned, routing_for_signed
from .upsert import insert_ignore
from .security import (
    ROLE_MEMBER_MANAGER,
    ROLE_SALES_ADMIN,
    ROLE_SALES_REP,
    Actor,
    require_role,
    site_allowed,
)

NOTIFICATION_RETURNED = "handover.returned_for_info"
CANCEL_REASON_MANUAL = "manual_cancel"
CANCEL_REASON_CONTRACT_VOID = "contract_voided"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class EventRequest:
    event_id: uuid.UUID
    event_type: str
    org_id: uuid.UUID
    payload: dict[str, Any]
    occurred_at: datetime | None = None
    # HMAC of the signed request that carried this event. Persisted with the
    # inbox row so replay detection survives a process restart.
    signature: str | None = None


@dataclass(frozen=True)
class HandoverResult:
    handover: SalesHandover | None
    created: bool
    outcome: str


class HandoverService:
    """All handover writes go through this service; it owns the transaction."""

    def __init__(
        self,
        session: Session,
        *,
        directory: SourceDirectory,
        cipher: PhoneCipher,
        notifier: Notifier,
        crm_client: CrmClient,
    ) -> None:
        self.session = session
        self.directory = directory
        self.cipher = cipher
        self.notifier = notifier
        self.crm_client = crm_client

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------
    def handle_event(self, request: EventRequest) -> HandoverResult:
        """Consume one event; replaying the same event or contract is a no-op.

        The body is read exactly once, by :meth:`_identifiers`, and it may only
        name the contract. The tenant guard runs before the inbox row is
        written, so a refused event leaves nothing behind and can be corrected
        and replayed under the same event id.
        """

        event_type = request.event_type.strip()
        if event_type != EVENT_CONTRACT_SIGNED and event_type not in VOID_EVENT_TYPES:
            return HandoverResult(None, False, "ignored_event_type")

        if request.signature and self.signature_seen(request.signature):
            raise ReplayedEventError(
                "this signed request was already processed",
                event_id=str(request.event_id),
            )

        identifiers = self._identifiers(request.payload)
        contract_id = self._uuid(identifiers.get("contract_id"), "contract_id")

        routing: Routing | None = None
        if event_type == EVENT_CONTRACT_SIGNED:
            routing = routing_for_signed(self.directory, request.org_id, contract_id)

        inbox_id = self._record_event(request, contract_id)
        if inbox_id is None:
            return self._replay(request)

        if routing is not None:
            return self._on_signed(request, routing, inbox_id)
        return self._on_voided(request, contract_id, inbox_id)

    @staticmethod
    def _identifiers(payload: dict[str, Any]) -> dict[str, Any]:
        """Project the event body onto the routing identifiers, and only those.

        ``EVENT_ROUTING_FIELDS`` is one name long. A business field that a
        sender puts on the payload is not even extracted here, which is what
        "the package is prefilled from module data only" means in code: there
        is no branch that could read it.
        """

        return {name: payload.get(name) for name in EVENT_ROUTING_FIELDS}

    def signature_seen(self, signature: str) -> bool:
        """True when this exact signed request was already consumed.

        The lookup hits the database, so it keeps working after a restart and
        across processes that share the database; the in-process cache in the
        API layer is only a fast path in front of it.
        """

        return (
            self.session.execute(
                select(HandoverEvent.id).where(HandoverEvent.signature == signature)
            ).scalar_one_or_none()
            is not None
        )

    def _record_event(self, request: EventRequest, contract_id: uuid.UUID) -> uuid.UUID | None:
        """Store the audit row without storing the commercial payload.

        The digest identifies the exact bytes that were consumed, so an audit
        can still answer "was this the event we processed?" while the table
        keeps only a redacted copy. ``redacted_fields`` lists every path the
        redaction removed, which is what an operator needs to see.
        """

        redacted, removed = redact_commercial_terms(request.payload)
        digest = hashlib.sha256(
            json.dumps(request.payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return insert_ignore(
            self.session,
            HandoverEvent,
            {
                "org_id": request.org_id,
                "event_id": request.event_id,
                "event_type": request.event_type,
                "contract_id": contract_id,
                "outcome": "received",
                "signature": request.signature,
                "occurred_at": request.occurred_at,
                "payload": redacted,
                "payload_sha256": digest,
                "redacted_fields": removed,
            },
            ["event_id"],
        )

    def _replay(self, request: EventRequest) -> HandoverResult:
        existing = self.session.execute(
            select(HandoverEvent).where(HandoverEvent.event_id == request.event_id)
        ).scalar_one()
        # Read the scalars before the rollback: it expires the instance, and an
        # expired attribute would need a second query after the transaction ends.
        outcome = existing.outcome
        handover_id = existing.handover_id
        handover = self.session.get(SalesHandover, handover_id) if handover_id else None
        self.session.rollback()
        return HandoverResult(handover, False, f"duplicate_event:{outcome}")

    def _on_signed(
        self, request: EventRequest, routing: Routing, inbox_id: uuid.UUID
    ) -> HandoverResult:
        """Create the handover from module data; the event supplied only an id.

        ``routing`` was resolved from the contract record and tenant-checked
        before this call, so the payload is not read here at all. The move-in
        form starts from the platform defaults and nothing else (see
        ``intake.prefill_intake``): the four real gaps are reported,
        ``special_terms`` already reads 无, and the advisor fills the rest in
        through ``POST /handovers/{id}/intake`` — so an event producer cannot
        prefill the package with a date or a phone number of its own choosing.
        """

        org_id = request.org_id
        contract_id = routing.contract_id
        lead_id = routing.lead_id
        site_id = routing.site_id
        sales_rep_id = routing.sales_rep_id

        # Only the default-filled form: nothing here came from the event payload.
        intake: dict[str, Any] = prefill_intake()
        missing = compute_missing(intake, self.cipher)

        signed_at = request.occurred_at or utcnow()
        package = build_package(
            org_id=org_id,
            contract_id=contract_id,
            lead_id=lead_id,
            site_id=site_id,
            sales_rep_id=sales_rep_id,
            signed_at=signed_at,
            intake=intake,
            directory=self.directory,
            cipher=self.cipher,
        )
        # ``intake_complete`` is about the form only; the handover itself is
        # complete once a member manager claims it (``SalesHandover.is_complete``).
        package["completeness"] = {
            "missing_fields": list(missing),
            "intake_complete": not missing,
        }

        new_id = insert_ignore(
            self.session,
            SalesHandover,
            {
                "org_id": org_id,
                "site_id": site_id,
                "contract_id": contract_id,
                "lead_id": lead_id,
                "sales_rep_id": sales_rep_id,
                "status": STATUS_PENDING_CLAIM,
                "package": package,
                "missing_fields": missing,
                "intake": intake,
                "signed_at": signed_at,
                "source_event_id": request.event_id,
                "crm_sync_status": CRM_PENDING,
            },
            ["contract_id"],
        )

        if new_id is None:
            existing = self._by_contract(contract_id, org_id)
            self._finish_event(inbox_id, "duplicate_contract", existing.id)
            self.session.commit()
            return HandoverResult(existing, False, "duplicate_contract")

        handover = self.session.get(SalesHandover, new_id)
        if missing:
            self._notify(
                handover,
                audience=NOTIFICATION_AUDIENCE_ADVISOR,
                template=NOTIFICATION_MISSING_FIELDS,
                payload={"missing_fields": list(missing)},
            )
        self._notify(
            handover,
            audience=NOTIFICATION_AUDIENCE_MANAGER_GROUP,
            template=NOTIFICATION_HANDOVER_CREATED,
            payload={
                "contract_id": str(contract_id),
                "sales_rep_id": str(sales_rep_id),
                "missing_fields": list(missing),
            },
        )
        self.sync_crm(handover)
        self._finish_event(inbox_id, "created", handover.id)
        self.session.commit()
        return HandoverResult(handover, True, "created")

    def _on_voided(
        self, request: EventRequest, contract_id: uuid.UUID, inbox_id: uuid.UUID
    ) -> HandoverResult:
        handover = self._by_contract(contract_id, request.org_id)
        if handover is None:
            self._finish_event(inbox_id, "no_handover", None)
            self.session.commit()
            return HandoverResult(None, False, "no_handover")

        if handover.status == STATUS_CANCELLED:
            self._finish_event(inbox_id, "already_cancelled", handover.id)
            self.session.commit()
            return HandoverResult(handover, False, "already_cancelled")

        reason = (request.payload.get("reason") or "").strip()
        handover.status = STATUS_CANCELLED
        handover.cancel_reason = (
            f"{CANCEL_REASON_CONTRACT_VOID}: {reason}"
            if reason
            else CANCEL_REASON_CONTRACT_VOID
        )
        handover.cancelled_at = utcnow()
        self._finish_event(inbox_id, "cancelled", handover.id)
        self.session.commit()
        return HandoverResult(handover, False, "cancelled")

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def claim(
        self,
        handover_id: uuid.UUID,
        actor: Actor,
        *,
        target_member_manager_id: uuid.UUID | None = None,
    ) -> HandoverResult:
        require_role(actor, (ROLE_MEMBER_MANAGER,))
        handover = self._load(handover_id, actor, for_update=True)
        if target_member_manager_id is not None:
            # The id arrives from the caller, not from the event, but it is
            # still a foreign-module identifier: a manager of another tenant
            # must not be attached to this handover.
            assert_owned(
                self.directory,
                handover.org_id,
                "member_manager",
                target_member_manager_id,
                "target_member_manager_id",
            )
        if handover.status == STATUS_CLAIMED:
            if handover.claimed_by == actor.actor_id:
                return HandoverResult(handover, False, "already_claimed_by_actor")
            raise InvalidTransition(
                "handover has already been claimed", status=handover.status
            )
        if handover.status == STATUS_CANCELLED:
            raise InvalidTransition("cancelled handover cannot be claimed", status=handover.status)
        # The gaps are re-derived from the stored form, not read off the column:
        # the form can drift (a phone ciphertext that no longer opens).
        missing = compute_missing(handover.intake or {}, self.cipher)
        if missing:
            raise HandoverIncomplete(
                "handover is missing mandatory fields",
                missing_fields=missing,
            )
        now = utcnow()
        handover.status = STATUS_CLAIMED
        handover.claimed_by = actor.actor_id
        handover.claimed_at = now
        handover.completed_at = now
        handover.target_member_manager_id = target_member_manager_id or actor.actor_id
        self.session.commit()
        return HandoverResult(handover, False, "claimed")

    def return_for_info(
        self, handover_id: uuid.UUID, actor: Actor, *, reason: str
    ) -> HandoverResult:
        require_role(actor, (ROLE_MEMBER_MANAGER,))
        if not reason or not reason.strip():
            raise IntakeValidationError("return_reason is required", field="reason")
        handover = self._load(handover_id, actor, for_update=True)
        if handover.status == STATUS_CANCELLED:
            raise InvalidTransition("cancelled handover cannot be returned", status=handover.status)
        if handover.status == STATUS_CLAIMED:
            raise InvalidTransition("claimed handover cannot be returned", status=handover.status)
        if handover.status == STATUS_RETURNED_FOR_INFO:
            raise InvalidTransition(
                "handover is already waiting for the advisor", status=handover.status
            )
        handover.status = STATUS_RETURNED_FOR_INFO
        handover.return_reason = reason.strip()
        handover.returned_at = utcnow()
        self._notify(
            handover,
            audience=NOTIFICATION_AUDIENCE_ADVISOR,
            template=NOTIFICATION_RETURNED,
            payload={"reason": reason.strip()},
        )
        self.session.commit()
        return HandoverResult(handover, False, "returned_for_info")

    def submit_intake(
        self, handover_id: uuid.UUID, actor: Actor, submitted: dict[str, Any]
    ) -> HandoverResult:
        require_role(actor, (ROLE_SALES_REP, ROLE_SALES_ADMIN))
        handover = self._load(handover_id, actor, for_update=True)
        if actor.role == ROLE_SALES_REP and handover.sales_rep_id != actor.actor_id:
            raise ForbiddenError("a sales rep may only supplement their own handover")
        if handover.status in (STATUS_CLAIMED, STATUS_CANCELLED):
            raise InvalidTransition(
                "handover is no longer open for supplementing", status=handover.status
            )

        stored = normalise_intake(submitted, self.cipher, previous=handover.intake or {})
        missing = compute_missing(stored, self.cipher)
        now = utcnow()

        handover.intake = stored
        handover.missing_fields = missing
        package = copy.deepcopy(handover.package or {})
        package["intake"] = stored
        package["intake_updated_at"] = now.isoformat()
        package["completeness"] = {
            "missing_fields": list(missing),
            "intake_complete": not missing,
        }
        try:
            assert_no_commercial_terms(package)
        except PackageRedactionError as exc:
            raise IntakeValidationError(
                "intake text contains a commercial term that the package must not carry",
                field="special_terms",
            ) from exc
        handover.package = package

        if not missing and handover.status == STATUS_RETURNED_FOR_INFO:
            handover.status = STATUS_PENDING_CLAIM
            self._notify(
                handover,
                audience=NOTIFICATION_AUDIENCE_MANAGER_GROUP,
                template=NOTIFICATION_HANDOVER_READY,
                payload={"contract_id": str(handover.contract_id)},
            )
        elif missing:
            self._notify(
                handover,
                audience=NOTIFICATION_AUDIENCE_ADVISOR,
                template=NOTIFICATION_MISSING_FIELDS,
                payload={"missing_fields": list(missing)},
            )
        self.session.commit()
        return HandoverResult(handover, False, "intake_updated")

    def cancel(
        self, handover_id: uuid.UUID, actor: Actor, *, reason: str
    ) -> HandoverResult:
        require_role(actor, (ROLE_SALES_ADMIN,))
        if not reason or not reason.strip():
            raise IntakeValidationError("cancel_reason is required", field="reason")
        handover = self._load(handover_id, actor, for_update=True)
        if handover.status == STATUS_CANCELLED:
            return HandoverResult(handover, False, "already_cancelled")
        handover.status = STATUS_CANCELLED
        handover.cancel_reason = f"{CANCEL_REASON_MANUAL}: {reason.strip()}"
        handover.cancelled_at = utcnow()
        self.session.commit()
        return HandoverResult(handover, False, "cancelled")

    def sync_crm(self, handover: SalesHandover) -> str:
        """Push the handover to CRM; failures are recorded, not raised."""

        try:
            self.crm_client.upsert_handover(
                {
                    "handover_id": str(handover.id),
                    "contract_id": str(handover.contract_id),
                    "org_id": str(handover.org_id),
                    "site_id": str(handover.site_id),
                    "status": handover.status,
                    "schema_version": (handover.package or {}).get("schema_version"),
                }
            )
        except CrmSyncError as exc:
            handover.crm_sync_status = CRM_FAILED
            handover.crm_sync_error = str(exc)[:500]
            handover.crm_synced_at = None
            return CRM_FAILED
        handover.crm_sync_status = CRM_SYNCED
        handover.crm_sync_error = None
        handover.crm_synced_at = utcnow()
        return CRM_SYNCED

    def retry_crm_sync(self, handover_id: uuid.UUID, actor: Actor) -> HandoverResult:
        require_role(actor, (ROLE_SALES_ADMIN, ROLE_MEMBER_MANAGER))
        handover = self._load(handover_id, actor, for_update=True)
        handover.crm_sync_status = CRM_PENDING
        self.sync_crm(handover)
        self.session.commit()
        return HandoverResult(handover, False, f"crm_{handover.crm_sync_status}")

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def get(self, handover_id: uuid.UUID, actor: Actor) -> SalesHandover:
        handover = self._load(handover_id, actor)
        self._refresh_missing(handover)
        return handover

    def _refresh_missing(self, handover: SalesHandover) -> None:
        """Re-derive the gaps from the stored form on every read.

        Completeness depends on data, not only on which keys are present: a
        phone ciphertext that no longer opens leaves the contact unusable.
        """

        missing = compute_missing(handover.intake or {}, self.cipher)
        if list(handover.missing_fields or []) == missing:
            return
        handover.missing_fields = missing
        package = dict(handover.package or {})
        package["completeness"] = {
            "missing_fields": list(missing),
            "intake_complete": not missing,
        }
        handover.package = package

    def contact_phone(self, handover_id: uuid.UUID, index: int, actor: Actor) -> str:
        require_role(actor, (ROLE_SALES_REP, ROLE_MEMBER_MANAGER, ROLE_SALES_ADMIN))
        handover = self._load(handover_id, actor)
        contacts = (handover.package or {}).get("contacts") or []
        if index < 0 or index >= len(contacts):
            raise NotFoundError("contact index is out of range")
        ciphertext = contacts[index].get("phone_ciphertext")
        if not ciphertext:
            raise NotFoundError("contact has no stored phone number")
        return self.cipher.decrypt(ciphertext)

    def list_handovers(
        self,
        actor: Actor,
        *,
        status: str | None = None,
        site_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[SalesHandover], int]:
        if status is not None and status not in ALL_STATUSES:
            raise IntakeValidationError("unknown handover status", field="status")
        conditions = [
            SalesHandover.deleted_at.is_(None),
            SalesHandover.org_id == actor.org_id,
        ]
        if actor.role == ROLE_SALES_REP:
            conditions.append(SalesHandover.sales_rep_id == actor.actor_id)
        elif actor.role == ROLE_MEMBER_MANAGER:
            conditions.append(SalesHandover.site_id.in_(list(actor.site_ids)))
        if status is not None:
            conditions.append(SalesHandover.status == status)
        if site_id is not None:
            conditions.append(SalesHandover.site_id == site_id)

        total = self.session.execute(
            select(func.count()).select_from(SalesHandover).where(*conditions)
        ).scalar_one()
        rows = (
            self.session.execute(
                select(SalesHandover)
                .where(*conditions)
                .order_by(SalesHandover.created_at.desc(), SalesHandover.id)
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return list(rows), int(total)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    @staticmethod
    def _uuid(value: Any, field: str) -> uuid.UUID:
        if value is None:
            raise IntakeValidationError(f"{field} is required", field=field)
        if isinstance(value, uuid.UUID):
            return value
        try:
            return uuid.UUID(str(value))
        except (ValueError, AttributeError) as exc:
            raise IntakeValidationError(f"{field} must be a UUID", field=field) from exc

    def _load(
        self, handover_id: uuid.UUID, actor: Actor, *, for_update: bool = False
    ) -> SalesHandover:
        stmt = select(SalesHandover).where(SalesHandover.id == handover_id)
        if for_update:
            stmt = stmt.with_for_update()
        handover = self.session.execute(stmt).scalar_one_or_none()
        if handover is None or handover.deleted_at is not None:
            raise NotFoundError("handover not found")
        if handover.org_id != actor.org_id:
            raise NotFoundError("handover not found")
        if actor.role == ROLE_MEMBER_MANAGER and not site_allowed(actor, handover.site_id):
            raise ForbiddenError("actor has no grant for this site")
        return handover

    def _by_contract(self, contract_id: uuid.UUID, org_id: uuid.UUID) -> SalesHandover | None:
        return self.session.execute(
            select(SalesHandover).where(
                SalesHandover.contract_id == contract_id,
                SalesHandover.org_id == org_id,
            )
        ).scalar_one_or_none()

    def _finish_event(
        self, inbox_id: uuid.UUID, outcome: str, handover_id: uuid.UUID | None
    ) -> None:
        """Record the outcome on the inbox row.

        An UPDATE by primary key is used on purpose: the portable upsert may
        have inserted the row without the ORM identity map knowing about it, so
        a session.get would try to load a row this transaction has not
        committed yet.
        """

        self.session.execute(
            update(HandoverEvent)
            .where(HandoverEvent.id == inbox_id)
            .values(outcome=outcome, handover_id=handover_id)
        )

    def _notify(
        self,
        handover: SalesHandover,
        *,
        audience: str,
        template: str,
        payload: dict[str, Any],
    ) -> None:
        self.notifier.send(
            self.session,
            org_id=handover.org_id,
            site_id=handover.site_id,
            handover_id=handover.id,
            audience=audience,
            template=template,
            payload=payload,
        )
