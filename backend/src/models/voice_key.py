from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime
from sqlmodel import Field

from src.models.base import BaseModel


class VoiceKey(BaseModel, table=True):
    """
    The secret a distributor's Kipps.AI voice agent sends with every call to
    /api/v1/voice. The key, never the request body, decides the distributor.
    Only its SHA-256 digest is stored: it is random, so no slow hash is needed.
    """

    __tablename__ = "voice_keys"

    distributor_id: UUID = Field(foreign_key="distributors.id", unique=True)
    key_hash: str = Field(max_length=64, unique=True)
    # The last characters of the key, to tell keys apart without storing them.
    key_hint: str = Field(max_length=8)
    last_used_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
