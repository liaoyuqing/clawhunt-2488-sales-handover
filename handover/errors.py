"""Domain errors mapped to HTTP responses by the API layer."""

from __future__ import annotations

from typing import Any


class HandoverError(Exception):
    """Base class for handover domain errors."""

    status_code = 400
    code = "handover_error"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFoundError(HandoverError):
    status_code = 404
    code = "not_found"


class ForbiddenError(HandoverError):
    status_code = 403
    code = "forbidden"


class UnauthenticatedError(HandoverError):
    status_code = 401
    code = "unauthenticated"


class ReplayedEventError(HandoverError):
    """The very same signed request was already processed."""

    status_code = 409
    code = "replayed_event"


class InvalidTransition(HandoverError):
    status_code = 409
    code = "invalid_transition"


class HandoverIncomplete(HandoverError):
    status_code = 409
    code = "handover_incomplete"


class ForeignIdentifierError(HandoverError):
    """A routed identifier is not owned by the organisation of the event.

    Raised before anything is written, so neither the handover nor the event
    inbox can hold a foreign key that another tenant owns. The response is 403
    rather than 404: the caller is authenticated for its own tenant and the id
    it named exists elsewhere, which is an authorisation failure, not a typo.
    The details carry only the field name and the id the caller already sent --
    never the owning organisation, which would leak the other tenant.
    """

    status_code = 403
    code = "foreign_identifier"


class IntakeValidationError(HandoverError):
    status_code = 422
    code = "intake_invalid"


class PackageRedactionError(HandoverError):
    status_code = 500
    code = "package_redaction_failed"


class CrmSyncError(HandoverError):
    status_code = 502
    code = "crm_sync_failed"
