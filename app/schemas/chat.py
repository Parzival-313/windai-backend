"""Pydantic request schemas for `/api/v1/chat` and `/api/v1/chat/stream`."""

import uuid
from typing import Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    site_id: uuid.UUID | None = Field(
        default=None,
        description="Optional active site UUID for site-aware tool context.",
    )
