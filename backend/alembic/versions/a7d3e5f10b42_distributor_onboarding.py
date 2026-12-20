"""distributor onboarding and whatsapp channels

Additive: business profile and onboarding columns on distributors, and the
table that says which distributor a WhatsApp agent belongs to. Distributors
that exist already were set up by an operator, so they count as COMPLETED.

Revision ID: a7d3e5f10b42
Revises: c2625738673d
Create Date: 2026-12-20 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a7d3e5f10b42'
down_revision: Union[str, Sequence[str], None] = 'c2625738673d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("distributors", sa.Column("address", sa.String(500), nullable=True))
    op.add_column("distributors", sa.Column("city", sa.String(100), nullable=True))
    op.add_column("distributors", sa.Column("state", sa.String(100), nullable=True))
    op.add_column("distributors", sa.Column("gstin", sa.String(15), nullable=True))
    op.add_column("distributors", sa.Column("default_credit_limit", sa.Numeric(12, 2), nullable=False,
                                            server_default="0"))
    # The server defaults fill existing rows; new rows get their values from the application.
    op.add_column("distributors", sa.Column("onboarding_status", sa.String(20), nullable=False,
                                            server_default="COMPLETED"))
    op.add_column("distributors", sa.Column("onboarding_step", sa.String(20), nullable=False,
                                            server_default="REVIEW"))
    op.add_column("distributors", sa.Column("onboarding_completed_at", sa.DateTime(timezone=True), nullable=True))
    for column in ("default_credit_limit", "onboarding_status", "onboarding_step"):
        op.alter_column("distributors", column, server_default=None)
    op.create_check_constraint("ck_distributor_onboarding_status", "distributors",
                               "onboarding_status IN ('NOT_STARTED', 'IN_PROGRESS', 'COMPLETED')")
    op.create_check_constraint("ck_distributor_default_credit_limit", "distributors", "default_credit_limit >= 0")

    op.create_table(
        "whatsapp_channels",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("distributor_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("agent_uuid", sa.Uuid(), nullable=True),
        sa.Column("phone", sa.String(20), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('REQUESTED', 'CONNECTED', 'DISABLED')", name="ck_whatsapp_channel_status"),
        sa.CheckConstraint("status <> 'CONNECTED' OR agent_uuid IS NOT NULL",
                           name="ck_whatsapp_channel_connected_agent"),
        sa.ForeignKeyConstraint(["distributor_id"], ["distributors.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("distributor_id"),
        sa.UniqueConstraint("agent_uuid"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("whatsapp_channels")
    op.drop_constraint("ck_distributor_default_credit_limit", "distributors", type_="check")
    op.drop_constraint("ck_distributor_onboarding_status", "distributors", type_="check")
    for column in ("onboarding_completed_at", "onboarding_step", "onboarding_status", "default_credit_limit",
                   "gstin", "state", "city", "address"):
        op.drop_column("distributors", column)
