"""Site and turbine request/response bodies.

JSON keys are the frontend's own site keys (`lat`, `lon`, `radius`, `count`, `model`,
`layoutDir`, `layoutAligned`, `color`, `layoutInfo`, `turbines`) and turbine keys (`id` is the
label "T01"), so Step 9 can drop API objects into the browser's store unchanged. The
database columns keep the design §7 names (`radius_m`, `turbine_count`, …).

Limits and defaults are the frontend's numbers (sliders and `addSite`). They are
**placeholders** (team decision 2026-11-21): change them here, no migration needed.
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import ConfigDict, Field, field_validator

from app.schemas.base import CamelModel

# --- limits (frontend: #fRad, #fCnt, #fDir sliders, relocate(), #fName maxlength) -----
RADIUS_MIN_M = 500
RADIUS_MAX_M = 6000
COUNT_MIN = 1
COUNT_MAX = 80
LAT_ABS_MAX = 85.0  # web-map limit used by the frontend
LON_ABS_MAX = 180.0
NAME_MAX = 48
LAYOUT_DIR_MAX = 359

# --- new-site defaults (frontend `addSite`) ---------------------------------------
DEFAULT_NAME = "New site"
DEFAULT_RADIUS_M = 1800
DEFAULT_COUNT = 12
DEFAULT_MODEL = "g45"
DEFAULT_LAYOUT_DIR = 270

LABEL_PATTERN = r"^T\d{2}$"  # T01 … T99 (the generator never goes past T80)
COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"


def _lat(default: Any = ...) -> Any:
    return Field(default, ge=-LAT_ABS_MAX, le=LAT_ABS_MAX, allow_inf_nan=False, examples=[21.5])


def _lon(default: Any = ...) -> Any:
    return Field(default, ge=-LON_ABS_MAX, le=LON_ABS_MAX, allow_inf_nan=False, examples=[91.9])


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("Name must not be empty.")
    if len(value) > NAME_MAX:
        raise ValueError(f"Name must be at most {NAME_MAX} characters.")
    return value


class _In(CamelModel):
    # Unknown keys are an error (catches typos like "radiusM" instead of silently ignoring).
    model_config = ConfigDict(extra="forbid")


# --- requests -------------------------------------------------------------------------


class SiteCreate(_In):
    name: str = Field(DEFAULT_NAME, examples=["Test Site"])
    lat: float = _lat()
    lon: float = _lon()
    radius: int = Field(DEFAULT_RADIUS_M, ge=RADIUS_MIN_M, le=RADIUS_MAX_M, examples=[1800])
    count: int = Field(DEFAULT_COUNT, ge=COUNT_MIN, le=COUNT_MAX, examples=[12])
    model: str = Field(DEFAULT_MODEL, description="Turbine class id.", examples=["g45"])
    layout_dir: int = Field(
        DEFAULT_LAYOUT_DIR,
        ge=0,
        le=LAYOUT_DIR_MAX,
        description="Wind-from direction the rows face (0 = N, clockwise).",
        examples=[270],
    )

    _name = field_validator("name")(_clean_name)


class SitePatch(_In):
    """Only the keys you send are changed (`model_fields_set`).

    Types are not Optional on purpose: the `None` defaults only mean "not sent" and are
    never validated, while an explicit `null` in the JSON fails with the field's own name.
    """

    name: str = Field(None)  # type: ignore[assignment]
    lat: float = _lat(None)
    lon: float = _lon(None)
    radius: int = Field(None, ge=RADIUS_MIN_M, le=RADIUS_MAX_M)  # type: ignore[assignment]
    count: int = Field(None, ge=COUNT_MIN, le=COUNT_MAX)  # type: ignore[assignment]
    model: str = Field(None)  # type: ignore[assignment]
    layout_dir: int = Field(None, ge=0, le=LAYOUT_DIR_MAX)  # type: ignore[assignment]
    layout_aligned: bool = Field(None)  # type: ignore[assignment]
    color: str = Field(None, pattern=COLOR_PATTERN)  # type: ignore[assignment]

    _name = field_validator("name")(_clean_name)


class TurbineIn(_In):
    id: str = Field(pattern=LABEL_PATTERN, description="Label, T01–T99.", examples=["T01"])
    lat: float = _lat()
    lon: float = _lon()
    manual: bool = False


class TurbineMove(_In):
    lat: float = _lat()
    lon: float = _lon()


class LayoutGenerate(_In):
    keep_manual: bool = Field(
        False,
        description="true: dragged turbines stay. false: the browser's Regenerate button.",
    )


# --- responses ------------------------------------------------------------------------


class TurbineOut(CamelModel):
    id: str = Field(description="Label, e.g. T01.", examples=["T01"])
    lat: float
    lon: float
    manual: bool = Field(description="true when the turbine was dragged by hand.")
    outside: bool = Field(description="true when it is farther from the centre than the radius.")


class LayoutInfoOut(CamelModel):
    spacing: list[float] = Field(description="[crosswind, downwind] spacing used, in rotor D.")
    placed: int
    requested: int
    relaxed: bool = Field(description="true when the widest spacing [4, 7] did not fit.")


class WarningOut(CamelModel):
    code: str = Field(examples=["OUTSIDE_STUDY_REGION"])
    message: str


class SiteOut(CamelModel):
    id: uuid.UUID
    name: str
    lat: float
    lon: float
    radius: int
    count: int = Field(description="Requested turbine count (layoutInfo.placed may be lower).")
    model: str
    layout_dir: int
    layout_aligned: bool
    color: str
    layout_info: LayoutInfoOut
    turbines: list[TurbineOut]
    warnings: list[WarningOut]
    origin: str = Field(
        "user",
        description='Who made the site: "user", "seed" (CLI demo sites) or "assistant" (AI).',
        examples=["user"],
    )
    derived_from: list[uuid.UUID] = Field(
        default_factory=list,
        description="Sites an assistant site was derived from (variant: one, merge: several).",
    )
    ai_note: str | None = Field(None, description="Why the assistant made this site.")
    created_at: datetime
    updated_at: datetime
