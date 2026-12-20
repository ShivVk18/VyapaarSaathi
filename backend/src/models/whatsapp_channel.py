from datetime import datetime
from enum import Enum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime
from sqlmodel import Field

from src.models.base import BaseModel


class ChannelStatus(str, Enum):
    REQUESTED = "REQUESTED"  # the distributor asked; an administrator still has to link an agent
    CONNECTED = "CONNECTED"  # an administrator linked a provider agent
    DISABLED = "DISABLED"    # switched off: nothing is received or sent


class WhatsAppChannel(BaseModel, table=True):
    """
    Which distributor a WhatsApp number (a provider's agent) belongs to. This
    row, never a message's content, decides the tenant of incoming messages.
    """

    __tablename__ = "whatsapp_channels"

    __table_args__ = (
        CheckConstraint("status IN ('REQUESTED', 'CONNECTED', 'DISABLED')", name="ck_whatsapp_channel_status"),
        CheckConstraint("status <> 'CONNECTED' OR agent_uuid IS NOT NULL", name="ck_whatsapp_channel_connected_agent"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id", unique=True)
    provider: str = Field(default="kipps", max_length=50)
    # One agent serves one distributor. Set by administrators only.
    agent_uuid: UUID | None = Field(default=None, unique=True)
    # The business number retailers write to (E.164), as given by the distributor.
    phone: str | None = Field(default=None, max_length=20)
    status: str = Field(default=ChannelStatus.REQUESTED.value, max_length=20)
    connected_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
