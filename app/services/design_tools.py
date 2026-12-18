"""Site-design tools shared by the chat assistant, the agent ToolBox and the MCP server.

`execute(...)` returns what the MODEL sees (compact: no turbine lists) and, for a change, a
`site_action` entry for the APP (the full site, or the delete proposal). Callers remove
`site_action` before the result goes back to the model (`split_action`).
"""

from __future__ import annotations

import uuid
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models.user import User
from app.schemas.site_design import (
    BestSiteIn,
    DesignResultOut,
    DesignSiteIn,
    MergeIn,
    VariantIn,
)
from app.services import site_design_service as design

ACTION_KEY = "site_action"

RULES = (
    "Site design rules:\n"
    "- You can suggest locations and changes, and CREATE new sites. You never edit or delete "
    "an existing site directly: to 'edit' a site, create a variant (a new site); to 'merge' "
    "sites, create a merged site (the originals stay). The user's own sites and the seeded "
    "sample sites are never changed.\n"
    "- To delete, call propose_delete_site; it works only for sites the assistant created, and "
    "the user must click Apply. Never say a site is deleted before that.\n"
    "- 'Best site in <area>' means the best AEOLUS reference point there: every location uses "
    "the wind of its nearest reference point (no gridded wind map). Say so briefly.\n"
    "- Before creating, if the request is vague, you may first call suggest_site_locations. "
    "After creating, report the new site's name, turbine class, count, and its physics "
    "(conservative) and ML (upper-range) yield, plus any warnings. State turbine specs (rated "
    "power, rotor, hub height) only from list_turbine_classes results."
)

_SITE = {"type": "string", "description": "A site's id (UUID) or exact name."}
_MODEL = {"type": "string", "description": "Turbine class id, e.g. g36, g45 or g62."}
_COUNT = {"type": "integer", "minimum": 1, "maximum": 80, "description": "Number of turbines."}
_METRIC = {
    "type": "string",
    "enum": ["physics_cf", "corrected_cf", "mean_ws_ms", "physics_aep_mwh"],
    "description": "What 'best' means (default physics_cf, the conservative capacity factor).",
}
_REGION = {
    "type": "string",
    "enum": list(design.REGIONS),
    "description": "Region (default bay_of_bengal).",
}
_NAME = {"type": "string", "description": "Optional name for the new site (max 48 chars)."}
_NOTE = {"type": "string", "description": "One sentence: why this site was made."}


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


TOOLS: list[dict[str, Any]] = [
    _fn(
        "suggest_site_locations",
        "Rank candidate locations (reference points) in a region for a new wind site, with "
        "their best turbine class and yield. Saves nothing.",
        {"region": _REGION, "metric": _METRIC, "turbine_class_id": _MODEL, "count": _COUNT},
        [],
    ),
    _fn(
        "suggest_site_changes",
        "Suggest changes for one existing site (other turbine classes, better nearby "
        "locations) with yield changes. Saves nothing.",
        {"site": _SITE},
        ["site"],
    ),
    _fn(
        "create_best_site",
        "Create a NEW site at the best reference point of a region (e.g. 'create the best site "
        "in the Bay of Bengal'). Picks the turbine class too unless given.",
        {
            "region": _REGION,
            "metric": _METRIC,
            "turbine_class_id": _MODEL,
            "count": _COUNT,
            "name": _NAME,
        },
        [],
    ),
    _fn(
        "create_site",
        "Create a NEW site at a given latitude/longitude. Layout direction and radius are "
        "chosen automatically unless given.",
        {
            "lat": {"type": "number"},
            "lon": {"type": "number"},
            "turbine_class_id": _MODEL,
            "count": _COUNT,
            "radius_m": {"type": "integer", "minimum": 500, "maximum": 6000},
            "layout_dir_deg": {"type": "integer", "minimum": 0, "maximum": 359},
            "name": _NAME,
            "note": _NOTE,
        },
        ["lat", "lon"],
    ),
    _fn(
        "create_site_variant",
        "'Edit' a site the safe way: create a NEW site copied from an existing one with the "
        "given changes. The existing site is not changed.",
        {
            "site": _SITE,
            "lat": {"type": "number"},
            "lon": {"type": "number"},
            "turbine_class_id": _MODEL,
            "count": _COUNT,
            "radius_m": {"type": "integer", "minimum": 500, "maximum": 6000},
            "layout_dir_deg": {"type": "integer", "minimum": 0, "maximum": 359},
            "name": _NAME,
            "note": _NOTE,
        },
        ["site"],
    ),
    _fn(
        "merge_sites",
        "Create a NEW site that holds the turbines of 2-5 existing sites at their positions. "
        "The original sites are kept. Sites must be close (merged radius at most 6 km).",
        {
            "sites": {"type": "array", "items": _SITE, "minItems": 2, "maxItems": 5},
            "turbine_class_id": {
                **_MODEL,
                "description": "Required only if the sites use different turbine classes.",
            },
            "name": _NAME,
            "note": _NOTE,
        },
        ["sites"],
    ),
    _fn(
        "propose_delete_site",
        "Propose deleting a site the assistant created. Nothing is deleted until the user "
        "clicks Apply. User-made and sample sites cannot be deleted this way.",
        {"site": _SITE},
        ["site"],
    ),
]
NAMES = frozenset(t["function"]["name"] for t in TOOLS)


def _site_id(db: Session, owner: User, value: Any, default: uuid.UUID | None) -> uuid.UUID:
    from app.mcp_server import _resolve_site_id  # import here: mcp_server imports this module

    text = str(value or "").strip()
    if not text:
        if default is None:
            raise _ArgError("Give a site id or name (call list_sites to see them).")
        return default
    try:
        return uuid.UUID(text)
    except ValueError:
        pass
    try:
        return _resolve_site_id(db, owner, "", text)
    except ToolError as exc:
        raise _ArgError(str(exc), code="SITE_NOT_FOUND") from exc


class _ArgError(Exception):
    def __init__(self, message: str, code: str = "INVALID_ARGUMENTS") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _pick(args: dict[str, Any], **mapping: str) -> dict[str, Any]:
    """Tool argument names -> schema field names, dropping empty values."""
    return {field: args[arg] for field, arg in mapping.items() if args.get(arg) not in (None, "")}


def _compact_result(res: DesignResultOut) -> dict[str, Any]:
    s = res.site
    return {
        "action": res.action,
        "site": {
            "site_id": str(s.id),
            "name": s.name,
            "lat": round(s.lat, 5),
            "lon": round(s.lon, 5),
            "turbine_class_id": s.model,
            "turbines_requested": s.count,
            "turbines_placed": s.layout_info.placed,
            "radius_m": s.radius,
            "layout_dir_deg": s.layout_dir,
            "origin": s.origin,
        },
        "metrics": res.metrics.model_dump(mode="json"),
        "compared_to": [m.model_dump(mode="json") for m in res.compared_to],
        "warnings": res.warnings,
        "note": res.note,
        "disclaimer": res.disclaimer,
    }


def _created(res: DesignResultOut) -> dict[str, Any]:
    out = _compact_result(res)
    out[ACTION_KEY] = {
        "type": "site_created",
        "action": res.action,
        "site": res.site.model_dump(mode="json", by_alias=True),
        "note": res.note,
        "warnings": res.warnings,
    }
    return out


def execute(
    db: Session,
    owner: User,
    name: str,
    args: dict[str, Any],
    *,
    default_site_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Run one design tool for `owner`. Errors come back as {"error", "message"}."""
    try:
        if name == "suggest_site_locations":
            return design.suggest_locations(
                db,
                owner,
                region=args.get("region") or design.DEFAULT_REGION,
                metric=args.get("metric") or "physics_cf",
                model=args.get("turbine_class_id") or None,
                count=args.get("count") or None,
                limit=5,
            ).model_dump(mode="json")
        if name == "suggest_site_changes":
            sid = _site_id(db, owner, args.get("site"), default_site_id)
            return design.suggest_site_changes(db, owner, sid).model_dump(mode="json")
        if name == "create_best_site":
            body = BestSiteIn(
                **_pick(
                    args,
                    region="region",
                    metric="metric",
                    model="turbine_class_id",
                    count="count",
                    name="name",
                )
            )
            return _created(design.create_best_site(db, owner, body))
        if name == "create_site":
            body = DesignSiteIn(
                **_pick(
                    args,
                    lat="lat",
                    lon="lon",
                    model="turbine_class_id",
                    count="count",
                    radius="radius_m",
                    layout_dir="layout_dir_deg",
                    name="name",
                    note="note",
                )
            )
            return _created(design.create_design_site(db, owner, body))
        if name == "create_site_variant":
            sid = _site_id(db, owner, args.get("site"), default_site_id)
            body = VariantIn(
                **_pick(
                    args,
                    lat="lat",
                    lon="lon",
                    model="turbine_class_id",
                    count="count",
                    radius="radius_m",
                    layout_dir="layout_dir_deg",
                    name="name",
                    note="note",
                )
            )
            return _created(design.create_variant(db, owner, sid, body))
        if name == "merge_sites":
            refs = args.get("sites") or []
            if not isinstance(refs, list):
                raise _ArgError("sites must be a list of 2-5 site ids or names.")
            ids = [_site_id(db, owner, r, None) for r in refs]
            body = MergeIn(
                site_ids=ids, **_pick(args, model="turbine_class_id", name="name", note="note")
            )
            return _created(design.merge_sites(db, owner, body))
        if name == "propose_delete_site":
            sid = _site_id(db, owner, args.get("site"), default_site_id)
            p = design.propose_delete(db, owner, sid)
            return {
                "status": "proposed",
                "site_id": str(p.site_id),
                "site_name": p.site_name,
                "message": p.message + " Tell the user to click Apply in the chat to confirm.",
                ACTION_KEY: {"type": "delete_proposal", **p.model_dump(mode="json", by_alias=True)},
            }
        return {"error": "UNKNOWN_TOOL", "message": f"Unknown tool '{name}'."}
    except _ArgError as exc:
        return {"error": exc.code, "message": exc.message}
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        return {"error": "INVALID_ARGUMENTS", "message": problems}
    except AppError as exc:
        out = {"error": exc.code, "message": exc.message}
        if exc.details:
            out["details"] = exc.details
        return out


def split_action(result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(what the model sees, the app's site action or None)."""
    if ACTION_KEY not in result:
        return result, None
    model_view = {k: v for k, v in result.items() if k != ACTION_KEY}
    return model_view, result[ACTION_KEY]
