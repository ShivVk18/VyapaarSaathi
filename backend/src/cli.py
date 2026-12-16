"""
Operator CLI for onboarding (there is no public registration endpoint).

    .venv/bin/python -m src.cli create-distributor --name "Sharma Traders" \\
        --business-name "Sharma Traders Pvt Ltd" --phone +919800000000 \\
        --owner-name "Ravi Sharma" --owner-email ravi@example.com

    .venv/bin/python -m src.cli create-user --distributor-id <uuid> \\
        --name "Asha" --email asha@example.com --role STAFF

Passwords are read from a hidden prompt, or from the VYAPAAR_NEW_USER_PASSWORD
environment variable for automation. Never from command-line arguments,
which end up in shell history and process listings.
"""

import argparse
import getpass
import os
import sys
from uuid import UUID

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

    args = parser.parse_args(argv)
    password = _password()
    try:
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
