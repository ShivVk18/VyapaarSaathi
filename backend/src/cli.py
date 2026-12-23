"""
Operator CLI.

    .venv/bin/python -m src.cli create-distributor --name "Sharma Traders" \\
        --business-name "Sharma Traders Pvt Ltd" --phone +919800000000 \\
        --owner-name "Ravi Sharma" --owner-email ravi@example.com

    .venv/bin/python -m src.cli create-user --distributor-id <uuid> \\
        --name "Asha" --email asha@example.com --role STAFF

    .venv/bin/python -m src.cli kipps-setup            # show what the Kipps.AI workspace lacks
    .venv/bin/python -m src.cli kipps-setup --apply    # create the missing custom fields and tags

    .venv/bin/python -m src.cli whatsapp-channels      # who is connected, who is waiting
    .venv/bin/python -m src.cli connect-whatsapp --distributor-id <uuid> --agent-uuid <uuid> [--shared]
    .venv/bin/python -m src.cli disconnect-whatsapp --distributor-id <uuid>

    .venv/bin/python -m src.cli simulate-inbound --distributor-id <uuid> \\
        --from +919811111111 --text "10 peti Coke ka rate batao"

Passwords are read from a hidden prompt, or from the VYAPAAR_NEW_USER_PASSWORD
environment variable for automation. Never from command-line arguments,
which end up in shell history and process listings.
"""

import argparse
import getpass
import os
import json
import sys
import time
from uuid import UUID, uuid4

import httpx

from src.core.config import settings
from src.core.database import session_scope
from src.models.user import UserRole
from src.services import onboarding_service
from src.services.exceptions import ServiceError


PASSWORD_ENV = "VYAPAAR_NEW_USER_PASSWORD"


def _password() -> str:
    if os.environ.get(PASSWORD_ENV):
        return os.environ[PASSWORD_ENV]
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match")
    return first


def _kipps_setup(apply: bool) -> None:
    """
    Compare the workspace with what the sales workflow needs. Only --apply
    writes, and it only creates custom fields and tags: it never touches
    contacts and sends nothing.
    """
    from src.integrations.kipps.client import KippsClient
    from src.integrations.kipps.cms_service import CUSTOM_FIELDS
    from src.integrations.messaging import ProviderError
    from src.services.quotation_jobs import MANAGED_TAGS

    client = KippsClient.from_settings()
    try:
        fields = {f.name for f in client.list_custom_fields()}
        tags = {t.name for t in client.list_tags()}
        for name in CUSTOM_FIELDS:
            if name not in fields and apply:
                client.create_custom_field(name)
            print(f"custom field {name}: {'ok' if name in fields else 'created' if apply else 'MISSING'}")
        for name in sorted(MANAGED_TAGS):
            if name not in tags and apply:
                client.create_tag(name)
            print(f"tag {name}: {'ok' if name in tags else 'created' if apply else 'MISSING'}")
    except ProviderError as exc:
        sys.exit(f"{exc.code}: {exc.message}")
    agent = settings.KIPPS_WHATSAPP_AGENT_UUID
    templates = {f"KIPPS_{kind}_TEMPLATE{suffix}": expected
                 for kind, expected in (("QUOTATION", 5), ("FOLLOWUP", 5), ("ORDER_CONFIRMED", 2), ("PAYMENT_REMINDER", 4),
                                        ("CHOOSE_DISTRIBUTOR", 3), ("HELP", 2))
                 for suffix in ("", "_EN", "_HI", "_HINGLISH")}
    for label, expected in templates.items():
        name = getattr(settings, label)
        if not name:
            print(f"{label}: NOT SET")
            continue
        try:
            count = len(client.template_fields(name, agent))
            print(f"{label}={name}: {count} variables" + ("" if count == expected else f" (EXPECTED {expected})"))
        except ProviderError as exc:
            print(f"{label}={name}: {exc.code}: {exc.message}")


def _connect_whatsapp(distributor_id: UUID, agent_uuid: UUID, phone: str | None, shared: bool) -> None:
    """Link an agent to a distributor, after checking that it exists in our Kipps.AI workspace (read-only)."""
    from src.integrations.kipps.client import KippsClient
    from src.integrations.messaging import ProviderError
    from src.services import whatsapp_channel_service

    client = KippsClient.from_settings()
    try:
        if agent_uuid not in {a.id for a in client.list_whatsapp_agents()}:
            sys.exit("This Kipps.AI workspace has no WhatsApp agent with that id")
    except ProviderError as exc:
        sys.exit(f"{exc.code}: {exc.message}")
    finally:
        client.close()
    with session_scope() as session:
        whatsapp_channel_service.connect(session, distributor_id, agent_uuid, phone=phone, shared=shared)
    print("connected")


def _list_channels() -> None:
    from sqlmodel import select

    from src.models.distributor import Distributor
    from src.services import whatsapp_channel_service

    with session_scope() as session:
        shared = whatsapp_channel_service.shared_agents(session)
        for d in session.exec(select(Distributor).order_by(Distributor.created_at)).all():
            channel = whatsapp_channel_service.view(session, d.id)
            agent = whatsapp_channel_service.agent_of(session, d.id)
            print(f"{d.id}  {channel.status:<13}  agent={agent or '-'}  number={channel.phone or '-'}  "
                  f"{d.business_name}{'  (shared)' if agent in shared else ''}")


def _simulate_inbound(distributor_id: UUID, phone: str, text: str, base_url: str) -> None:
    """Post a signed message to the local generic webhook, as a messaging relay would."""
    from src.webhooks.providers.generic import sign

    if not settings.GENERIC_WEBHOOK_SECRET:
        sys.exit("GENERIC_WEBHOOK_SECRET is not set")
    body = json.dumps({"event_id": f"sim-{uuid4()}", "event_type": "message.received", "message": {
        "external_message_id": f"sim-{uuid4()}", "from_phone": phone, "message_type": "TEXT", "content": text,
    }}).encode()
    timestamp = str(int(time.time()))
    response = httpx.post(f"{base_url}/api/v1/webhooks/generic/{distributor_id}", content=body, timeout=30, headers={
        "Content-Type": "application/json", "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": sign(settings.GENERIC_WEBHOOK_SECRET, timestamp, body)})
    print(response.status_code, response.text)


def _voice_key(distributor_id: UUID, revoke: bool) -> None:
    from src.core.request_context import SYSTEM_ACTOR
    from src.services import voice_service

    with session_scope() as session:
        if revoke:
            removed = voice_service.revoke_key(session, distributor_id, actor=SYSTEM_ACTOR)
            return print("revoked" if removed else "this distributor has no voice key")
        key = voice_service.issue_key(session, distributor_id, actor=SYSTEM_ACTOR)
    print(f"X-Voice-Key: {key}\n"
          "Put it in the header of both API Functions of the voice agent. It is shown only once; "
          "running this again replaces it.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    d = sub.add_parser("create-distributor", help="create a distributor and its first OWNER")
    d.add_argument("--name", required=True)
    d.add_argument("--business-name", required=True)
    d.add_argument("--phone", required=True)
    d.add_argument("--email")
    d.add_argument("--owner-name", required=True)
    d.add_argument("--owner-email", required=True)

    u = sub.add_parser("create-user", help="add a user to an existing distributor")
    u.add_argument("--distributor-id", required=True, type=UUID)
    u.add_argument("--name", required=True)
    u.add_argument("--email", required=True)
    u.add_argument("--role", choices=[r.value for r in UserRole], default=UserRole.STAFF.value)

    k = sub.add_parser("kipps-setup", help="check (or create) the Kipps CMS fields and tags the workflow uses")
    k.add_argument("--apply", action="store_true", help="create what is missing in the workspace")

    sub.add_parser("whatsapp-channels", help="list every distributor's WhatsApp connection")
    c = sub.add_parser("connect-whatsapp", help="link a Kipps.AI WhatsApp agent to a distributor")
    c.add_argument("--distributor-id", required=True, type=UUID)
    c.add_argument("--agent-uuid", required=True, type=UUID)
    c.add_argument("--phone", help="the agent's WhatsApp number (default: as requested by the distributor)")
    c.add_argument("--shared", action="store_true",
                   help="several distributors use this number; the retailer is asked which one (connect each with --shared)")
    x = sub.add_parser("disconnect-whatsapp", help="stop receiving and sending for a distributor")
    x.add_argument("--distributor-id", required=True, type=UUID)

    v = sub.add_parser("voice-key", help="issue (or replace) the key a distributor's Kipps.AI voice agent sends")
    v.add_argument("--distributor-id", required=True, type=UUID)
    v.add_argument("--revoke", action="store_true", help="remove the key: the voice agent stops working")

    i = sub.add_parser("simulate-inbound", help="post a signed inbound message to a running API (demo, development)")
    i.add_argument("--distributor-id", required=True, type=UUID)
    i.add_argument("--from", dest="phone", required=True)
    i.add_argument("--text", required=True)
    i.add_argument("--base-url", default="http://localhost:8000")

    args = parser.parse_args(argv)
    if args.command == "kipps-setup":
        return _kipps_setup(args.apply)
    if args.command == "simulate-inbound":
        return _simulate_inbound(args.distributor_id, args.phone, args.text, args.base_url.rstrip("/"))
    try:
        if args.command == "whatsapp-channels":
            return _list_channels()
        if args.command == "connect-whatsapp":
            return _connect_whatsapp(args.distributor_id, args.agent_uuid, args.phone, args.shared)
        if args.command == "voice-key":
            return _voice_key(args.distributor_id, args.revoke)
        if args.command == "disconnect-whatsapp":
            from src.core.request_context import SYSTEM_ACTOR
            from src.services import whatsapp_channel_service
            with session_scope() as session:
                whatsapp_channel_service.disconnect(session, args.distributor_id, actor=SYSTEM_ACTOR)
            return print("disconnected")
        password = _password()
        with session_scope() as session:
            if args.command == "create-distributor":
                distributor, owner = onboarding_service.create_distributor_with_owner(
                    session, name=args.name, business_name=args.business_name, phone=args.phone,
                    email=args.email, owner_name=args.owner_name, owner_email=args.owner_email,
                    owner_password=password,
                )
                print(f"distributor_id={distributor.id}\nowner_user_id={owner.id}")
            else:
                user = onboarding_service.create_user(
                    session, args.distributor_id, name=args.name, email=args.email,
                    password=password, role=UserRole(args.role),
                )
                print(f"user_id={user.id}")
    except ServiceError as exc:
        sys.exit(f"{exc.code}: {exc.message} {exc.details or ''}".strip())


if __name__ == "__main__":
    main()
