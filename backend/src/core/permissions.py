"""
Role-based access control: the one place that says what each role may do.

Routers declare the permission an endpoint needs
(Depends(require_permissions(Permission.X))); services that make finer
decisions (e.g. "staff may only assign a conversation to themselves") call
has_permission(). Nothing else compares roles.

To extend: add a Permission member and grant it in ROLE_PERMISSIONS. A new
role is a new UserRole value plus an entry here.

Permission matrix
-----------------------------------------------------------------------------
Permission                    OWNER  STAFF  Used by
distributor:read                x      x    GET /distributors/me
distributor:manage              x           PATCH /distributors/me
users:manage                    x           (reserved: user administration)
retailers:read                  x      x    GET /retailers
retailers:write                 x      x    create / edit name, phone, address
retailers:credit                x           set credit_limit (financial)
retailers:delete                x           deactivate retailer
catalog:read                    x      x    GET products, categories
catalog:write                   x           create / edit / deactivate products, categories
inventory:read                  x      x    GET inventory, stock movements
inventory:write                 x           create inventory, set count, adjust
pricing:read                    x      x    GET retailer pricing, effective price
pricing:write                   x           create / edit / delete retailer pricing
orders:read                     x      x    GET orders and items
orders:write                    x      x    create, edit, confirm, cancel, status
quotations:read                 x      x    GET quotations, follow-ups, sales inquiries
quotations:write                x      x    create, edit, send, accept, reject, convert quotations
approvals:read                  x      x    GET approvals
approvals:request               x      x    request approval for an order
approvals:decide                x           approve / reject
credit:read                     x           ledger, balances
credit:write                    x           manual ledger entries (financial adjustment)
audit:read                      x           GET /audit-logs
events:read                     x      x    GET /events
outbox:manage                   x           GET /outbox, retry failed events
conversations:read              x      x    GET conversations, messages, history
conversations:participate       x      x    create, message, hand off, claim/release
                                            for self, resume/close own handoffs
conversations:manage            x           assign anyone, act on others' handoffs
jobs:manage                     x           GET /jobs, retry failed, cancel pending jobs
notifications:read              x      x    GET /notifications, /reminders, settings; mark read
notifications:manage            x           PUT /notification-settings
dashboard:read                  x      x    GET /dashboard/* (credit figures also need credit:read)
-----------------------------------------------------------------------------
"""

from enum import Enum

from src.models.user import UserRole


class Permission(str, Enum):
    DISTRIBUTOR_READ = "distributor:read"
    DISTRIBUTOR_MANAGE = "distributor:manage"
    USERS_MANAGE = "users:manage"
    RETAILERS_READ = "retailers:read"
    RETAILERS_WRITE = "retailers:write"
    RETAILERS_CREDIT = "retailers:credit"
    RETAILERS_DELETE = "retailers:delete"
    CATALOG_READ = "catalog:read"
    CATALOG_WRITE = "catalog:write"
    INVENTORY_READ = "inventory:read"
    INVENTORY_WRITE = "inventory:write"
    PRICING_READ = "pricing:read"
    PRICING_WRITE = "pricing:write"
    ORDERS_READ = "orders:read"
    ORDERS_WRITE = "orders:write"
    QUOTATIONS_READ = "quotations:read"
    QUOTATIONS_WRITE = "quotations:write"
    APPROVALS_READ = "approvals:read"
    APPROVALS_REQUEST = "approvals:request"
    APPROVALS_DECIDE = "approvals:decide"
    CREDIT_READ = "credit:read"
    CREDIT_WRITE = "credit:write"
    AUDIT_READ = "audit:read"
    EVENTS_READ = "events:read"
    OUTBOX_MANAGE = "outbox:manage"
    CONVERSATIONS_READ = "conversations:read"
    CONVERSATIONS_PARTICIPATE = "conversations:participate"
    CONVERSATIONS_MANAGE = "conversations:manage"
    JOBS_MANAGE = "jobs:manage"
    NOTIFICATIONS_READ = "notifications:read"
    NOTIFICATIONS_MANAGE = "notifications:manage"
    DASHBOARD_READ = "dashboard:read"


P = Permission

_STAFF = frozenset({
    P.DISTRIBUTOR_READ,
    P.RETAILERS_READ, P.RETAILERS_WRITE,
    P.CATALOG_READ,
    P.INVENTORY_READ,
    P.PRICING_READ,
    P.ORDERS_READ, P.ORDERS_WRITE,
    P.QUOTATIONS_READ, P.QUOTATIONS_WRITE,
    P.APPROVALS_READ, P.APPROVALS_REQUEST,
    P.EVENTS_READ,
    P.CONVERSATIONS_READ, P.CONVERSATIONS_PARTICIPATE,
    P.NOTIFICATIONS_READ,
    P.DASHBOARD_READ,
})

ROLE_PERMISSIONS: dict[UserRole, frozenset[Permission]] = {
    UserRole.OWNER: frozenset(Permission),  # every permission
    UserRole.STAFF: _STAFF,
}


def permissions_for(role: UserRole | str) -> frozenset[Permission]:
    """Unknown roles get no permissions (fail closed)."""
    try:
        return ROLE_PERMISSIONS.get(UserRole(role), frozenset())
    except ValueError:
        return frozenset()


def has_permission(user, permission: Permission) -> bool:
    return permission in permissions_for(user.role)
