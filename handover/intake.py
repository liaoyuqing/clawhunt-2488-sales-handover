"""Normalisation, validation and completeness of the move-in intake form."""

from __future__ import annotations

from datetime import date
from typing import Any

from .constants import (
    PREFILLED_INTAKE_FIELDS,
    REQUIRED_INTAKE_FIELDS,
    SPECIAL_TERMS_NONE,
)
from .crypto import PhoneCipher
from .errors import HandoverError, IntakeValidationError
from .sanitise import (
    MAX_CONTACT_NAME_LENGTH,
    MAX_CONTACT_TITLE_LENGTH,
    MAX_SPECIAL_TERMS_LENGTH,
    clean_text,
)

_ALLOWED_KEYS = set(REQUIRED_INTAKE_FIELDS)
_CONTACT_KEYS = {"name", "title", "phone"}


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return not value
    return False


def _phone_is_usable(
    contact: dict[str, Any], cipher: PhoneCipher | None
) -> bool:
    """A stored phone only counts when it really decrypts under the key ring.

    A non-empty ``phone_ciphertext`` proves nothing on its own: a placeholder or
    a value written under a dropped key would pass a plain emptiness check and
    then fail the moment someone opens the handover. With ``cipher`` given the
    value is decrypted once, and anything that cannot be opened counts as a
    missing phone."""

    plaintext = contact.get("phone")
    if not _is_blank(plaintext):
        return isinstance(plaintext, str) and any(ch.isdigit() for ch in plaintext)
    ciphertext = contact.get("phone_ciphertext")
    if _is_blank(ciphertext) or not isinstance(ciphertext, str):
        return False
    if cipher is None:
        return True
    try:
        recovered = cipher.decrypt(ciphertext)
    except HandoverError:
        return False
    return bool(recovered.strip())


def compute_missing(
    intake: dict[str, Any] | None, cipher: PhoneCipher | None = None
) -> list[str]:
    """Return the mandatory fields that are still blank, in canonical order.

    ``special_terms`` is absent from the result by design: the requirement says
    「特殊约定（无则填「无」）」, so the platform pre-fills ``无`` itself (see
    ``prefill_intake``) instead of asking the advisor to type it. The other four
    fields are real gaps and are reported here.
    """

    stored = intake or {}
    missing: list[str] = []
    for name in REQUIRED_INTAKE_FIELDS:
        if name in PREFILLED_INTAKE_FIELDS:
            continue
        value = stored.get(name)
        if name == "on_site_contact":
            if not isinstance(value, dict):
                missing.append(name)
                continue
            has_name = not _is_blank(value.get("name"))
            if not has_name or not _phone_is_usable(value, cipher):
                missing.append(name)
            continue
        if _is_blank(value):
            missing.append(name)
    return missing


def prefill_intake(stored: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the form with the platform defaults already filled in.

    ``special_terms`` is mandatory but carries a default: the requirement is
    「特殊约定（无则填「无」）」, and 「无」 is a real answer, so a blank or absent
    value becomes ``无`` here — at creation and on every supplement — and only
    a real agreement replaces it. Nothing else is filled in: the other four
    fields stay empty until the advisor supplies them.
    """

    prefilled = dict(stored or {})
    if _is_blank(prefilled.get("special_terms")):
        prefilled["special_terms"] = SPECIAL_TERMS_NONE
    return prefilled


def _require_int(name: str, value: Any, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise IntakeValidationError(
            f"{name} must be an integer", field=name, received=type(value).__name__
        )
    if value < minimum:
        raise IntakeValidationError(
            f"{name} must be >= {minimum}", field=name, minimum=minimum
        )
    return value


def _normalise_contact(
    value: Any, cipher: PhoneCipher, previous: dict[str, Any] | None
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise IntakeValidationError("on_site_contact must be an object", field="on_site_contact")
    unknown = set(value) - _CONTACT_KEYS
    if unknown:
        raise IntakeValidationError(
            "on_site_contact has unknown keys",
            field="on_site_contact",
            unknown=sorted(unknown),
        )
    name = value.get("name")
    if _is_blank(name):
        raise IntakeValidationError(
            "on_site_contact.name is required", field="on_site_contact.name"
        )
    title = value.get("title") or (previous or {}).get("title") or ""
    phone = value.get("phone")
    if _is_blank(phone):
        if not _is_blank((previous or {}).get("phone_ciphertext")):
            phone_ciphertext = previous["phone_ciphertext"]
        else:
            raise IntakeValidationError(
                "on_site_contact.phone is required", field="on_site_contact.phone"
            )
    else:
        if not isinstance(phone, str) or len("".join(ch for ch in phone if ch.isdigit())) < 5:
            raise IntakeValidationError(
                "on_site_contact.phone is not a usable number",
                field="on_site_contact.phone",
            )
        phone_ciphertext = cipher.encrypt(phone)
    # Free text never reaches storage with markup in it: the name and title are
    # stripped to plain text and capped, so a renderer that forgets to escape
    # still has nothing to execute.
    return {
        "name": clean_text(
            str(name), field="on_site_contact.name", max_length=MAX_CONTACT_NAME_LENGTH
        ),
        "title": clean_text(
            str(title), field="on_site_contact.title", max_length=MAX_CONTACT_TITLE_LENGTH
        ),
        "phone_ciphertext": phone_ciphertext,
    }


def normalise_intake(
    submitted: dict[str, Any] | None,
    cipher: PhoneCipher,
    *,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a submission and return the storable (phone-encrypted) form.

    ``previous`` lets a partial submission fill the remaining gaps: keys that
    are absent keep their stored value, so the advisor can send only what is
    still missing. Unknown keys are rejected rather than silently dropped.
    """

    if submitted is None:
        # Nothing to validate: the stored form (or the platform default) stands.
        return prefill_intake(previous)
    if not isinstance(submitted, dict):
        raise IntakeValidationError("intake must be an object", field="intake")
    unknown = set(submitted) - _ALLOWED_KEYS
    if unknown:
        raise IntakeValidationError(
            "intake has unknown keys", unknown=sorted(unknown)
        )

    stored: dict[str, Any] = dict(previous or {})

    if "move_in_date" in submitted:
        raw_date = submitted["move_in_date"]
        if _is_blank(raw_date):
            stored.pop("move_in_date", None)
        else:
            if not isinstance(raw_date, str):
                raise IntakeValidationError(
                    "move_in_date must be an ISO date string (YYYY-MM-DD)",
                    field="move_in_date",
                )
            try:
                stored["move_in_date"] = date.fromisoformat(raw_date.strip()).isoformat()
            except ValueError as exc:
                raise IntakeValidationError(
                    "move_in_date must be an ISO date string (YYYY-MM-DD)",
                    field="move_in_date",
                ) from exc

    if "on_site_contact" in submitted:
        if _is_blank(submitted["on_site_contact"]):
            stored.pop("on_site_contact", None)
        else:
            stored["on_site_contact"] = _normalise_contact(
                submitted["on_site_contact"], cipher, stored.get("on_site_contact")
            )

    if "headcount" in submitted:
        if _is_blank(submitted["headcount"]):
            stored.pop("headcount", None)
        else:
            stored["headcount"] = _require_int(
                "headcount", submitted["headcount"], minimum=1
            )

    if "access_card_count" in submitted:
        if _is_blank(submitted["access_card_count"]):
            stored.pop("access_card_count", None)
        else:
            stored["access_card_count"] = _require_int(
                "access_card_count", submitted["access_card_count"], minimum=0
            )

    if "special_terms" in submitted:
        terms = submitted["special_terms"]
        if _is_blank(terms):
            stored.pop("special_terms", None)
        else:
            if not isinstance(terms, str):
                raise IntakeValidationError(
                    "special_terms must be a string, use 无 when there is none",
                    field="special_terms",
                )
            cleaned = clean_text(
                terms, field="special_terms", max_length=MAX_SPECIAL_TERMS_LENGTH
            )
            # A value made only of markup cleans down to nothing, so it falls
            # back to the default 无 instead of being stored empty.
            if cleaned:
                stored["special_terms"] = cleaned
            else:
                stored.pop("special_terms", None)

    # 无 is a real answer, so an absent or blank field is stored as that marker
    # rather than left empty: it is never reported as a gap afterwards.
    return prefill_intake(stored)
