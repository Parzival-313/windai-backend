"""Offline P9 handoff verification tests.

Checks route registration, mandatory disclaimer defaults across schemas, shared
Postman collection/environment completeness for "Pallab - features", and presence of
key operational/frontend documentation sections without reading `.env` or calling live APIs.
"""

import json
import re
from pathlib import Path

from app.main import app
from app.schemas.aep import SiteYieldOut
from app.schemas.ml import SiteYieldMLOut
from app.schemas.ranking import BangladeshRankingOut
from app.schemas.resource import DEMO_DISCLAIMER, ReferenceSiteListOut, SiteResourceOut
from app.schemas.summary import SiteSummaryOut
from app.schemas.what_if import SiteWhatIfOut

REPO_ROOT = Path(__file__).resolve().parents[1]
POSTMAN_COLLECTION_PATH = REPO_ROOT / "docs" / "postman" / "postman_collection.json"
POSTMAN_ENV_PATH = REPO_ROOT / "docs" / "postman" / "postman_env.json"
TEAM_MANUAL_PATH = REPO_ROOT / "docs" / "TEAM_MANUAL.md"
FRONTEND_CHANGES_PATH = REPO_ROOT / "docs" / "FRONTEND_CHANGES.md"

EXPECTED_PALLAB_REQUESTS = [
    "List Reference Sites",
    "List Reference Sites (BD Only)",
    "Get Site Resource",
    "Get Site Physics Yield",
    "Get Site ML Yield",
    "Site-Aware Chat (Plain Text)",
    "Site-Aware Chat (SSE Stream)",
    "Generate Site AI Summary (English)",
    "Generate Site AI Summary (Bangla)",
    "Search RAG Documentation",
    "Rank Bangladesh Reference Sites",
    "Simulate Site What-If",
]


def test_expected_routes_and_methods_registered():
    openapi_paths = app.openapi()["paths"]
    route_methods: dict[str, set[str]] = {
        path: {m.upper() for m in ops}
        for path, ops in openapi_paths.items()
    }

    expected = {
        "/health": {"GET"},
        "/api/v1/auth/login": {"POST"},
        "/api/v1/auth/refresh": {"POST"},
        "/api/v1/auth/logout": {"POST"},
        "/api/v1/auth/me": {"GET"},
        "/api/v1/auth/change-password": {"POST"},
        "/api/v1/turbine-classes": {"GET"},
        "/api/v1/turbine-classes/{class_id}": {"GET"},
        "/api/v1/turbine-classes/{class_id}/power-curve": {"GET"},
        "/api/v1/sites": {"GET", "POST"},
        "/api/v1/sites/{site_id}": {"GET", "PATCH", "DELETE"},
        "/api/v1/sites/{site_id}/turbines": {"GET", "PUT"},
        "/api/v1/sites/{site_id}/layout/generate": {"POST"},
        "/api/v1/sites/{site_id}/turbines/{label}": {"PATCH"},
        "/api/v1/sites/{site_id}/resource": {"GET"},
        "/api/v1/sites/{site_id}/yield": {"GET"},
        "/api/v1/sites/{site_id}/yield/ml": {"GET"},
        "/api/v1/sites/{site_id}/what-if": {"POST"},
        "/api/v1/sites/{site_id}/summary": {"POST"},
        "/api/v1/reference-sites": {"GET"},
        "/api/v1/reference-sites/rank": {"GET"},
        "/api/v1/docs/search": {"GET"},
        "/api/v1/chat": {"POST"},
        "/api/v1/chat/stream": {"POST"},
    }
    for path, methods in expected.items():
        assert path in route_methods, f"Missing route: {path}"
        assert methods <= route_methods[path], f"Missing methods for {path}: {methods}"


def test_screening_and_ml_schemas_default_disclaimer():
    assert DEMO_DISCLAIMER == "demo screening data, not bankable"
    schemas = [
        ReferenceSiteListOut,
        SiteResourceOut,
        SiteYieldOut,
        SiteYieldMLOut,
        SiteSummaryOut,
        BangladeshRankingOut,
        SiteWhatIfOut,
    ]
    for schema in schemas:
        field = schema.model_fields.get("disclaimer")
        assert field is not None, f"{schema.__name__} missing disclaimer field"
        assert field.default == DEMO_DISCLAIMER


def test_shared_postman_collection_and_env_for_pallab_features():
    collection = json.loads(POSTMAN_COLLECTION_PATH.read_text(encoding="utf-8"))
    env = json.loads(POSTMAN_ENV_PATH.read_text(encoding="utf-8"))

    folders = {folder["name"]: folder for folder in collection["item"] if "name" in folder}
    assert "Pallab - features" in folders
    pallab_folder = folders["Pallab - features"]
    items = pallab_folder["item"]
    prefix = [item["name"] for item in items[: len(EXPECTED_PALLAB_REQUESTS)]]
    assert prefix == EXPECTED_PALLAB_REQUESTS

    for item in items:
        events = item.get("event", [])
        test_events = [ev for ev in events if ev.get("listen") == "test"]
        assert test_events, f"Missing Postman test script on {item['name']}"
        exec_lines = test_events[0].get("script", {}).get("exec", [])
        script_text = "\n".join(exec_lines)
        assert script_text.strip(), f"Empty test script on {item['name']}"
        assert "pm.test(" in script_text
        assert "pm.expect(" in script_text or "pm.response.to.have.status" in script_text

    env_values = {entry["key"]: entry for entry in env["values"]}
    vars_used = set(re.findall(r"\{\{([A-Za-z0-9_]+)\}\}", json.dumps(pallab_folder)))
    vars_used.add("accessToken")
    missing_vars = vars_used - set(env_values)
    assert not missing_vars, f"Postman env missing variables: {sorted(missing_vars)}"

    for secret_key in ("accessToken", "refreshToken", "adminPassword", "newAdminPassword"):
        assert secret_key in env_values
        assert env_values[secret_key]["value"] == ""


def test_team_manual_and_frontend_checklist_cover_core_topics():
    manual = TEAM_MANUAL_PATH.read_text(encoding="utf-8")
    frontend = FRONTEND_CHANGES_PATH.read_text(encoding="utf-8")

    required_keywords = [
        "alembic upgrade head",
        "seed-sites",
        "ingest-docs",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "demo screening data, not bankable",
        "extrapolating",
        "what-if",
        "reference-sites/rank",
    ]
    for keyword in required_keywords:
        assert keyword in manual, f"TEAM_MANUAL.md missing '{keyword}'"

    for keyword in (
        "demo screening data, not bankable",
        "extrapolating",
        "what-if",
        "reference-sites/rank",
        "/api/v1/docs/search",
        "/api/v1/sites/{id}/summary",
        "site_id",
    ):
        assert keyword in frontend, f"FRONTEND_CHANGES.md missing '{keyword}'"
