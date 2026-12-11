"""Free text is stripped and capped before it can reach a package."""

from __future__ import annotations

import json

from handover.sanitise import (
    MAX_CONTACT_NAME_LENGTH,
    MAX_SPECIAL_TERMS_LENGTH,
    strip_markup,
)
from helpers import COMPLETE_INTAKE, create_handover, headers


def intake_with(**overrides):
    intake = json.loads(json.dumps(COMPLETE_INTAKE))
    intake.update(overrides)
    return intake


def contact_intake(name, title="行政经理"):
    return intake_with(on_site_contact={"name": name, "title": title, "phone": "13900001001"})


def fetch_package(client, handover_id):
    response = client.get(f"/api/v1/handovers/{handover_id}", headers=headers())
    assert response.status_code == 200, response.text
    return response.json()["package"]


def test_a_script_tag_in_the_contact_name_never_reaches_the_package(client):
    handover_id = create_handover(client, intake=contact_intake("<script>alert(1)</script>"))

    package = fetch_package(client, handover_id)
    serialised = json.dumps(package, ensure_ascii=False)
    assert "<script" not in serialised.lower()
    assert "<" not in serialised and ">" not in serialised
    assert package["intake"]["on_site_contact"]["name"] == "alert(1)"


def test_an_entity_encoded_tag_is_decoded_and_then_removed(client):
    handover_id = create_handover(
        client, intake=contact_intake("&lt;img src=x onerror=alert(1)&gt;张三")
    )

    package = fetch_package(client, handover_id)
    serialised = json.dumps(package, ensure_ascii=False)
    assert "<" not in serialised and ">" not in serialised
    assert package["intake"]["on_site_contact"]["name"] == "张三"


def test_bidi_overrides_and_zero_width_characters_are_removed(client):
    handover_id = create_handover(client, intake=contact_intake("张\u202e三\u200b"))

    name = fetch_package(client, handover_id)["intake"]["on_site_contact"]["name"]
    assert name == "张三"
    assert "\u202e" not in name and "\u200b" not in name


def test_a_contact_name_over_the_limit_is_refused(client):
    too_long = "甲" * (MAX_CONTACT_NAME_LENGTH + 1)

    handover_id = create_handover(client)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json=contact_intake(too_long),
        headers=headers(),
    )

    assert response.status_code == 422, response.text
    details = response.json()["error"]["details"]
    assert details["field"] == "on_site_contact.name"
    assert details["max_length"] == MAX_CONTACT_NAME_LENGTH


def test_a_contact_name_at_the_limit_is_accepted(client):
    at_limit = "甲" * MAX_CONTACT_NAME_LENGTH
    handover_id = create_handover(client, intake=contact_intake(at_limit))

    assert fetch_package(client, handover_id)["intake"]["on_site_contact"]["name"] == at_limit


def test_special_terms_over_the_limit_is_refused(client):
    too_long = "特" * (MAX_SPECIAL_TERMS_LENGTH + 1)

    handover_id = create_handover(client)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json=intake_with(special_terms=too_long),
        headers=headers(),
    )

    assert response.status_code == 422, response.text
    details = response.json()["error"]["details"]
    assert details["field"] == "special_terms"
    assert details["max_length"] == MAX_SPECIAL_TERMS_LENGTH


def test_markup_inside_special_terms_is_stripped_not_stored(client):
    handover_id = create_handover(
        client, intake=intake_with(special_terms="<b>允许</b><script>x</script>周末施工")
    )

    stored = fetch_package(client, handover_id)["intake"]["special_terms"]
    assert stored == "允许x周末施工"
    assert "<" not in stored and ">" not in stored


def test_special_terms_made_only_of_markup_falls_back_to_the_default(client):
    handover_id = create_handover(client, intake=intake_with(special_terms="<b></b>"))

    body = client.get(f"/api/v1/handovers/{handover_id}", headers=headers())
    assert body.status_code == 200, body.text
    # the markup is stripped, nothing is left to store, so 无 is stored instead
    assert body.json()["missing_fields"] == []
    assert body.json()["intake"]["special_terms"] == "无"


def test_the_stripper_keeps_ordinary_text_untouched():
    assert strip_markup("  陈晓帆  行政经理 ") == "陈晓帆 行政经理"
    assert strip_markup("折扣俱乐部 Discount Club（虚构）") == "折扣俱乐部 Discount Club（虚构）"
    assert strip_markup("<a href=\"x\">链接</a>文本") == "链接文本"
