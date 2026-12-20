"""
Business-rule errors raised by service modules. They carry no HTTP details;
src/api/v1/errors.py maps them to status codes.
"""

from typing import Any


class ServiceError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


class NotFoundError(ServiceError):
    """The resource does not exist for the current distributor (404)."""


class InvalidInputError(ServiceError):
    """The request refers to something unusable, e.g. an inactive product (422)."""


class ConflictError(ServiceError):
    """The request conflicts with current state, e.g. insufficient stock (409)."""


class UpstreamError(ServiceError):
    """An external service we called for this request failed (502)."""


class PermissionDeniedError(ServiceError):
    """The user is not allowed to perform this action (403)."""


class AuthenticationError(ServiceError):
    """Credentials or token missing, invalid, expired or revoked (401)."""
