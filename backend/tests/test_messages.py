from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.models.message import MessageProcessingStatus as P
from src.models.user import UserRole
from src.services import message_service
from src.services.exceptions import ConflictError
from tests.conftest import make_retailer, make_user


CONV = "/api/v1/conversations/"
MSG = "/api/v1/messages/"


def code(response) -> str:
    return response.json()["detail"]["code"]


@pytest.fixture()
def conversation(client, staff_headers) -> dict:
    retailer = make_retailer(client, staff_headers)
    return client.post(CONV, json={"retailer_id": retailer["id"]}, headers=staff_headers).json()


def post(client, headers, cid, **body):
    payload = {"direction": "INBOUND", "sender_type": "RETAILER", "content": "2 crate Thums Up", **body}
    return client.post(f"{CONV}{cid}/messages", json=payload, headers=headers)


def test_create_inbound_text_message(client, staff_headers, conversation):
    response = post(client, staff_headers, conversation["id"], external_message_id="wamid-1")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["direction"] == "INBOUND"
    assert body["sender_type"] == "RETAILER"
    assert body["message_type"] == "TEXT"
    assert body["content"] == "2 crate Thums Up"
    assert body["processing_status"] == "RECEIVED"
    assert body["processed_at"] is None
    assert body["sender_user_id"] is None
    assert body["metadata"] == {}

    conv = client.get(f"{CONV}{conversation['id']}", headers=staff_headers).json()
    assert conv["last_message_at"] == body["created_at"]

    assert client.get(f"{MSG}{body['id']}", headers=staff_headers).json() == body


def test_voice_message_metadata(client, staff_headers, conversation):
    response = post(
        client, staff_headers, conversation["id"],
        message_type="AUDIO", content=None, media_url="https://media.example.com/v/1.ogg",
        metadata={"mime_type": "audio/ogg", "duration_seconds": 7.5, "file_size_bytes": 20480},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["content"] is None
    assert body["media_url"] == "https://media.example.com/v/1.ogg"
    assert body["metadata"] == {"mime_type": "audio/ogg", "duration_seconds": 7.5, "file_size_bytes": 20480}


def test_staff_message_attributed_to_current_user(client, staff_headers, conversation):
    response = post(client, staff_headers, conversation["id"], direction="OUTBOUND", sender_type="STAFF",
                    content="Kal tak aa jayega")
    body = response.json()
    assert body["sender_user_id"] == staff_headers["X-User-ID"]
    assert body["processing_status"] == "PROCESSED"  # outbound: nothing to process

    spoofed = post(client, staff_headers, conversation["id"], direction="OUTBOUND", sender_type="STAFF",
                   sender_user_id=str(uuid4()))
    assert spoofed.status_code == 422


@pytest.mark.parametrize("body", [
    {"direction": "INBOUND", "sender_type": "STAFF"},
    {"direction": "OUTBOUND", "sender_type": "RETAILER"},
    {"message_type": "TEXT", "content": None},
    {"message_type": "TEXT", "content": "   "},
    {"metadata": {"phone_contacts": ["+91..."]}},  # unknown metadata keys are not stored
    {"media_url": "not-a-url"},
    {"content": "x" * 4097},
    {"processing_status": "PROCESSED"},
    {"distributor_id": str(uuid4())},
])
def test_invalid_message_rejected(client, staff_headers, conversation, body):
    assert post(client, staff_headers, conversation["id"], **body).status_code == 422


def test_duplicate_external_message_id(client, staff_headers, other_headers, session, conversation):
    first = post(client, staff_headers, conversation["id"], external_message_id="wamid-dup").json()
    response = post(client, staff_headers, conversation["id"], external_message_id="wamid-dup", content="again")
    assert response.status_code == 409
    assert code(response) == "DUPLICATE_EXTERNAL_MESSAGE"
    assert response.json()["detail"]["message_id"] == first["id"]

    # Duplicate check spans the tenant's conversations...
    other_retailer = make_retailer(client, staff_headers, phone="9000000009")
    other_conv = client.post(CONV, json={"retailer_id": other_retailer["id"]}, headers=staff_headers).json()
    assert post(client, staff_headers, other_conv["id"], external_message_id="wamid-dup").status_code == 409

    # ...but not other tenants.
    owner = make_user(session, other_headers["X-Distributor-ID"], UserRole.OWNER)
    foreign = {**other_headers, "X-User-ID": str(owner.id)}
    foreign_retailer = make_retailer(client, foreign)
    foreign_conv = client.post(CONV, json={"retailer_id": foreign_retailer["id"]}, headers=foreign).json()
    assert post(client, foreign, foreign_conv["id"], external_message_id="wamid-dup").status_code == 201

    messages = client.get(f"{CONV}{conversation['id']}/messages", headers=staff_headers).json()
    assert len(messages) == 1


def test_history_ordering_and_pagination(client, staff_headers, conversation):
    cid = conversation["id"]
    ids = [post(client, staff_headers, cid, content=f"m{i}").json()["id"] for i in range(5)]

    listed = client.get(f"{CONV}{cid}/messages", headers=staff_headers).json()
    assert [m["id"] for m in listed] == ids

    newest = client.get(f"{CONV}{cid}/messages", params={"order": "desc", "limit": 2}, headers=staff_headers)
    assert [m["id"] for m in newest.json()] == ids[::-1][:2]

    page = client.get(f"{CONV}{cid}/messages", params={"skip": 2, "limit": 2}, headers=staff_headers)
    assert [m["id"] for m in page.json()] == ids[2:4]


def test_message_tenant_isolation(client, staff_headers, other_headers, conversation):
    message = post(client, staff_headers, conversation["id"]).json()
    assert client.get(f"{MSG}{message['id']}", headers=other_headers).status_code == 404
    assert client.get(f"{MSG}{uuid4()}", headers=staff_headers).status_code == 404


def test_messages_cannot_be_edited_or_deleted_via_api(client, staff_headers, conversation):
    message = post(client, staff_headers, conversation["id"]).json()
    for method in ("put", "patch", "delete"):
        response = getattr(client, method)(f"{MSG}{message['id']}", headers=staff_headers)
        assert response.status_code == 405


def test_messages_immutable_in_database(client, session, staff_headers, conversation):
    message = post(client, staff_headers, conversation["id"]).json()
    mid = {"id": message["id"]}

    for statement in (
        "UPDATE messages SET content = 'tampered' WHERE id = :id",
        "UPDATE messages SET metadata = '{\"x\": 1}' WHERE id = :id",
        "DELETE FROM messages WHERE id = :id",
    ):
        with pytest.raises(DBAPIError, match="messages"):
            with session.begin_nested():
                session.execute(text(statement), mid)

    # Processing fields are the controlled exception.
    with session.begin_nested():
        session.execute(text("UPDATE messages SET processing_status = 'PROCESSING' WHERE id = :id"), mid)


def test_processing_status_transitions(client, session, staff_headers, conversation):
    message = post(client, staff_headers, conversation["id"]).json()
    distributor_id = UUID(staff_headers["X-Distributor-ID"])
    mid = UUID(message["id"])

    with pytest.raises(ConflictError):
        message_service.set_processing_status(session, distributor_id, mid, P.PROCESSED)

    message_service.set_processing_status(session, distributor_id, mid, P.PROCESSING)
    failed = message_service.set_processing_status(session, distributor_id, mid, P.FAILED, error="LLM timeout")
    assert failed.processing_error == "LLM timeout" and failed.processed_at is not None

    message_service.set_processing_status(session, distributor_id, mid, P.PROCESSING)
    done = message_service.set_processing_status(session, distributor_id, mid, P.PROCESSED)
    assert done.processing_error is None and done.processed_at is not None

    with pytest.raises(ConflictError):
        message_service.set_processing_status(session, distributor_id, mid, P.PROCESSING)

    # Content is untouched by all of this.
    assert client.get(f"{MSG}{mid}", headers=staff_headers).json()["content"] == "2 crate Thums Up"
