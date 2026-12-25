"""What operators decided about plans. Rows are only added; a trigger refuses the rest."""

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

DECISIONS = ("approved", "rejected", "data_checked", "stopped", "started")


class PlanDecision(Base):
    __tablename__ = "plan_decisions"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('approved', 'rejected', 'data_checked', 'stopped', 'started')",
            name="decision_valid",
        ),
    )

    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decision: Mapped[str] = mapped_column(String(16))
    # The account, without its name. No foreign key: the log outlives the account.
    operator_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    day: Mapped[date | None] = mapped_column(Date)
    plan_id: Mapped[str | None] = mapped_column(String(16))
    detail: Mapped[str | None] = mapped_column(String(200))  # what was strange in the data
    seal: Mapped[str] = mapped_column(String(64))  # over this row and the seal before it
