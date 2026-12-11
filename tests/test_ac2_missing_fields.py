"""AC2: a handover missing the move-in date reports it in missing_fields."""

from __future__ import annotations

import uuid

from helpers import (
    COMPLETE_INTAKE,
    MANAGER_A,
    create_handover,
    headers,
)

# The four fields that are a real gap when blank. ``special_terms`` is
# mandatory too, but the platform pre-fills it with 「无」 (see the module under
# test), so it is never reported here.
REQUIRED = [
    "move_in_date",
    "on_site_contact",
    "headcount",
    "access_card_count",
]


def fetch(client, handover_id):
    response = client.get(f"/api/v1/handovers/{handover_id}", headers=headers())
    assert response.status_code == 200, response.text
    return response.json()


def test_a_signed_event_leaves_the_four_real_gaps(client):
    handover_id = create_handover(client)
    body = fetch(client, handover_id)

    assert body["missing_fields"] == REQUIRED
    assert body["is_complete"] is False
    assert body["status"] == "pending_claim"
    # The event named the contract only: the form carries the platform default
    # for special_terms and nothing else.
    assert body["intake"] == {"special_terms": "无"}


def test_only_the_move_in_date_can_be_missing(client):
    intake = dict(COMPLETE_INTAKE)
    intake.pop("move_in_date")
    handover_id = create_handover(client, intake=intake)

    body = fetch(client, handover_id)
    assert body["missing_fields"] == ["move_in_date"]
    assert body["is_complete"] is False
    assert body["package"]["completeness"] == {
        "missing_fields": ["move_in_date"],
        "intake_complete": False,
    }


def test_supplementary_form_can_fill_only_the_gap(client):
    intake = dict(COMPLETE_INTAKE)
    intake.pop("move_in_date")
    handover_id = create_handover(client, intake=intake)

    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"move_in_date": "2027-01-05"},
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["missing_fields"] == []
    # a filled form is ready to claim, not handed over yet
    assert body["is_complete"] is False
    assert body["status"] == "pending_claim"
    # the untouched fields survive the patch
    assert body["intake"]["headcount"] == 36
    assert body["intake"]["on_site_contact"]["name"] == "陈晓帆"


def test_missing_move_in_date_blocks_the_claim(client):
    intake = dict(COMPLETE_INTAKE)
    intake.pop("move_in_date")
    handover_id = create_handover(client, intake=intake)

    response = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={},
        headers=headers(MANAGER_A, "member_manager"),
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "handover_incomplete"
    assert "move_in_date" in error["details"]["missing_fields"]


def test_returned_handover_reopens_once_the_gap_is_filled(client):
    handover_id = create_handover(client)

    returned = client.post(
        f"/api/v1/handovers/{handover_id}/return",
        json={"reason": "请补充计划入驻日期与门禁卡数量"},
        headers=headers(MANAGER_A, "member_manager"),
    )
    assert returned.status_code == 200, returned.text
    assert returned.json()["status"] == "returned_for_info"
    assert returned.json()["missing_fields"] == REQUIRED

    filled = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json=COMPLETE_INTAKE,
        headers=headers(),
    )
    assert filled.status_code == 200, filled.text
    body = filled.json()
    assert body["status"] == "pending_claim"
    assert body["missing_fields"] == []
    assert body["return_reason"] is not None


def test_blank_strings_count_as_missing(client):
    intake = dict(COMPLETE_INTAKE)
    intake["move_in_date"] = "   "
    intake["special_terms"] = "无"
    handover_id = create_handover(client, intake=intake)

    body = fetch(client, handover_id)
    assert body["missing_fields"] == ["move_in_date"]


def test_special_terms_none_is_a_legitimate_answer(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    body = fetch(client, handover_id)
    assert body["missing_fields"] == []
    assert body["intake"]["special_terms"] == "无"


def test_invalid_headcount_is_rejected(client):
    handover_id = create_handover(client)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"headcount": 0},
        headers=headers(),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "intake_invalid"


def test_unknown_intake_key_is_rejected(client):
    handover_id = create_handover(client)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"parking_spots": 3},
        headers=headers(),
    )
    assert response.status_code == 422, response.text
    assert "parking_spots" in str(response.json())


def test_special_terms_is_pre_filled_with_none(client):
    """「特殊约定（无则填「无」）」: blank is filled in, a real value replaces it."""

    # 1) absent, empty or blank all become 无 — and never a missing field.
    #    A distinct contract per case: one handover per contract, so reusing
    #    CONTRACT_A would be absorbed as a duplicate.
    for blank in ("", "   ", None):
        intake = dict(COMPLETE_INTAKE)
        intake["special_terms"] = blank
        handover_id = create_handover(client, intake=intake, contract_id=uuid.uuid4())
        body = fetch(client, handover_id)
        assert "special_terms" not in body["missing_fields"], blank
        assert body["intake"]["special_terms"] == "无", blank
        assert body["package"]["intake"]["special_terms"] == "无", blank

    # 2) a non-string is still refused at the door
    handover_id = create_handover(client)
    refused = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"special_terms": 123},
        headers=headers(),
    )
    # rejected at the request-model boundary (FastAPI's own 422 envelope)
    assert refused.status_code == 422, refused.text
    assert "special_terms" in refused.text

    # 3) a real agreement replaces the default, in the stored form and package
    accepted = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"special_terms": "免租期 30 天"},
        headers=headers(),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["intake"]["special_terms"] == "免租期 30 天"
    assert "special_terms" not in accepted.json()["missing_fields"]


def test_the_created_package_carries_the_pre_filled_default(client):
    intake = {
        "move_in_date": "2027-01-05",
        "on_site_contact": {"name": "陈晓帆", "title": "行政经理", "phone": "13900001001"},
        "headcount": 36,
        "access_card_count": 30,
    }
    handover_id = create_handover(client, intake=intake, contract_id=uuid.uuid4())
    body = fetch(client, handover_id)
    assert body["missing_fields"] == []
    assert body["intake"]["special_terms"] == "无"
    assert body["package"]["intake"]["special_terms"] == "无"
    assert body["package"]["completeness"]["intake_complete"] is True


def test_a_placeholder_phone_is_reported_as_missing(client, session):
    """A ciphertext that cannot be opened is not a phone number.

    Emptiness alone would accept any placeholder written into the column, so
    the completeness check decrypts the stored value and counts a value that
    fails to open as a missing on-site contact.
    """

    from sqlalchemy import text

    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    assert fetch(client, handover_id)["missing_fields"] == []

    session.execute(
        text(
            "update sales_handovers set intake = jsonb_set(intake, "
            "'{on_site_contact,phone_ciphertext}', to_jsonb('v1:not-a-real-token'::text)) "
            "where id = :id"
        ),
        {"id": handover_id},
    )
    session.commit()

    body = fetch(client, handover_id)
    assert body["missing_fields"] == ["on_site_contact"]
    assert body["is_complete"] is False
    assert body["package"]["completeness"]["intake_complete"] is False

    claim = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={},
        headers=headers(MANAGER_A, "member_manager"),
    )
    assert claim.status_code == 409, claim.text
    assert "on_site_contact" in claim.json()["error"]["details"]["missing_fields"]

    # The advisor can repair it: a fresh number re-encrypts and the gap closes.
    fixed = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"on_site_contact": {"name": "陈晓帆", "title": "行政经理", "phone": "13900001001"}},
        headers=headers(),
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["missing_fields"] == []
