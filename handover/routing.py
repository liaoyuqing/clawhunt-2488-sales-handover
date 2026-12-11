"""Tenant guard for the identifiers a sales event routes on.

The signed event names one contract. Everything else -- the lead, the site, the
advisor, and the member manager who later claims the handover -- belongs to
another module, so this module resolves it from that module's data and then
proves that the identifier and the contract share one organisation. An
identifier that is unknown, or known to another tenant, is refused before a
single row is written.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Mapping

from .errors import ForeignIdentifierError, NotFoundError
from .ports import SourceDirectory

#: Directory name -> field name used in the error details, in checking order.
ROUTED_IDENTIFIERS: tuple[tuple[str, str], ...] = (
    ("contract", "contract_id"),
    ("lead", "lead_id"),
    ("site", "site_id"),
    ("sales_rep", "sales_rep_id"),
)


@dataclass(frozen=True)
class Routing:
    """The identifiers a handover is built from, all resolved from module data."""

    contract_id: uuid.UUID
    lead_id: uuid.UUID
    site_id: uuid.UUID
    sales_rep_id: uuid.UUID


def assert_owned(
    directory: SourceDirectory,
    org_id: uuid.UUID,
    kind: str,
    identifier: uuid.UUID,
    field: str,
) -> None:
    """Refuse an identifier that is unknown or owned by another organisation.

    Both cases raise the same 403 with the same details: telling a caller that
    an id exists but belongs to someone else is itself a tenant leak.
    """

    owner = directory.org_of(kind, identifier)
    if owner is None:
        raise ForeignIdentifierError(
            f"{field} is not known to this organisation",
            field=field,
            identifier=str(identifier),
        )
    if owner != org_id:
        raise ForeignIdentifierError(
            f"{field} belongs to another organisation",
            field=field,
            identifier=str(identifier),
        )


def assert_same_org(
    directory: SourceDirectory,
    org_id: uuid.UUID,
    identifiers: Mapping[str, uuid.UUID | None],
) -> None:
    """Check every identifier present in the mapping against the organisation."""

    for kind, field in ROUTED_IDENTIFIERS:
        identifier = identifiers.get(field)
        if identifier is not None:
            assert_owned(directory, org_id, kind, identifier, field)


def routing_for_signed(
    directory: SourceDirectory, org_id: uuid.UUID, contract_id: uuid.UUID
) -> Routing:
    """Resolve and tenant-check everything a signed contract routes to.

    Runs before the inbox row exists, so a foreign or unknown contract leaves
    no trace at all. The identifiers are read from the contract record that the
    contract module owns, never from the event body.
    """

    snapshot = directory.get_contract(org_id, contract_id)
    if snapshot is None:
        raise NotFoundError("contract not found in this organisation", field="contract_id")
    routing = Routing(
        contract_id=contract_id,
        lead_id=snapshot.lead_id,
        site_id=snapshot.site_id,
        sales_rep_id=snapshot.sales_rep_id,
    )
    assert_same_org(
        directory,
        org_id,
        {
            "contract_id": routing.contract_id,
            "lead_id": routing.lead_id,
            "site_id": routing.site_id,
            "sales_rep_id": routing.sales_rep_id,
        },
    )
    return routing
