"""The signed-in Patient's own profile: GET /profile and PUT /profile (stories 5, 6).

Patients only. Staff get 403: Receptionists edit Patients through their own
screens (MA-11). Invalid fields answer 422 with a plain-English message per field.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLog
from mediassist.auth import require_role
from mediassist.db import get_session
from mediassist.models import Gender, Patient, Role, User
from mediassist.validation import check_age, clean_name, normalize_phone

router = APIRouter(prefix="/profile", tags=["profile"])

PROFILE_NOT_FOUND = "profile_not_found"
FIELDS = ("name", "phone", "age", "gender")


class ProfileOut(BaseModel):
    name: str
    phone: str | None
    age: int | None
    gender: Gender | None
    email: str | None  # from sign-up; not editable here
    profile_complete: bool


class ProfileIn(BaseModel):
    name: str
    phone: str
    age: int
    gender: Gender

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_name(value)

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        return normalize_phone(value)

    @field_validator("age")
    @classmethod
    def _age(cls, value: int) -> int:
        return check_age(value)


def _own_patient(user: User) -> Patient:
    if user.patient is None:  # pragma: no cover - POST /auth/register always creates one
        raise HTTPException(404, detail=PROFILE_NOT_FOUND)
    return user.patient


def _out(patient: Patient) -> ProfileOut:
    return ProfileOut(
        name=patient.name,
        phone=patient.phone,
        age=patient.age,
        gender=patient.gender,
        email=patient.email,
        profile_complete=patient.profile_complete,
    )


@router.get("", response_model=ProfileOut)
def get_profile(user: User = Depends(require_role(Role.PATIENT))) -> ProfileOut:
    return _out(_own_patient(user))


@router.put("", response_model=ProfileOut)
def update_profile(
    body: ProfileIn,
    user: User = Depends(require_role(Role.PATIENT)),
    session: Session = Depends(get_session),
) -> ProfileOut:
    """Replace name, phone, age and gender. Always the caller's own record."""
    patient = _own_patient(user)
    changed = [field for field in FIELDS if getattr(patient, field) != getattr(body, field)]
    for field in FIELDS:
        setattr(patient, field, getattr(body, field))
    # The summary names the changed fields only, never their values.
    ActivityLog(session).record(user.id, Role.PATIENT, "update_profile", f"fields={','.join(changed) or 'none'}")
    session.commit()
    return _out(patient)
