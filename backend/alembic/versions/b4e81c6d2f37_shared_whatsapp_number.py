"""shared whatsapp number

Several distributors can share one WhatsApp agent if every one of them is
marked as shared; otherwise an agent still belongs to one distributor. The new
table records which distributor each message from a shared agent was given to.

Revision ID: b4e81c6d2f37
Revises: a7d3e5f10b42
Create Date: 2026-12-21 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'b4e81c6d2f37'
down_revision: Union[str, Sequence[str], None] = 'a7d3e5f10b42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("whatsapp_channels", sa.Column("shared", sa.Boolean(), nullable=False, server_default="false"))
    op.drop_constraint("whatsapp_channels_agent_uuid_key", "whatsapp_channels", type_="unique")
    op.create_index("uq_whatsapp_channel_exclusive_agent", "whatsapp_channels", ["agent_uuid"], unique=True,
                    postgresql_where=sa.text("NOT shared"))
    op.create_table(
        "shared_number_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("agent_uuid", sa.Uuid(), nullable=False),
        sa.Column("external_event_id", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("distributor_id", sa.Uuid(), nullable=True),
        sa.Column("options", postgresql.JSONB(), nullable=True),
        sa.Column("event", postgresql.JSONB(), nullable=True),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.CheckConstraint("status IN ('ROUTED', 'WAITING', 'ANSWER', 'REPLACED', 'UNKNOWN_SENDER', 'IGNORED', 'FAILED')",
                           name="ck_shared_number_message_status"),
        sa.CheckConstraint("status <> 'ROUTED' OR distributor_id IS NOT NULL", name="ck_shared_number_message_routed"),
        sa.ForeignKeyConstraint(["distributor_id"], ["distributors.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_uuid", "external_event_id", name="uq_shared_number_message_event"),
    )
    op.create_index("ix_shared_number_messages_sender", "shared_number_messages", ["agent_uuid", "phone", "updated_at"])


def downgrade() -> None:
    """Downgrade schema. Shared connections cannot be kept: they are switched off."""
    op.drop_table("shared_number_messages")
    op.execute("UPDATE whatsapp_channels SET status = 'DISABLED', agent_uuid = NULL, connected_at = NULL WHERE shared")
    op.drop_index("uq_whatsapp_channel_exclusive_agent", table_name="whatsapp_channels")
    op.create_unique_constraint("whatsapp_channels_agent_uuid_key", "whatsapp_channels", ["agent_uuid"])
    op.drop_column("whatsapp_channels", "shared")
