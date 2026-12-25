"""SQLAlchemy models. Import every model module here so Alembic autogenerate sees it."""

from app.models.doc_chunk import DocChunk
from app.models.plan_decision import PlanDecision
from app.models.showcase import ShowcasePhoto, ShowcaseSettings, ShowcaseVersion, ShowcaseView
from app.models.site import Site, Turbine
from app.models.turbine_class import TurbineClass
from app.models.user import RefreshToken, User

__all__ = [
    "DocChunk",
    "PlanDecision",
    "RefreshToken",
    "ShowcasePhoto",
    "ShowcaseSettings",
    "ShowcaseVersion",
    "ShowcaseView",
    "Site",
    "Turbine",
    "TurbineClass",
    "User",
]
