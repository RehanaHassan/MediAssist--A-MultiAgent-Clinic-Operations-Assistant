"""Sign-up as Patient (POST /auth/register) and the caller's identity (GET /me)."""

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mediassist.auth import VerifiedToken, current_user, verified_token
from mediassist.db import get_session
from mediassist.models import ActivityLogEntry, Patient, Role, User
from mediassist.repositories import ActivityLogRepository, UserRepository

router = APIRouter(tags=["auth"])


class Me(BaseModel):
    user_id: int
    role: Role
    name: str
    email: str | None
    patient_id: int | None = None
    doctor_id: int | None = None
    # Only meaningful for Patients; null for Staff.
    profile_complete: bool | None = None


def _me(user: User, token: VerifiedToken) -> Me:
    me = Me(user_id=user.id, role=user.role, name=token.name or "", email=token.email)
    if user.role == Role.PATIENT and user.patient is not None:
        me.patient_id = user.patient.id
        me.name = user.patient.name or me.name
        me.email = user.patient.email or me.email
        me.profile_complete = user.patient.profile_complete
    elif user.role == Role.PATIENT:
        me.profile_complete = False
    elif user.role == Role.DOCTOR and user.doctor is not None:
        me.doctor_id = user.doctor.id
        me.name = user.doctor.name
    return me


@router.post("/auth/register", response_model=Me, status_code=status.HTTP_201_CREATED)
def register(
    response: Response,
    token: VerifiedToken = Depends(verified_token),
    session: Session = Depends(get_session),
) -> Me:
    """Called after the first Firebase sign-up (or first Google sign-in).

    Always creates a User with Role Patient and an empty Patient record. The request
    body is never read, so a Role sent by the client has no effect. Idempotent: an
    already-registered caller gets their existing account back (200), unchanged.
    """
    users = UserRepository(session)
    existing = users.get_by_firebase_uid(token.firebase_uid)
    if existing is None:
        user = User(firebase_uid=token.firebase_uid, role=Role.PATIENT)
        user.patient = Patient(name=token.name or "", email=token.email)
        try:
            users.add(user)
            ActivityLogRepository(session).add(
                ActivityLogEntry(user=user, role=Role.PATIENT, action="register", result="Patient account created")
            )
            session.commit()
            return _me(user, token)
        except IntegrityError:
            # A concurrent register for the same UID won the race; fall through to it.
            session.rollback()
            existing = users.get_by_firebase_uid(token.firebase_uid)
            if existing is None:  # pragma: no cover - not a UID clash
                raise

    response.status_code = status.HTTP_200_OK
    return _me(existing, token)


@router.get("/me", response_model=Me)
def me(user: User = Depends(current_user), token: VerifiedToken = Depends(verified_token)) -> Me:
    return _me(user, token)
