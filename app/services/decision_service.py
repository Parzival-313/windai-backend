"""The operator's side of the demand planner: approve, reject, release strange data, stop.

AEOLUS still switches nothing. This is the record of who decided what and when, for the people who
do. Each row carries a seal (HMAC) over itself and the row before it, so a changed or missing row
in the middle shows; a database trigger also refuses changes. A row cut off at the very end cannot
be seen this way.
"""

import hashlib
import hmac
import json
import logging
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ConflictError
from app.models.plan_decision import PlanDecision

logger = logging.getLogger(__name__)
SHOWN = 20
_LOCK = 641_000_008  # one writer at a time, or two rows could follow the same one


def _key(purpose: bytes) -> bytes:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(secret, purpose, hashlib.sha256).digest()


def _seal(row: PlanDecision, before: str) -> str:
    body = [
        before, row.number, row.at.astimezone(UTC).isoformat(), row.decision, str(row.operator_id),
        row.day.isoformat() if row.day else None, row.plan_id, row.detail,
    ]  # fmt: skip
    text_ = json.dumps(body, separators=(",", ":")).encode()
    return hmac.new(_key(b"aeolus decision log v1"), text_, hashlib.sha256).hexdigest()


def _last(db: Session, *where: Any) -> PlanDecision | None:
    return db.scalar(
        select(PlanDecision).where(*where).order_by(PlanDecision.number.desc()).limit(1)
    )


def is_stopped(db: Session) -> bool:
    last = _last(db, PlanDecision.decision.in_(("stopped", "started")))
    return last is not None and last.decision == "stopped"


def is_released(db: Session, day: date, why: str) -> bool:
    """Did an operator accept exactly this strange data? Anything new must be looked at again."""
    try:
        row = _last(
            db, PlanDecision.decision == "data_checked", PlanDecision.day == day,
            PlanDecision.detail == why,
        )  # fmt: skip
    except SQLAlchemyError:  # no log, no release; the simulation itself goes on
        logger.exception("the decision log cannot be read")
        return False
    return row is not None


def is_approved(db: Session, plan_id: str) -> bool:
    last = _last(
        db, PlanDecision.plan_id == plan_id, PlanDecision.decision.in_(("approved", "rejected"))
    )
    return last is not None and last.decision == "approved" and not is_stopped(db)


def add(
    db: Session, operator_id: uuid.UUID, decision: str, plan: dict[str, Any] | None = None
) -> PlanDecision:
    db.execute(text("SELECT pg_advisory_xact_lock(:n)"), {"n": _LOCK})
    if decision == "approved":
        assert plan is not None
        if is_stopped(db):
            raise ConflictError("All plans are stopped. Start again first.", code="PLANS_STOPPED")
        if plan["needsPerson"]:
            raise ConflictError(
                "Yesterday's data looks strange. Check it first.", code="DATA_NOT_CHECKED"
            )
    if decision == "data_checked" and plan is not None and plan["dataCheck"]["ok"]:
        raise ConflictError("The data of that day is not strange.", code="NOTHING_TO_CHECK")
    before = _last(db)
    row = PlanDecision(
        number=before.number + 1 if before else 1,
        at=datetime.now(UTC),
        decision=decision,
        operator_id=operator_id,
        day=date.fromisoformat(plan["day"]) if plan else None,
        plan_id=plan["planId"] if plan and decision != "data_checked" else None,
        detail=plan["dataCheck"]["why"] if plan and decision == "data_checked" else None,
    )
    row.seal = _seal(row, before.seal if before else "")
    db.add(row)
    db.commit()
    return row


def _shown(row: PlanDecision) -> dict[str, Any]:
    who = hmac.new(_key(b"aeolus operator label v1"), row.operator_id.bytes, hashlib.sha256)
    return {
        "number": row.number,
        "at": row.at.astimezone(UTC).isoformat(),
        "decision": row.decision,
        "operator": who.hexdigest()[:6],  # the same person, never their name
        "day": row.day.isoformat() if row.day else None,
        "planId": row.plan_id,
        "detail": row.detail,
    }


def log(db: Session) -> dict[str, Any]:
    rows = list(db.scalars(select(PlanDecision).order_by(PlanDecision.number)))
    before, whole = "", True
    for i, row in enumerate(rows, start=1):
        whole = whole and row.number == i and hmac.compare_digest(row.seal, _seal(row, before))
        before = row.seal
    return {
        "stopped": is_stopped(db),
        "unchanged": whole,
        "total": len(rows),
        "decisions": [_shown(r) for r in rows[: -SHOWN - 1 : -1]],
    }
