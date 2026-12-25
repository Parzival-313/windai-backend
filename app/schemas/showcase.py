"""Shapes of the /docs showcase. The whole page is one document: sections in order, plus a team."""

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from app.schemas.base import CamelModel
from app.services import rich_text

Part = Literal["pitch", "product", "technical", "proof"]
Mode = Literal["on", "off", "scheduled"]
Html = Annotated[str, AfterValidator(rich_text.clean)]


def _email(value: str) -> str:
    value = value.strip()
    if value and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise ValueError("is not a valid email address")
    return value


class Section(CamelModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,48}$")
    part: Part
    title: str = Field(min_length=1, max_length=140)
    label: str = Field(default="", max_length=30, description="Section name shown on a slide.")
    lead: str = Field(default="", max_length=400, description="The one idea, in one sentence.")
    body: Html = Field(default="", max_length=60_000)
    visual: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9-]{1,40}$")
    diagram: str = Field(default="", max_length=8_000, description="Mermaid source.")
    hidden: bool = False


class Member(CamelModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,48}$")
    name: str = Field(min_length=1, max_length=80)
    role: str = Field(default="", max_length=120)
    org: str = Field(default="", max_length=200, description="University or company.")
    work: str = Field(default="", max_length=240, description="What this person did.")
    email: Annotated[str, AfterValidator(_email)] = Field(default="", max_length=254)
    photo_id: uuid.UUID | None = None


class ShowcaseDoc(CamelModel):
    title: str = Field(min_length=1, max_length=80)
    tagline: str = Field(default="", max_length=200)
    team_name: str = Field(default="", max_length=80)
    sections: list[Section] = Field(max_length=100)
    team: list[Member] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def _unique(self) -> "ShowcaseDoc":
        for items in (self.sections, self.team):
            ids = [x.id for x in items]
            if len(ids) != len(set(ids)):
                raise ValueError("two items have the same id")
        return self


class AccessIn(CamelModel):
    mode: Mode
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    duration_hours: float | None = Field(default=None, gt=0, le=24 * 366)


class DraftIn(CamelModel):
    revision: int = Field(description="The revision you started from; an older one gets a 409.")
    doc: ShowcaseDoc


class PublishIn(CamelModel):
    revision: int
    note: str = Field(default="", max_length=200)
    auto: bool = Field(default=False, description="Published by the panel itself after an edit.")


class AccessOut(CamelModel):
    mode: Mode
    is_open: bool
    starts_at: datetime | None
    ends_at: datetime | None


class VersionOut(CamelModel):
    number: int
    note: str
    created_at: datetime


class ShowcaseOut(CamelModel):
    doc: dict[str, Any]
    live: dict[str, Any]
    access: AccessOut
    version: int | None
    published_at: datetime | None
    photos: dict[str, str]
    changelog: list[VersionOut]
    preview: bool = False


class LiveVersionOut(CamelModel):
    """Small answer an open page asks for often: is there something new?"""

    version: int | None
    published_at: datetime | None


class AdminStateOut(CamelModel):
    revision: int
    published_version: int | None
    published_at: datetime | None
    mode: Mode
    is_open: bool


class AdminOut(CamelModel):
    access: AccessOut
    draft: dict[str, Any]
    revision: int
    published_version: int | None
    published_at: datetime | None
    unpublished_changes: bool
    versions: list[VersionOut]
    photos: dict[str, str]
    values: dict[str, str]
    missing: list[str]


class PhotoOut(CamelModel):
    id: uuid.UUID
    data_url: str
