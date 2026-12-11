"""Reversible encryption for contact phone numbers (Fernet / AES-CBC+HMAC)."""

from __future__ import annotations

from collections.abc import Iterable

from cryptography.fernet import Fernet, InvalidToken

from .errors import HandoverError

CIPHERTEXT_PREFIX = "v1:"


class PhoneDecryptionError(HandoverError):
    status_code = 500
    code = "phone_decryption_failed"


class PhoneCipher:
    """Encrypts phone numbers before they are persisted or published.

    The key comes from ``HANDOVER_PHONE_KEY`` only — a 32-byte urlsafe base64
    Fernet key, never a literal in the repository. ``previous_keys`` carries the
    retired keys (from ``HANDOVER_PHONE_KEY_PREV``, comma separated) so a value
    written before a rotation still decrypts while new writes use the current
    key. Once every stored value has been re-encrypted the old key is dropped.
    """

    def __init__(self, key: str, previous_keys: Iterable[str] = ()) -> None:
        if not key:
            raise ValueError("phone encryption key is empty")
        self._fernet = self._load(key, "HANDOVER_PHONE_KEY")
        # Newest first: decryption walks the ring and stops at the first hit.
        self._older = [
            self._load(item, "HANDOVER_PHONE_KEY_PREV")
            for item in previous_keys
            if item and item.strip() and item.strip() != key
        ]

    @staticmethod
    def _load(key: str, source: str) -> Fernet:
        try:
            return Fernet(key.strip().encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{source} is not a valid Fernet key") from exc

    def encrypt(self, plaintext: str) -> str:
        if not isinstance(plaintext, str) or not plaintext.strip():
            raise ValueError("phone number is empty")
        token = self._fernet.encrypt(plaintext.strip().encode("utf-8")).decode("ascii")
        return CIPHERTEXT_PREFIX + token

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext.startswith(CIPHERTEXT_PREFIX):
            raise PhoneDecryptionError("ciphertext version prefix is unknown")
        payload = ciphertext[len(CIPHERTEXT_PREFIX) :].encode("ascii")
        for fernet in (self._fernet, *self._older):
            try:
                return fernet.decrypt(payload).decode("utf-8")
            except (InvalidToken, ValueError):
                continue
        raise PhoneDecryptionError("ciphertext cannot be decrypted")

    @staticmethod
    def mask(plaintext: str) -> str:
        """Display helper: keep the first three and last four digits."""

        digits = "".join(ch for ch in plaintext if ch.isdigit())
        if len(digits) < 8:
            return "***"
        return f"{digits[:3]}****{digits[-4:]}"
