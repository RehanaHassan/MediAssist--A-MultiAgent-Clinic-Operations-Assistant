"""Small builders for test data. Each one adds through a repository and returns the entity."""

from datetime import datetime, time
from itertools import count

from sqlalchemy.orm import Session

from mediassist.models import Appointment, Doctor, Gender, Patient, Role, User, WeeklyScheduleEntry
from mediassist.repositories import AppointmentRepository, DoctorRepository, PatientRepository, UserRepository

_ids = count(1)


def make_user(session: Session, role: Role = Role.PATIENT) -> User:
    return UserRepository(session).add(User(firebase_uid=f"uid-{next(_ids)}", role=role))


def make_patient(session: Session, *, name: str = "Ali Raza", with_user: bool = True) -> Patient:
    user = make_user(session, Role.PATIENT) if with_user else None
    return PatientRepository(session).add(
        Patient(name=name, phone="03001234567", age=34, gender=Gender.MALE, user=user, is_walk_in=not with_user)
    )


def make_doctor(session: Session, *, name: str = "Dr. Sara Khan", specialty: str = "General Physician") -> Doctor:
    doctor = Doctor(name=name, specialty=specialty, user=make_user(session, Role.DOCTOR))
    doctor.weekly_schedule.append(WeeklyScheduleEntry(weekday=0, start_time=time(9), end_time=time(13)))
    return DoctorRepository(session).add(doctor)


def make_appointment(
    session: Session, patient: Patient, doctor: Doctor, slot_start: datetime = datetime(2026, 12, 21, 9, 0)
) -> Appointment:
    return AppointmentRepository(session).add(Appointment(patient=patient, doctor=doctor, slot_start=slot_start))
