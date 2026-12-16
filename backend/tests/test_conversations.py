from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.models.user import UserRole
from tests.conftest import make_retailer, make_user


URL = "/api/v1/conversations/"


def code(response) -> str:
    return response.json()["detail"]["code"]


def create(client, headers, retailer_id, **extra):
    return client.post(URL, json={"retailer_id": retailer_id, **extra}, headers=headers)


def say(client, headers, conversation_id, text_="hello", sender="RETAILER", **extra):
    direction = "INBOUND" if sender == "RETAILER" else "OUTBOUND"
    return client.post(
        f"{URL}{conversation_id}/messages",
        json={"direction": direction, "sender_type": sender, "content": text_, **extra},
        headers=headers,
    )


def events(client, headers, conversation_id) -> list[dict]:
    return client.get(f"{URL}{conversation_id}/events", headers=headers).json()


@pytest.fixture()
def retailer(client, headers) -> dict:
    return make_retailer(client, headers)


@pytest.fixture()
def conversation(client, staff_headers, retailer) -> dict:
    response = create(client, staff_headers, retailer["id"])
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture()
def second_staff_headers(session, headers) -> dict:
    user = make_user(session, headers["X-Distributor-ID"], UserRole.STAFF)
    return {**headers, "X-User-ID": str(user.id)}


@pytest.fixture()
def foreign_headers(session, other_headers) -> dict:
    """An OWNER of an unrelated distributor."""
    user = make_user(session, other_headers["X-Distributor-ID"], UserRole.OWNER)
    return {**other_headers, "X-User-ID": str(user.id)}


# --- creation ---------------------------------------------------------------

def test_create_conversation(client, staff_headers, retailer, conversation):
    assert conversation["status"] == "ACTIVE"
    assert conversation["channel"] == "WHATSAPP"
    assert conversation["retailer_id"] == retailer["id"]
    assert conversation["distributor_id"] == staff_headers["X-Distributor-ID"]
    assert conversation["assigned_user_id"] is None
    assert conversation["last_message_at"] is None

    [event] = events(client, staff_headers, conversation["id"])
    assert event["event_type"] == "CREATED"
    assert event["actor_user_id"] == staff_headers["X-User-ID"]


def test_create_rejects_client_distributor_and_status(client, staff_headers, retailer):
    for extra in ({"distributor_id": str(uuid4())}, {"status": "HANDOFF"}):
        assert create(client, staff_headers, retailer["id"], **extra).status_code == 422


def test_create_requires_user(client, headers, retailer):
    assert create(client, headers, retailer["id"]).status_code == 422  # X-User-ID missing


def test_one_open_conversation_per_retailer(client, staff_headers, retailer, conversation):
    response = create(client, staff_headers, retailer["id"])
    assert response.status_code == 409
    assert code(response) == "OPEN_CONVERSATION_EXISTS"
    assert response.json()["detail"]["conversation_id"] == conversation["id"]


def test_create_for_other_tenants_retailer(client, foreign_headers, retailer):
    response = create(client, foreign_headers, retailer["id"])
    assert response.status_code == 422
    assert code(response) == "RETAILER_NOT_FOUND"


def test_create_for_inactive_retailer(client, staff_headers, retailer):
    client.delete(f"/api/v1/retailers/{retailer['id']}", headers=staff_headers)
    response = create(client, staff_headers, retailer["id"])
    assert response.status_code == 422
    assert code(response) == "RETAILER_INACTIVE"


def test_external_conversation_id_unique_among_open(client, staff_headers, retailer):
    create(client, staff_headers, retailer["id"], external_conversation_id="ext-1")
    other = make_retailer(client, staff_headers, phone="9000000001")
    response = create(client, staff_headers, other["id"], external_conversation_id="ext-1")
    assert response.status_code == 409
    assert code(response) == "EXTERNAL_CONVERSATION_ID_TAKEN"


# --- retrieval, filters, pagination -----------------------------------------

def test_list_sorting_filters_and_pagination(client, staff_headers, owner_headers):
    retailers = [make_retailer(client, staff_headers, phone=f"900000000{i}") for i in range(3)]
    convs = [create(client, staff_headers, r["id"]).json() for r in retailers]
    # convs[0] gets a message first, then convs[2]; convs[1] has none.
    say(client, staff_headers, convs[0]["id"])
    say(client, staff_headers, convs[2]["id"])

    ids = lambda resp: [c["id"] for c in resp.json()]  # noqa: E731
    listed = client.get(URL, headers=staff_headers)
    assert ids(listed) == [convs[2]["id"], convs[0]["id"], convs[1]["id"]]

    ascending = client.get(URL, params={"sort": "last_message_at"}, headers=staff_headers)
    assert ids(ascending) == [convs[0]["id"], convs[2]["id"], convs[1]["id"]]

    page = client.get(URL, params={"skip": 1, "limit": 1}, headers=staff_headers)
    assert ids(page) == [convs[0]["id"]]

    by_retailer = client.get(URL, params={"retailer_id": retailers[1]["id"]}, headers=staff_headers)
    assert ids(by_retailer) == [convs[1]["id"]]

    client.post(f"{URL}{convs[1]['id']}/handoff", json={"reason": "Complaint"}, headers=staff_headers)
    handed = client.get(URL, params={"status": "HANDOFF"}, headers=staff_headers)
    assert ids(handed) == [convs[1]["id"]]

    mine = client.get(URL, params={"assigned_user_id": staff_headers["X-User-ID"]}, headers=staff_headers)
    assert ids(mine) == [convs[1]["id"]]

    assert client.get(URL, params={"limit": 101}, headers=staff_headers).status_code == 422
    assert client.get(URL, params={"sort": "name"}, headers=staff_headers).status_code == 422


def test_tenant_isolation(client, staff_headers, foreign_headers, conversation):
    cid = conversation["id"]
    assert client.get(URL, headers=foreign_headers).json() == []
    assert client.get(f"{URL}{cid}", headers=foreign_headers).status_code == 404
    assert client.get(f"{URL}{cid}/messages", headers=foreign_headers).status_code == 404
    assert client.get(f"{URL}{cid}/events", headers=foreign_headers).status_code == 404
    assert client.patch(f"{URL}{cid}", json={"external_conversation_id": "x"},
                        headers=foreign_headers).status_code == 404
    assert client.post(f"{URL}{cid}/assign", json={"user_id": foreign_headers["X-User-ID"]},
                       headers=foreign_headers).status_code == 404
    assert client.post(f"{URL}{cid}/handoff", json={"reason": "x"},
                       headers=foreign_headers).status_code == 404
    assert client.post(f"{URL}{cid}/close", headers=foreign_headers).status_code == 404
    assert say(client, foreign_headers, cid).status_code == 404


def test_patch_only_external_id(client, staff_headers, conversation):
    cid = conversation["id"]
    response = client.patch(f"{URL}{cid}", json={"external_conversation_id": "kc-9"}, headers=staff_headers)
    assert response.status_code == 200
    assert response.json()["external_conversation_id"] == "kc-9"

    for body in ({"status": "CLOSED"}, {"assigned_user_id": str(uuid4())}, {"retailer_id": str(uuid4())}):
        assert client.patch(f"{URL}{cid}", json=body, headers=staff_headers).status_code == 422


# --- assignment -------------------------------------------------------------

def test_owner_assigns_and_unassigns(client, owner_headers, staff_headers, conversation):
    cid = conversation["id"]
    staff_id = staff_headers["X-User-ID"]
    response = client.post(f"{URL}{cid}/assign", json={"user_id": staff_id, "reason": "Big account"},
                           headers=owner_headers)
    assert response.status_code == 200
    assert response.json()["assigned_user_id"] == staff_id
    assert response.json()["status"] == "ACTIVE"

    response = client.post(f"{URL}{cid}/assign", json={"user_id": None}, headers=owner_headers)
    assert response.json()["assigned_user_id"] is None

    history = events(client, owner_headers, cid)
    assert [e["event_type"] for e in history] == ["CREATED", "ASSIGNED", "UNASSIGNED"]
    assert history[1]["to_assigned_user_id"] == staff_id
    assert history[1]["actor_user_id"] == owner_headers["X-User-ID"]
    assert history[1]["reason"] == "Big account"
    assert history[2]["from_assigned_user_id"] == staff_id


def test_staff_can_only_claim_for_self(client, staff_headers, second_staff_headers, owner_headers, conversation):
    cid = conversation["id"]
    response = client.post(f"{URL}{cid}/assign", json={"user_id": second_staff_headers["X-User-ID"]},
                           headers=staff_headers)
    assert response.status_code == 403
    assert code(response) == "OWNER_REQUIRED"

    response = client.post(f"{URL}{cid}/assign", json={"user_id": staff_headers["X-User-ID"]},
                           headers=staff_headers)
    assert response.status_code == 200
    # Another staff member cannot unassign someone else.
    response = client.post(f"{URL}{cid}/assign", json={"user_id": None}, headers=second_staff_headers)
    assert response.status_code == 403


def test_cannot_assign_foreign_or_unknown_user(client, owner_headers, foreign_headers, conversation):
    for user_id in (foreign_headers["X-User-ID"], str(uuid4())):
        response = client.post(f"{URL}{conversation['id']}/assign", json={"user_id": user_id},
                               headers=owner_headers)
        assert response.status_code == 422
        assert code(response) == "USER_NOT_FOUND"


# --- handoff, resume, close -------------------------------------------------

def handoff(client, headers, cid, **body):
    return client.post(f"{URL}{cid}/handoff", json={"reason": "Retailer asked for a human", **body},
                       headers=headers)


def test_handoff_assigns_and_records_reason(client, staff_headers, conversation):
    response = handoff(client, staff_headers, conversation["id"])
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "HANDOFF"
    assert body["assigned_user_id"] == staff_headers["X-User-ID"]

    event = events(client, staff_headers, conversation["id"])[-1]
    assert event["event_type"] == "HANDOFF"
    assert event["from_status"] == "ACTIVE" and event["to_status"] == "HANDOFF"
    assert event["reason"] == "Retailer asked for a human"


def test_handoff_to_colleague_and_validation(client, staff_headers, second_staff_headers, conversation):
    cid = conversation["id"]
    assert client.post(f"{URL}{cid}/handoff", json={}, headers=staff_headers).status_code == 422
    assert client.post(f"{URL}{cid}/handoff", json={"reason": " "}, headers=staff_headers).status_code == 422

    response = handoff(client, staff_headers, cid, user_id=second_staff_headers["X-User-ID"])
    assert response.json()["assigned_user_id"] == second_staff_headers["X-User-ID"]

    again = handoff(client, staff_headers, cid)
    assert again.status_code == 409
    assert code(again) == "ALREADY_HANDED_OFF"


def test_ai_cannot_override_human(client, staff_headers, second_staff_headers, owner_headers, conversation):
    cid = conversation["id"]
    assert say(client, staff_headers, cid, "AI reply", sender="AI_AGENT").status_code == 201
    handoff(client, staff_headers, cid)

    response = say(client, staff_headers, cid, "AI reply", sender="AI_AGENT")
    assert response.status_code == 409
    assert code(response) == "AI_NOT_IN_CONTROL"

    # Other staff cannot speak, unassign, take over, resume or close.
    assert code(say(client, second_staff_headers, cid, "hi", sender="STAFF")) == "CONVERSATION_ASSIGNED_TO_OTHER"
    assert client.post(f"{URL}{cid}/assign", json={"user_id": second_staff_headers["X-User-ID"]},
                       headers=second_staff_headers).status_code == 403
    assert client.post(f"{URL}{cid}/resume-ai", headers=second_staff_headers).status_code == 403
    assert client.post(f"{URL}{cid}/close", headers=second_staff_headers).status_code == 403

    # The assignee and the owner can.
    assert say(client, staff_headers, cid, "Main dekh raha hoon", sender="STAFF").status_code == 201
    assert say(client, owner_headers, cid, "Owner here", sender="STAFF").status_code == 201

    # Retailer messages are still recorded during handoff.
    assert say(client, staff_headers, cid, "ok").status_code == 201
    assert client.get(f"{URL}{cid}", headers=staff_headers).json()["status"] == "HANDOFF"


def test_handoff_cannot_be_unassigned(client, owner_headers, staff_headers, conversation):
    handoff(client, staff_headers, conversation["id"])
    response = client.post(f"{URL}{conversation['id']}/assign", json={"user_id": None}, headers=owner_headers)
    assert response.status_code == 409
    assert code(response) == "HANDOFF_REQUIRES_ASSIGNEE"


def test_owner_can_transfer_handoff(client, owner_headers, staff_headers, second_staff_headers, conversation):
    handoff(client, staff_headers, conversation["id"])
    response = client.post(f"{URL}{conversation['id']}/assign",
                           json={"user_id": second_staff_headers["X-User-ID"]}, headers=owner_headers)
    assert response.status_code == 200
    assert response.json()["status"] == "HANDOFF"
    assert response.json()["assigned_user_id"] == second_staff_headers["X-User-ID"]


def test_resume_ai(client, staff_headers, conversation):
    cid = conversation["id"]
    not_handed = client.post(f"{URL}{cid}/resume-ai", headers=staff_headers)
    assert not_handed.status_code == 409
    assert code(not_handed) == "NOT_HANDED_OFF"

    handoff(client, staff_headers, cid)
    response = client.post(f"{URL}{cid}/resume-ai", json={"reason": "Resolved"}, headers=staff_headers)
    assert response.status_code == 200
    assert response.json()["status"] == "ACTIVE"

    assert say(client, staff_headers, cid, "AI back", sender="AI_AGENT").status_code == 201
    event = events(client, staff_headers, cid)[-1]
    assert event["event_type"] == "AI_RESUMED" and event["reason"] == "Resolved"


def test_close_preserves_history_and_allows_new_conversation(client, staff_headers, retailer, conversation):
    cid = conversation["id"]
    say(client, staff_headers, cid, "order please")
    handoff(client, staff_headers, cid)

    response = client.post(f"{URL}{cid}/close", json={"reason": "Done"}, headers=staff_headers)
    assert response.status_code == 200
    assert response.json()["status"] == "CLOSED"

    assert code(client.post(f"{URL}{cid}/close", headers=staff_headers)) == "CONVERSATION_CLOSED"
    assert code(say(client, staff_headers, cid)) == "CONVERSATION_CLOSED"
    assert code(handoff(client, staff_headers, cid)) == "CONVERSATION_CLOSED"
    assert code(client.patch(f"{URL}{cid}", json={"external_conversation_id": "x"},
                             headers=staff_headers)) == "CONVERSATION_CLOSED"

    # History is intact and a fresh conversation can start.
    messages = client.get(f"{URL}{cid}/messages", headers=staff_headers).json()
    assert [m["content"] for m in messages] == ["order please"]
    assert [e["event_type"] for e in events(client, staff_headers, cid)] == ["CREATED", "HANDOFF", "CLOSED"]

    new = create(client, staff_headers, retailer["id"])
    assert new.status_code == 201
    listed = client.get(URL, params={"retailer_id": retailer["id"]}, headers=staff_headers).json()
    assert {c["id"] for c in listed} == {cid, new.json()["id"]}


def test_conversation_events_are_immutable(client, session, staff_headers, conversation):
    for statement in ("UPDATE conversation_events SET reason = 'x'", "DELETE FROM conversation_events"):
        with pytest.raises(DBAPIError, match="immutable"):
            with session.begin_nested():
                session.execute(text(statement))
