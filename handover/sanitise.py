"""Plain-text normalisation for every free-text field that reaches a package.

The package is rendered by a frontend we do not control, and the intake form is
supplied by an advisor, so a stored ``<script>`` would become stored XSS the
moment somebody forgets to escape on the way out. Rather than trust every
renderer, the value is reduced to plain text once, here, on the way in: what
the database holds contains no tags at all.

Length caps sit next to the stripper because an unbounded field is the other
half of the same problem: a 2 MB ``special_terms`` is a denial of service in a
list view. The caps are part of the public contract, so they live in named
constants and are reported back to the caller in the 422 body.
"""

from __future__ import annotations

import html
import re

from .errors import IntakeValidationError

# Max characters per free-text field. Chosen to fit the UI without wrapping and
# to keep one row small enough that a list query stays cheap.
MAX_CONTACT_NAME_LENGTH: int = 64
MAX_CONTACT_TITLE_LENGTH: int = 64
MAX_COMPANY_TEXT_LENGTH: int = 128
MAX_SPECIAL_TERMS_LENGTH: int = 500
MAX_ADVISOR_NOTE_LENGTH: int = 1000

# An angle-bracket tag, with the closing bracket optional: a truncated
# ``<script`` is still enough to break a careless renderer.
_TAG = re.compile(r"<[^>]*>?")
# Control characters, plus the zero-width and bidi-override ranges that are
# used to smuggle text past a reviewer reading the stored value.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e]")


def strip_markup(value: str) -> str:
    """Return plain text: decode entities, drop tags, collapse whitespace."""

    # Decode first, because ``&lt;script&gt;`` is a tag once decoded, and decode
    # again afterwards, because stripping a tag can expose a fresh entity.
    text = html.unescape(value)
    text = _TAG.sub("", text)
    text = html.unescape(text)
    text = _TAG.sub("", text)
    text = _CONTROL.sub("", text)
    return " ".join(text.split())


def clean_text(value: str, *, field: str, max_length: int) -> str:
    """Return the storable form of one free-text field, or raise a 422."""

    cleaned = strip_markup(value)
    if len(cleaned) > max_length:
        raise IntakeValidationError(
            f"{field} must be at most {max_length} characters",
            field=field,
            max_length=max_length,
        )
    return cleaned
