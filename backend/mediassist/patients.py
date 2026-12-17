"""The Patient service: finding Patients, registering Walk-in Patients and editing
contact details (stories 41, 42). REST (mediassist.api.patients) and the MCP
Patient records server (MA-17) both call it, so the access table lives here.

Access table (spec § Access table), Patient contact details column:

| Role         | search / read | register Walk-in | edit contact details   |
|--------------|---------------|------------------|------------------------|
| Patient      | own only      | no               | no (own via /profile)  |
| Receptionist | all           | yes              | yes                    |
| Doctor       | all           | no               | no                     |
| Admin        | none          | no               | no                     |

Nothing here returns Visit Notes: Receptionists never see clinical content (story 44).
A Patient asking for another Patient gets "not found".
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, fields

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLogChanges, ChangeLog
from mediassist.appointments import Caller
from mediassist.models import Gender, Patient, Role
from mediassist.repositories import PatientRepository

SEARCH_LIMIT = 20


class PatientError(Exception):
    code = "patient_error"
    status = 400
    message = "The request could not be completed."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class PatientForbidden(PatientError):
    code, status, message = "forbidden", 403, "Your Role cannot do that with Patient records."


class PatientNotFound(PatientError):
    code, status, message = "patient_not_found", 404, "No such Patient."


class PatientExists(PatientError):
    code, status, message = (
        "patient_exists",
        409,
        "A Patient with this name and mobile number is already registered. Search for them instead.",
    )


@dataclass(frozen=True)
class ContactDetails:
    """Already validated (see mediassist.validation)."""

    name: str
    phone: str
    age: int
    gender: Gender
    cnic: str | None = None


_READERS = frozenset({Role.RECEPTIONIST, Role.DOCTOR})
_DIGITS = re.compile(r"\D")


class PatientService:
    def __init__(self, session: Session, *, change_log: ChangeLog | None = None):
        self.session = session
        self.patients = PatientRepository(session)
        self.change_log = change_log or ActivityLogChanges()

    # Reads ------------------------------------------------------------------

    def search(self, caller: Caller, query: str, *, limit: int = SEARCH_LIMIT) -> Sequence[Patient]:
        """Patients whose name (from a word start), mobile number or CNIC matches `query`, by name."""
        if caller.role not in _READERS:
            raise PatientForbidden("Only Receptionists and Doctors can search Patients.")
        text = " ".join(query.split()).lower()
        if not text:
            return []
        # Names match from the start of any word: "ali" finds "Ali Raza", not "Ayesha Malik".
        name = func.lower(Patient.name)
        conditions = [name.startswith(text, autoescape=True), name.contains(" " + text, autoescape=True)]
        digits = _DIGITS.sub("", query)
        if len(digits) >= 3:
            phone_digits = {digits}
            if digits.startswith("92"):  # +92 300 ... is stored as 0300...
                phone_digits.add("0" + digits[2:])
            conditions += [Patient.phone.contains(d, autoescape=True) for d in phone_digits]
            conditions.append(func.replace(Patient.cnic, "-", "").contains(digits, autoescape=True))
        return self.session.scalars(
            select(Patient).where(or_(*conditions)).order_by(Patient.name, Patient.id).limit(limit)
        ).all()

    def get(self, caller: Caller, patient_id: int) -> Patient:
        if caller.role == Role.ADMIN:
            raise PatientForbidden("Admins have no access to Patient records.")
        patient = self.patients.get(patient_id)
        if patient is None or (caller.role == Role.PATIENT and caller.patient_id != patient_id):
            raise PatientNotFound()
        return patient

    # Changes ----------------------------------------------------------------

    def register_walk_in(self, caller: Caller, details: ContactDetails) -> Patient:
        """A Patient with no email and no sign-in, ready to book (story 41)."""
        self._require_receptionist(caller, "register Walk-in Patients")
        duplicate = self.session.scalar(
            select(Patient.id).where(func.lower(Patient.name) == details.name.lower(), Patient.phone == details.phone)
        )
        if duplicate is not None:
            raise PatientExists()
        patient = self.patients.add(Patient(**_values(details), email=None, is_walk_in=True, user=None))
        self.change_log.change_made(self.session, caller, "register_walk_in", {"patient_id": patient.id})
        self.session.commit()
        return patient

    def update_contact(self, caller: Caller, patient_id: int, details: ContactDetails) -> Patient:
        """Story 42. The email is not editable: it comes from the Patient's sign-in."""
        self._require_receptionist(caller, "edit Patient contact details")
        patient = self.get(caller, patient_id)
        changed = [name for name, value in _values(details).items() if getattr(patient, name) != value]
        for name in changed:
            setattr(patient, name, getattr(details, name))
        self.change_log.change_made(
            self.session,
            caller,
            "update_patient",
            # Field names only, never the values.
            f"patient_id={patient.id}|fields={','.join(changed) or 'none'}",
        )
        self.session.commit()
        return patient

    @staticmethod
    def _require_receptionist(caller: Caller, what: str) -> None:
        if caller.role != Role.RECEPTIONIST:
            raise PatientForbidden(f"Only a Receptionist can {what}.")


def _values(details: ContactDetails) -> dict:
    return {f.name: getattr(details, f.name) for f in fields(details)}
