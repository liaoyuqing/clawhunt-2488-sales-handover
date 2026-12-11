"""Contact phone numbers are stored encrypted and only decryptable server-side."""

from __future__ import annotations

import json
import logging
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from helpers import COMPLETE_INTAKE, create_handover, headers
from handover.crypto import PhoneCipher, PhoneDecryptionError
from handover.models import SalesHandover

PLAINTEXT = "13900001001"


def test_contact_phone_is_ciphertext_in_the_package(client, caplog):
    with caplog.at_level(logging.DEBUG):
        handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    package = client.get(
        f"/api/v1/handovers/{handover_id}", headers=headers()
    ).json()["package"]

    contact = package["contacts"][0]
    assert contact["name"] == "陈晓帆"
    assert "phone" not in contact
    assert contact["phone_ciphertext"].startswith("v1:")
    assert PLAINTEXT not in json.dumps(package, ensure_ascii=False)
    # the same plaintext must not reach the log stream either
    assert PLAINTEXT not in caplog.text


def test_database_row_never_holds_the_plaintext(client, session):
    create_handover(client)
    row = session.execute(select(SalesHandover)).scalar_one()
    stored = json.dumps(row.package, ensure_ascii=False)
    assert PLAINTEXT not in stored
    assert PLAINTEXT not in json.dumps(row.intake, ensure_ascii=False)


def test_authorised_caller_can_read_the_phone_number(client):
    handover_id = create_handover(client)
    response = client.get(
        f"/api/v1/handovers/{handover_id}/contacts/0/phone", headers=headers()
    )
    assert response.status_code == 200, response.text
    assert response.json()["phone"] == PLAINTEXT
    assert response.json()["handover_id"] == handover_id


def test_out_of_range_contact_is_not_found(client):
    handover_id = create_handover(client)
    response = client.get(
        f"/api/v1/handovers/{handover_id}/contacts/9/phone", headers=headers()
    )
    assert response.status_code == 404, response.text


def test_a_different_key_cannot_decrypt_the_stored_number(client, session, settings):
    create_handover(client)
    row = session.execute(select(SalesHandover)).scalar_one()
    ciphertext = row.package["contacts"][0]["phone_ciphertext"]

    wrong = PhoneCipher(Fernet.generate_key().decode())
    with pytest.raises(PhoneDecryptionError):
        wrong.decrypt(ciphertext)

    assert PhoneCipher(settings.phone_key).decrypt(ciphertext) == PLAINTEXT
    with pytest.raises(PhoneDecryptionError):
        PhoneCipher(settings.phone_key).decrypt("v2:not-a-token")


def test_supplemented_contact_phone_is_encrypted_too(client, session):
    handover_id = create_handover(client)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={
            **{k: v for k, v in COMPLETE_INTAKE.items() if k != "on_site_contact"},
            "on_site_contact": {
                "name": "林可欣",
                "title": "运营总监",
                "phone": "13800009999",
            },
        },
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["intake"]["on_site_contact"]["phone_ciphertext"].startswith("v1:")
    assert "13800009999" not in json.dumps(body, ensure_ascii=False)

    phone = client.get(
        f"/api/v1/handovers/{handover_id}/contacts/0/phone", headers=headers()
    )
    # contacts come from the directory; the intake phone is the on-site contact
    assert phone.json()["phone"] == PLAINTEXT
    stored = session.get(SalesHandover, uuid.UUID(handover_id))
    assert "13800009999" not in json.dumps(stored.intake, ensure_ascii=False)


def test_a_rotated_key_still_decrypts_the_old_ciphertext(settings):
    """Rotation: the new key encrypts, the retired key keeps old values readable."""

    old_key = Fernet.generate_key().decode()
    new_key = Fernet.generate_key().decode()

    legacy = PhoneCipher(old_key).encrypt(PLAINTEXT)
    assert legacy.startswith("v1:")

    rotated = PhoneCipher(new_key, [old_key])
    assert rotated.decrypt(legacy) == PLAINTEXT

    fresh = rotated.encrypt(PLAINTEXT)
    assert PhoneCipher(new_key).decrypt(fresh) == PLAINTEXT
    with pytest.raises(PhoneDecryptionError):
        PhoneCipher(old_key).decrypt(fresh)


def test_without_the_retired_key_old_ciphertext_is_unreadable():
    """The fallback is opt-in: dropping the old key really does cut access."""

    old_key = Fernet.generate_key().decode()
    legacy = PhoneCipher(old_key).encrypt(PLAINTEXT)
    with pytest.raises(PhoneDecryptionError):
        PhoneCipher(Fernet.generate_key().decode()).decrypt(legacy)