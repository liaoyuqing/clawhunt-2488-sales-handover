"""Assembles the handover package (JSON snapshot) from source modules.

Three rules drive the shape of this module:

* the contract summary is built from an **allowlist** of fields, so new
  commercial columns added by the contract module cannot leak in;
* every package is scanned before it is written: a forbidden **key name** is
  refused outright (the barrier a structured leak cannot pass), while a free
  text **value** is only refused when it carries a full commercial phrase, so
  a legitimate company name such as "折扣俱乐部" is not rejected.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Iterator

from .constants import (
    CONTRACT_SUMMARY_KEYS,
    FORBIDDEN_COMMERCIAL_KEYS,
    FORBIDDEN_VALUE_PATTERNS,
    REDACTED_MARK,
    SCHEMA_VERSION,
)
from .crypto import PhoneCipher
from .errors import PackageRedactionError
from .sanitise import (
    MAX_ADVISOR_NOTE_LENGTH,
    MAX_COMPANY_TEXT_LENGTH,
    MAX_CONTACT_NAME_LENGTH,
    MAX_CONTACT_TITLE_LENGTH,
    strip_markup,
)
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


def _value_patterns() -> tuple[re.Pattern[str], ...]:
    """Compile the free-text rules once (module import time)."""

    return tuple(
        re.compile(pattern, re.IGNORECASE) for pattern in FORBIDDEN_VALUE_PATTERNS
    )


_VALUE_PATTERNS = _value_patterns()


def _key_norm(text: str) -> str:
    """Reduce a key to its letters and digits, dropping case and separators."""

    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", text.lower())


_FORBIDDEN_KEY_NORMS = tuple(_key_norm(term) for term in FORBIDDEN_COMMERCIAL_KEYS)

# The summary is a closed record: five scalars plus the space list. Every
# other key is refused even when its value is a number and even when its
# name never made it into FORBIDDEN_COMMERCIAL_KEYS.
_SUMMARY_KEYS = frozenset(CONTRACT_SUMMARY_KEYS) | {"spaces"}
_SPACE_KEYS = frozenset({"unit_code", "workstations"})


def _assert_summary_allowlist(package: dict[str, Any]) -> None:
    """Refuse any contract-summary shape other than the six-key record."""

    summary = package.get("contract_summary")
    if summary is None:
        return
    if not isinstance(summary, dict):
        raise PackageRedactionError(
            "contract_summary is not an object", path="$.contract_summary"
        )
    unexpected = sorted(set(summary) - _SUMMARY_KEYS)
    if unexpected:
        raise PackageRedactionError(
            "contract_summary carries an unexpected field",
            path=f"$.contract_summary.{unexpected[0]}",
        )
    spaces = summary.get("spaces")
    if spaces is None:
        return
    if not isinstance(spaces, list):
        raise PackageRedactionError(
            "contract_summary.spaces is not a list",
            path="$.contract_summary.spaces",
        )
    for index, space in enumerate(spaces):
        if not isinstance(space, dict) or set(space) != _SPACE_KEYS:
            raise PackageRedactionError(
                "contract_summary.spaces carries an unexpected field",
                path=f"$.contract_summary.spaces[{index}]",
            )


def assert_no_commercial_terms(package: dict[str, Any]) -> None:
    """Raise when a bottom price or a concession rate slipped into a package.

    Three rules on purpose:

    * the **contract summary** is a closed six-key record; any other key is
      refused before its value is inspected, so a synonym missing from the
      forbidden list cannot arrive as a number;
    * **keys** are compared with the forbidden list by whole-key equality after
      dropping case and separators, so ``floor_price``, ``discount_rate`` and
      ``底价`` are refused while ``price_tier`` or ``discount_code`` -- fields
      that merely share a word -- pass;
    * **string values** are matched against full commercial phrases only, so
      a legitimate company name such as ``折扣俱乐部 Discount Club`` or a
      note that merely mentions ``折扣`` is accepted, while ``底价 42 万``
      and ``discount rate 0.08`` are still refused.
    """

    _assert_summary_allowlist(package)
    for path, key, value in _iter_pairs(package):
        if _key_norm(key) in _FORBIDDEN_KEY_NORMS:
            raise PackageRedactionError("package contains a commercial term", path=path)
        if isinstance(value, str) and any(
            pattern.search(value) for pattern in _VALUE_PATTERNS
        ):
            raise PackageRedactionError("package contains a commercial term", path=path)


def redact_commercial_terms(value: Any) -> tuple[Any, list[str]]:
    """Return a copy with every commercial term removed, plus the removed paths.

    The same key and value rules as :func:`assert_no_commercial_terms` apply,
    but instead of refusing the structure the offending parts are stripped.
    A forbidden **key** is dropped whole (its value never reaches storage) and
    a string carrying a full commercial **phrase** becomes ``[已移除]``.
    """

    removed: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            cleaned: dict[str, Any] = {}
            for key, item in node.items():
                child = f"{path}.{key}"
                if _key_norm(str(key)) in _FORBIDDEN_KEY_NORMS:
                    removed.append(child)
                    continue
                cleaned[str(key)] = walk(item, child)
            return cleaned
        if isinstance(node, list):
            return [walk(item, f"{path}[{index}]") for index, item in enumerate(node)]
        if isinstance(node, str) and any(
            pattern.search(node) for pattern in _VALUE_PATTERNS
        ):
            removed.append(path)
            return REDACTED_MARK
        return node

    return walk(value, "$"), removed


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
                "name": strip_markup(contact.name)[:MAX_CONTACT_NAME_LENGTH],
                "title": strip_markup(contact.title)[:MAX_CONTACT_TITLE_LENGTH],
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
            "company_name": strip_markup(company.company_name)[:MAX_CONTACT_NAME_LENGTH],
            "unified_social_credit_code": company.unified_social_credit_code,
            "industry": strip_markup(company.industry)[:MAX_COMPANY_TEXT_LENGTH],
            "employee_scale": company.employee_scale,
        },
        "contacts": contacts,
        "contract_summary": _contract_summary(contract),
        "visits": _visits_summary(visits),
        "advisor_note": None
        if note is None
        else {
            "text": strip_markup(note.text)[:MAX_ADVISOR_NOTE_LENGTH],
            "updated_at": note.updated_at.isoformat(),
        },
        "intake": intake,
        "generated_at": generated_at.isoformat(),
        "source_warnings": warnings,
    }
    assert_no_commercial_terms(package)
    return package
