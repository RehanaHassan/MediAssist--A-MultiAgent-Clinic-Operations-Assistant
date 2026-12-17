"""Patients over REST (stories 41, 42). Every rule lives in mediassist.patients.

Refusals come back as {"detail": "<code>", "message": "<plain English>"}. Invalid
fields answer 422 with a plain-English message per field (like PUT /profile).
"""

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from mediassist.appointments import Caller
from mediassist.auth import require_role
from mediassist.db import get_session
from mediassist.models import Gender, Patient, Role, User
from mediassist.patients import ContactDetails, PatientError, PatientService
from mediassist.validation import check_age, clean_name, normalize_cnic, normalize_phone

router = APIRouter(prefix="/patients", tags=["patients"])


# The access table gives the Admin no access to Patient records, so every endpoint
# refuses the Admin before the request body is even read (403, never 422).
_patient_record_roles = require_role(Role.PATIENT, Role.RECEPTIONIST, Role.DOCTOR)


def get_caller(user: User = Depends(_patient_record_roles)) -> Caller:
    return Caller.from_user(user)


def get_service(session: Session = Depends(get_session)) -> PatientService:
    return PatientService(session)


def register_error_handler(app: FastAPI) -> None:
    @app.exception_handler(PatientError)
    async def _patient_error(_request: Request, error: PatientError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


class PatientOut(BaseModel):
    id: int
    name: str
    phone: str | None
    age: int | None
    gender: Gender | None
    cnic: str | None
    email: str | None
    is_walk_in: bool
    has_sign_in: bool
    profile_complete: bool

    @classmethod
    def of(cls, patient: Patient) -> "PatientOut":
        return cls(
            id=patient.id,
            name=patient.name,
            phone=patient.phone,
            age=patient.age,
            gender=patient.gender,
            cnic=patient.cnic,
            email=patient.email,
            is_walk_in=patient.is_walk_in,
            has_sign_in=patient.user_id is not None,
            profile_complete=patient.profile_complete,
        )


class ContactIn(BaseModel):
    """Name, mobile, age and gender are required; the CNIC is optional. No email."""

    name: str
    phone: str
    age: int
    gender: Gender
    cnic: str | None = None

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

    @field_validator("cnic")
    @classmethod
    def _cnic(cls, value: str | None) -> str | None:
        return normalize_cnic(value) if value and value.strip() else None

    def details(self) -> ContactDetails:
        return ContactDetails(self.name, self.phone, self.age, self.gender, self.cnic)


@router.get("", response_model=list[PatientOut])
def search_patients(
    search: str = Query(min_length=2, max_length=60, description="Part of a name, mobile number or CNIC"),
    caller: Caller = Depends(get_caller),
    service: PatientService = Depends(get_service),
) -> list[PatientOut]:
    """Receptionists and Doctors; at most 20 matches, by name."""
    return [PatientOut.of(p) for p in service.search(caller, search)]


@router.post("/walk-in", response_model=PatientOut, status_code=201)
def register_walk_in(
    body: ContactIn,
    caller: Caller = Depends(get_caller),
    service: PatientService = Depends(get_service),
) -> PatientOut:
    """Receptionist only: a Patient with no email and no sign-in."""
    return PatientOut.of(service.register_walk_in(caller, body.details()))


@router.get("/{patient_id}", response_model=PatientOut)
def get_patient(
    patient_id: int,
    caller: Caller = Depends(get_caller),
    service: PatientService = Depends(get_service),
) -> PatientOut:
    return PatientOut.of(service.get(caller, patient_id))


@router.put("/{patient_id}", response_model=PatientOut)
def update_patient(
    patient_id: int,
    body: ContactIn,
    caller: Caller = Depends(get_caller),
    service: PatientService = Depends(get_service),
) -> PatientOut:
    """Receptionist only: contact details of any Patient."""
    return PatientOut.of(service.update_contact(caller, patient_id, body.details()))
