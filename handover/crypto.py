"""Reversible encryption for contact phone numbers (Fernet / AES-CBC+HMAC)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from .errors import HandoverError

CIPHERTEXT_PREFIX = "v1:"


class PhoneDecryptionError(HandoverError):
    status_code = 500
    code = "phone_decryption_failed"


class PhoneCipher:
    """Encrypts phone numbers before they are persisted or published.

    The key is supplied by ``HANDOVER_PHONE_KEY`` (a 32-byte urlsafe base64
    Fernet key). Rotation requires re-encrypting stored values; the version
    prefix keeps old and new ciphertexts distinguishable.
    """

    def __init__(self, key: str) -> None:
        if not key:
            raise ValueError("phone encryption key is empty")
        try:
            self._fernet = Fernet(key.encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise ValueError("HANDOVER_PHONE_KEY is not a valid Fernet key") from exc

    def encrypt(self, plaintext: str) -> str:
        if not isinstance(plaintext, str) or not plaintext.strip():
            raise ValueError("phone number is empty")
        token = self._fernet.encrypt(plaintext.strip().encode("utf-8")).decode("ascii")
        return CIPHERTEXT_PREFIX + token

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext.startswith(CIPHERTEXT_PREFIX):
            raise PhoneDecryptionError("ciphertext version prefix is unknown")
        try:
            return self._fernet.decrypt(
                ciphertext[len(CIPHERTEXT_PREFIX) :].encode("ascii")
            ).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise PhoneDecryptionError("ciphertext cannot be decrypted") from exc

    @staticmethod
    def mask(plaintext: str) -> str:
        """Display helper: keep the first three and last four digits."""

        digits = "".join(ch for ch in plaintext if ch.isdigit())
        if len(digits) < 8:
            return "***"
        return f"{digits[:3]}****{digits[-4:]}"
