"""GET /activity-log: the Admin's browser over the Activity Log.

Admin only. Read only: there is no endpoint that edits or deletes an entry.
"""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mediassist.auth import require_role
from mediassist.clock import ClinicClock, get_clock
from mediassist.db import get_session
from mediassist.models import ActivityLogEntry, Role, User
from mediassist.repositories import ActivityLogRepository

router = APIRouter(prefix="/activity-log", tags=["activity log"])

INVALID_DATE_RANGE = "invalid_date_range"
MAX_PAGE_SIZE = 200


class ActivityLogEntryOut(BaseModel):
    id: int
    timestamp: datetime  # UTC, with offset
    user_id: int | None
    user_name: str | None  # the Patient's, Doctor's or Staff member's name; null for system actions
    role: Role | None
    action: str
    args_summary: str
    result: str


class ActivityLogPage(BaseModel):
    items: list[ActivityLogEntryOut]
    total: int
    page: int
    page_size: int
    timezone: str  # the clinic's, for showing timestamps in clinic time


def _user_name(user: User | None) -> str | None:
    if user is None:
        return None
    if user.patient is not None:
        return user.patient.name or None
    if user.doctor is not None:
        return user.doctor.name
    return user.name or None  # Receptionists and the Admin


def _out(entry: ActivityLogEntry) -> ActivityLogEntryOut:
    return ActivityLogEntryOut(
        id=entry.id,
        timestamp=entry.timestamp,
        user_id=entry.user_id,
        user_name=_user_name(entry.user),
        role=entry.role,
        action=entry.action,
        args_summary=entry.args_summary,
        result=entry.result,
    )


@router.get("", response_model=ActivityLogPage)
def browse(
    user_id: int | None = None,
    role: Role | None = None,
    action: str | None = None,
    result: str | None = Query(None, description='Start of the result, e.g. "success" or "refused"'),
    date_from: date | None = Query(None, description="Clinic date, inclusive"),
    date_to: date | None = Query(None, description="Clinic date, inclusive"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
    _admin: User = Depends(require_role(Role.ADMIN)),
    session: Session = Depends(get_session),
    clock: ClinicClock = Depends(get_clock),
) -> ActivityLogPage:
    """Entries newest first, filtered and paginated."""
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, detail=INVALID_DATE_RANGE)
    entries, total = ActivityLogRepository(session).search(
        user_id=user_id,
        role=role,
        action=action,
        result=result,
        start=clock.to_utc(datetime.combine(date_from, datetime.min.time())) if date_from else None,
        end=clock.to_utc(datetime.combine(date_to + timedelta(days=1), datetime.min.time())) if date_to else None,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    return ActivityLogPage(
        items=[_out(e) for e in entries], total=total, page=page, page_size=page_size, timezone=str(clock.tz)
    )


@router.get("/actions", response_model=list[str])
def actions(
    _admin: User = Depends(require_role(Role.ADMIN)),
    session: Session = Depends(get_session),
) -> list[str]:
    """Every action recorded so far, for the action filter."""
    return ActivityLogRepository(session).actions()
