"""
Per-request context for audit and event metadata.

RequestContextMiddleware gives every HTTP request a correlation id (taken
from a well-formed X-Correlation-ID header, otherwise generated), echoes it
in the response, and records the client address. Both are kept in
contextvars, which reach sync endpoints run in the threadpool and
background tasks of the same request.

Who acted (the Actor) is passed explicitly to services instead, because it
comes from a dependency, and values set inside dependencies do not reach
the endpoint's context.
"""

import re
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID, uuid4

from src.models.audit_log import ActorType


CORRELATION_HEADER = "x-correlation-id"
_VALID_CORRELATION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)
client_ip_var: ContextVar[str | None] = ContextVar("client_ip", default=None)
# Set by the outbox worker while a handler runs, so events a handler raises
# record what caused them.
causation_id_var: ContextVar[UUID | None] = ContextVar("causation_id", default=None)


def new_correlation_id() -> str:
    return uuid4().hex


def current_correlation_id() -> str | None:
    return correlation_id_var.get()


@dataclass(frozen=True)
class Actor:
    type: ActorType
    user_id: UUID | None = None

    @classmethod
    def user(cls, user) -> "Actor":
        return cls(ActorType.USER, user.id)


SYSTEM_ACTOR = Actor(ActorType.SYSTEM)
WEBHOOK_ACTOR = Actor(ActorType.WEBHOOK)
AI_AGENT_ACTOR = Actor(ActorType.AI_AGENT)
# A request made through the API without an identified user (development
# auth: X-Distributor-ID only).
ANONYMOUS_USER_ACTOR = Actor(ActorType.USER)


class RequestContextMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        supplied = next(
            (value.decode("latin-1") for name, value in scope.get("headers", [])
             if name == CORRELATION_HEADER.encode()),
            None,
        )
        correlation_id = (
            supplied if supplied and _VALID_CORRELATION_ID.match(supplied) else new_correlation_id()
        )
        client = scope.get("client")

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-correlation-id", correlation_id.encode()))
                message["headers"] = headers
            await send(message)

        correlation_token = correlation_id_var.set(correlation_id)
        ip_token = client_ip_var.set(client[0][:64] if client else None)
        try:
            await self.app(scope, receive, send_with_header)
        finally:
            correlation_id_var.reset(correlation_token)
            client_ip_var.reset(ip_token)
