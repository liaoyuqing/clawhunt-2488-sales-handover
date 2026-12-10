"""Assembles the handover package (JSON snapshot) from source modules.

Two rules drive the shape of this module:

* the contract summary is built from an **allowlist** of fields, so new
  commercial columns added by the contract module cannot leak in;
* every package is scanned for bottom-price / concession terms before it is
  written, which turns a silent leak into a hard failure.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Iterator

from .constants import CONTRACT_SUMMARY_KEYS, FORBIDDEN_COMMERCIAL_KEYS, SCHEMA_VERSION
from .crypto import PhoneCipher
from .errors import PackageRedactionError
from .ports import SourceDirectory


def _iter_pairs(value: Any, path: str = "$") -> Iterator[tuple[str, str, Any]]:
    """Yield ``(path, key, value)`` for every key/value pair in the structure."""

    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}"
            yield child, str(key), item
            yield from _iter_pairs(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _iter_pairs(item, f"{path}[{index}]")


def assert_no_commercial_terms(package: dict[str, Any]) -> None:
    """Raise when a bottom price, concession rate or rebate slipped into a package."""

    lowered = tuple(term.lower() for term in FORBIDDEN_COMMERCIAL_KEYS)
    for path, key, value in _iter_pairs(package):
        if any(term in key.lower() for term in lowered):
            raise PackageRedactionError("package contains a commercial term", path=path)
        if isinstance(value, str):
            haystack = value.lower()
            if any(term in haystack for term in lowered):
                raise PackageRedactionError(
                    "package contains a commercial term", path=path
                )


def _contract_summary(raw: Any) -> dict[str, Any] | None:
    """Copy only the whitelisted summary fields (never price or concession)."""

    if raw is None:
        return None
    summary: dict[str, Any] = {}
    for key in CONTRACT_SUMMARY_KEYS:
        value = getattr(raw, key)
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        summary[key] = value
    summary["spaces"] = [
        {"unit_code": space.unit_code, "workstations": space.workstations}
        for space in raw.spaces
    ]
    return summary


def _visits_summary(visits: list[Any]) -> dict[str, Any] | None:
    if not visits:
        return None
    ordered = sorted(visits, key=lambda visit: visit.visit_at)
    latest = ordered[-1]
    tags: list[str] = []
    for visit in ordered:
        for tag in visit.concern_tags:
            if tag not in tags:
                tags.append(tag)
    return {
        "latest_intent_level": latest.intent_level,
        "intent_levels": [visit.intent_level for visit in ordered],
        "concern_tags": tags,
        "visit_count": len(ordered),
        "last_visit_at": latest.visit_at.isoformat(),
    }


def build_package(
    *,
    org_id: uuid.UUID,
    contract_id: uuid.UUID,
    lead_id: uuid.UUID,
    site_id: uuid.UUID,
    sales_rep_id: uuid.UUID,
    signed_at: datetime | None,
    intake: dict[str, Any] | None,
    directory: SourceDirectory,
    cipher: PhoneCipher,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the package snapshot; source gaps are reported, not fatal."""

    generated_at = now or datetime.now(timezone.utc)
    warnings: list[str] = []

    company = directory.get_company(org_id, lead_id)
    if company is None:
        warnings.append("company_not_found")
    contract = directory.get_contract(org_id, contract_id)
    if contract is None:
        warnings.append("contract_not_found")
    visits = directory.list_visits(org_id, lead_id)
    note = directory.get_note(org_id, lead_id)

    contacts: list[dict[str, Any]] = []
    for contact in directory.list_contacts(org_id, lead_id):
        contacts.append(
            {
                "name": contact.name,
                "title": contact.title,
                "phone_ciphertext": cipher.encrypt(contact.phone),
            }
        )

    package: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "contract_id": str(contract_id),
        "lead_id": str(lead_id),
        "site_id": str(site_id),
        "sales_rep_id": str(sales_rep_id),
        "signed_at": signed_at.isoformat() if signed_at else None,
        "company": None
        if company is None
        else {
            "company_name": company.company_name,
            "unified_social_credit_code": company.unified_social_credit_code,
            "industry": company.industry,
            "employee_scale": company.employee_scale,
        },
        "contacts": contacts,
        "contract_summary": _contract_summary(contract),
        "visits": _visits_summary(visits),
        "advisor_note": None
        if note is None
        else {"text": note.text, "updated_at": note.updated_at.isoformat()},
        "intake": intake,
        "generated_at": generated_at.isoformat(),
        "source_warnings": warnings,
    }
    assert_no_commercial_terms(package)
    return package
