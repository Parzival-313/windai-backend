"""Site-design tools shared by the chat assistant, the agent ToolBox and the MCP server.

`execute(...)` returns what the MODEL sees (compact: no turbine lists) and, for a change, a
`site_action` entry for the APP (the full site, the delete proposal, or places to show on the
map). Callers remove `site_action` before the result goes back to the model (`split_action`).
"""

from __future__ import annotations

import json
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
    SuggestIn,
    VariantIn,
)
from app.services import site_design_service as design
from app.services import study_grid

ACTION_KEY = "site_action"

RULES = (
    "Site design rules:\n"
    "- You can suggest locations and changes, and CREATE new sites. You never edit or delete "
    "an existing site directly: to 'edit' a site, create a variant (a new site); to 'merge' "
    "sites, create a merged site (the originals stay). The user's own sites and the seeded "
    "sample sites are never changed.\n"
    "- To delete, call propose_delete_site; it works only for sites the assistant created, and "
    "the user must click Apply. Never say a site is deleted before that.\n"
    "- suggest_site_locations and create_best_site search every ~5 km sea cell of Bangladesh's "
    "waters (wind, depth, distance to coast and borders, cyclones); they are not limited to "
    "saved sites. Turn the user's wishes into arguments: near a place -> near; cheap to connect "
    "-> priority near_shore; storm safety -> fewer_cyclones; most energy or strongest wind "
    "-> energy; floating turbines -> min_depth_m 50 and max_depth_m 1000; deep water allowed -> "
    "max_depth_m 1000. For one place or coordinate "
    "('is X good?') use check_location; to compare "
    "places, call suggest_site_locations once per place. For a town not in `near`, give its "
    "lat/lon. "
    "Pass every wish the user states (place, MW, budget, depth, distance from shore) as an "
    "argument, and leave out the ones they did not mention.\n"
    "- Every place, coordinate, distance, depth and wind speed you write must be copied from a "
    "tool result of this conversation. The distance in a place's name is to that town; "
    "coast_km is the distance to the coast. If search.widened is set, say so first.\n"
    "- After a search the app itself shows the list of places, with map markers and a 'Create "
    "here' button for each. So do not repeat the list or make a table of it: answer in under "
    "120 words and end by pointing to 'Create here'.\n"
    "- Act, do not offer: if the user names several wishes (e.g. near shore, or floating), run "
    "one search per wish, at most three, and compare the winners. Never show argument names "
    "such as max_depth_m to the user; say it in plain words.\n"
    "- Say why the top place wins (energy, depth, distance, storms), name one or two "
    "alternatives with their trade-off, and say in one line how many cells were checked and "
    "what was not checked (data_note). Quote coordinates. If nothing fits, pass on which limit "
    "to relax and offer to search again; never make up a place. The search covers the sea "
    "only: for land, check_location gives a rough figure.\n"
    "- When the user asks you to create a site, create it with a tool; never tell them to add it "
    "by hand. With no place given, use create_best_site with its defaults.\n"
    "- For a capacity ('60 MW') or a budget, pass target_mw or budget_bdt to "
    "suggest_site_locations or create_best_site; never work out the turbine count or cost "
    "yourself. A question ('best site for 60 MW?') gets suggest_site_locations and an offer to "
    "create it. budget_bdt is in BDT (1 lakh = 100,000; 1 crore = 10,000,000). For another "
    "currency, ask for the amount in BDT; never invent an exchange rate. Say that the build "
    "cost per MW is an illustrative assumption unless the user gave it.\n"
    "- Before creating, if the request is vague, you may first call suggest_site_locations. "
    "After creating, report the new site's name, turbine class, count, and its physics "
    "(conservative) and AI (upper-range) yield, plus any warnings. State turbine specs (rated "
    "power, rotor, hub height) only from tool results."
)

_SITE = {"type": "string", "description": "A site's id (UUID) or exact name."}
_MODEL = {"type": "string", "description": "Turbine class id, e.g. g36, g45 or g62."}
_COUNT = {"type": "integer", "minimum": 1, "maximum": 80, "description": "Number of turbines."}
_METRIC = {
    "type": "string",
    "enum": ["physics_cf", "corrected_cf", "mean_ws_ms", "physics_aep_mwh"],
    "description": "What 'best' means. Omit for the default: physics_cf (the conservative "
    "capacity factor), or physics_aep_mwh when only a budget is given.",
}
_TARGETS = {
    "target_mw": {
        "type": "number",
        "exclusiveMinimum": 0,
        "description": "Installed capacity wanted, in MW. The turbine count is worked out; do "
        "not also give count.",
    },
    "budget_bdt": {
        "type": "number",
        "exclusiveMinimum": 0,
        "description": "Most the build may cost, in BDT.",
    },
    "capex_bdt_per_mw": {
        "type": "number",
        "exclusiveMinimum": 0,
        "description": "Build cost per MW in BDT, only if the user gave one.",
    },
}
_REGION = {
    "type": "string",
    "enum": list(design.REGIONS),
    "description": "Region (default bay_of_bengal).",
}
_SEARCH = {
    "region": _REGION,
    "near": {
        "type": "string",
        "description": "Search around this place instead of a region: a site of the user or one "
        f"of {', '.join([*study_grid.PLACES, *study_grid.INLAND])}.",
    },
    "lat": {"type": "number", "description": "Search around this point (with lon)."},
    "lon": {"type": "number"},
    "within_km": {"type": "number", "description": "Radius around near or lat/lon (60)."},
    "priority": {
        "type": "string",
        "enum": list(study_grid.TOLERANCE),
        "description": "Only if the user says what matters most; omit for balanced.",
    },
    "max_depth_m": {
        "type": "number",
        "description": "Deepest sea allowed, 10-1000 (50 = fixed foundations; more = floating).",
    },
    "min_depth_m": {"type": "number", "description": "Shallowest sea allowed (5)."},
    "min_coast_km": {"type": "number", "description": "Least distance from the coast (5)."},
    "max_coast_km": {"type": "number", "description": "Most distance from the coast."},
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
        "Search Bangladesh's sea for the best places for a new wind site, with depth, distance "
        "to the coast, past cyclones, best turbine class and yield; optionally near a place, for "
        "a MW target or a budget. Shows them on the map. Saves nothing.",
        {
            **_SEARCH,
            "metric": _METRIC,
            "turbine_class_id": _MODEL,
            "count": _COUNT,
            **_TARGETS,
        },
        [],
    ),
    _fn(
        "check_location",
        "Check one place or coordinate: sea depth, distance to the coast, cautions (borders, "
        "protected forest, too deep), yield, and how it compares with the rest of the sea. "
        "Saves nothing.",
        {
            "near": {"type": "string", "description": "Name of a coastal place or a saved site."},
            "lat": {"type": "number"},
            "lon": {"type": "number"},
        },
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
        "Search the sea and create a NEW site at the best place (e.g. 'create the best site "
        "in the Bay of Bengal', 'create a 60 MW site', 'create the best site for 5 billion "
        "BDT'). Picks the turbine class too unless given.",
        {
            **_SEARCH,
            "metric": _METRIC,
            "turbine_class_id": _MODEL,
            "count": _COUNT,
            **_TARGETS,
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


# Not useful for an answer; leaving them out saves tokens (the free tier limits them per minute).
_FOR_THE_APP = {
    "code",
    "suggested_layout_dir",
    "matched_reference",
    "south",
    "north",
    "west",
    "east",
}


def _short(value: Any, *, drop: frozenset[str] | set[str] = frozenset()) -> Any:
    """`value` without empty entries and the `drop` keys, at every level."""
    if isinstance(value, list):
        return [_short(v, drop=drop) for v in value]
    if isinstance(value, dict):
        return {
            k: _short(v, drop=drop)
            for k, v in value.items()
            if v not in (None, [], "") and k not in drop
        }
    return value


def _best_site_args(args: dict[str, Any]) -> dict[str, Any]:
    if args.get("near"):  # models often add the place's coordinates as well
        args = {k: v for k, v in args.items() if k not in ("lat", "lon")}
    return _pick(
        args,
        **{name: name for name in _SEARCH},
        metric="metric",
        model="turbine_class_id",
        count="count",
        target_mw="target_mw",
        budget_bdt="budget_bdt",
        capex_bdt_per_mw="capex_bdt_per_mw",
    )


def _compact_result(res: DesignResultOut) -> dict[str, Any]:
    s = res.site
    cell = study_grid.cell_at(s.lat, s.lon)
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
        **({"sea": {k: cell[k] for k in ("depth_m", "coast_km", "cyclones")}} if cell else {}),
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


def keep_place(name: str, raw_args: str, question: str) -> str:
    """Puts back the place the user named when the model left it out of a search."""
    if name not in ("suggest_site_locations", "create_best_site"):
        return raw_args
    place = study_grid.place_in(question)
    try:
        args = json.loads(raw_args or "{}")
    except ValueError:
        return raw_args  # reported to the model by the tool runner
    if place is None or not isinstance(args, dict):
        return raw_args
    if any(args.get(k) for k in ("near", "lat", "lon")) or args.get("region") not in (
        None,
        "",
        design.DEFAULT_REGION,
        "bangladesh",
    ):
        return raw_args
    return json.dumps({**args, "near": place})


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
            res = design.suggest_locations(db, owner, SuggestIn(**_best_site_args(args)))
            out = _short(res.model_dump(mode="json"), drop=_FOR_THE_APP)
            for c in out["candidates"]:
                del c["metrics"]["turbine_class_id"]  # also on the candidate itself
            out[ACTION_KEY] = {
                "type": "candidates",
                "region": res.region.label,
                "candidates": [c.model_dump(mode="json", by_alias=True) for c in res.candidates],
            }
            return out
        if name == "check_location":
            near = args.get("near") or None
            query = (  # checks types and ranges
                SuggestIn(near=near)
                if near
                else SuggestIn(lat=args.get("lat"), lon=args.get("lon"))
            )
            return design.check_location(
                db, owner, near=query.near, lat=query.lat, lon=query.lon
            ).model_dump(mode="json")
        if name == "suggest_site_changes":
            sid = _site_id(db, owner, args.get("site"), default_site_id)
            return design.suggest_site_changes(db, owner, sid).model_dump(mode="json")
        if name == "create_best_site":
            body = BestSiteIn(**_best_site_args(args), **_pick(args, name="name"))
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
