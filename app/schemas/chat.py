"""Pydantic request schemas for `/api/v1/chat` and `/api/v1/chat/stream`."""

import uuid
from typing import Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class DashboardState(BaseModel):
    """What the user is looking at, so the assistant can act on it (all optional)."""

    view: Literal["2d", "3d", "wind_map"] | None = None
    panel: Literal["overview", "wind", "yield", "finance", "report", "assistant"] | None = None
    basemap: Literal["satellite", "streets", "topo", "dark"] | None = None
    theme: Literal["dark", "light"] | None = None


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    site_id: uuid.UUID | None = Field(
        default=None,
        description="Optional active site UUID for site-aware tool context.",
    )
    dashboard: DashboardState | None = Field(
        default=None, description="Optional: the dashboard's current view, panel and basemap."
    )
