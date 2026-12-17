"""Demo Clinic seed data (spec § Seed data, § Demo passwords).

`seed()` makes the Clinic ready to demo:
- 4 Doctors with Weekly Schedules
- 1 Receptionist and 1 Admin
- about 40 Patients (a few Walk-ins)
- about 2 weeks of past Appointments with Visit Notes, plus upcoming Booked ones.

It is idempotent. People are found by a fixed Firebase UID (or, for Walk-ins, by
phone) and only added when missing. History is added only while the
Clinic has no Appointments. The same random seed gives the same people every run.

Seeded people get sample `@example.com` addresses (spec, Q31). Mail sent to them
goes nowhere.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from faker import Faker
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediassist.accounts import Account, AccountService
from mediassist.activity_log import ActivityLog
from mediassist.clock import ClinicClock
from mediassist.config import Settings
from mediassist.models import (
    Appointment,
    AppointmentStatus,
    CancelledBy,
    Doctor,
    Gender,
    Patient,
    Role,
    User,
    VisitNote,
    WeeklyScheduleEntry,
)
from mediassist.repositories import UserRepository
from mediassist.slots import BOOKING_WINDOW_DAYS, scheduled_slot_starts

RANDOM_SEED = 2026
EMAIL_DOMAIN = "example.com"
PATIENT_COUNT = 40
WALK_IN_COUNT = 5
HISTORY_DAYS = 14
MIN_PASSWORD_LENGTH = 8  # Firebase needs 6; demo passwords get a little more


class SetupError(Exception):
    """Setup cannot go on; the message says what to fix."""


# --- Passwords and accounts --------------------------------------------------


@dataclass(frozen=True)
class DemoPasswords:
    """One shared Patient password, one shared Doctor password, and unique
    Receptionist and Admin passwords. Never printed."""

    patient: str = field(repr=False)
    doctor: str = field(repr=False)
    receptionist: str = field(repr=False)
    admin: str = field(repr=False)

    @classmethod
    def from_settings(cls, settings: Settings) -> "DemoPasswords":
        values = {
            "DEMO_PATIENT_PASSWORD": settings.demo_patient_password,
            "DEMO_DOCTOR_PASSWORD": settings.demo_doctor_password,
            "DEMO_RECEPTIONIST_PASSWORD": settings.demo_receptionist_password,
            "DEMO_ADMIN_PASSWORD": settings.demo_admin_password,
        }
        plain = {name: (secret.get_secret_value() if secret else "") for name, secret in values.items()}
        missing = [name for name, value in plain.items() if not value]
        if missing:
            raise SetupError(f"Set these in .env first: {', '.join(missing)}.")
        short = [name for name, value in plain.items() if len(value) < MIN_PASSWORD_LENGTH]
        if short:
            raise SetupError(f"Use at least {MIN_PASSWORD_LENGTH} characters for: {', '.join(short)}.")
        passwords = cls(*plain.values())
        if len(set(plain.values())) < 4:
            raise SetupError(
                "The four demo passwords must all differ: the Receptionist and Admin "
                "passwords are unique, and Patients and Doctors each share their own."
            )
        return passwords

    def for_role(self, role: Role) -> str:
        return {
            Role.PATIENT: self.patient,
            Role.DOCTOR: self.doctor,
            Role.RECEPTIONIST: self.receptionist,
            Role.ADMIN: self.admin,
        }[role]


# --- What gets seeded --------------------------------------------------------


@dataclass(frozen=True)
class DoctorSeed:
    key: str
    name: str
    specialty: str
    email: str
    # (weekday 0=Monday, start hour, end hour)
    schedule: tuple[tuple[int, int, int], ...]


DOCTORS: tuple[DoctorSeed, ...] = (
    DoctorSeed(
        "doctor-1", "Dr. Sara Khan", "General Physician", f"dr.sara.khan@{EMAIL_DOMAIN}",
        tuple((day, 9, 13) for day in range(6)),  # Mon-Sat mornings
    ),
    DoctorSeed(
        "doctor-2", "Dr. Bilal Ahmed", "Paediatrician", f"dr.bilal.ahmed@{EMAIL_DOMAIN}",
        tuple((day, 16, 20) for day in range(5)),  # Mon-Fri evenings
    ),
    DoctorSeed(
        "doctor-3", "Dr. Hina Malik", "Gynaecologist", f"dr.hina.malik@{EMAIL_DOMAIN}",
        ((0, 10, 14), (2, 10, 14), (4, 10, 14), (5, 10, 13)),  # Mon, Wed, Fri, Sat
    ),
    DoctorSeed(
        "doctor-4", "Dr. Usman Tariq", "Diabetologist", f"dr.usman.tariq@{EMAIL_DOMAIN}",
        ((1, 17, 20), (3, 17, 20), (5, 17, 20)),  # Tue, Thu, Sat evenings
    ),
)

STAFF: tuple[Account, ...] = (
    Account("seed-receptionist", f"reception@{EMAIL_DOMAIN}", Role.RECEPTIONIST, "Nadia Hussain"),
    Account("seed-admin", f"admin@{EMAIL_DOMAIN}", Role.ADMIN, "Clinic Admin"),
)


def doctor_account(doctor: DoctorSeed) -> Account:
    return Account(f"seed-{doctor.key}", doctor.email, Role.DOCTOR, doctor.name)


@dataclass(frozen=True)
class PatientSeed:
    number: int
    name: str
    gender: Gender
    age: int
    phone: str
    walk_in: bool
    cnic: str | None

    @property
    def account(self) -> Account | None:
        if self.walk_in:
            return None
        return Account(f"seed-patient-{self.number:02d}", f"patient{self.number:02d}@{EMAIL_DOMAIN}", Role.PATIENT, self.name)


# Faker's Pakistani locale (en_PK) has male first names only, and its family names
# are mostly first names. These lists fill the gaps.
_FEMALE_FIRST_NAMES = [
    "Ayesha", "Fatima", "Zainab", "Maryam", "Hira", "Sana", "Amna", "Mahnoor", "Iqra", "Rabia",
    "Sadia", "Nimra", "Kiran", "Saima", "Bushra", "Farah", "Uzma", "Shazia", "Mehwish", "Areeba",
    "Noor", "Laiba", "Anum", "Samina", "Nazia", "Rukhsana", "Zara", "Hafsa", "Javeria", "Sumaira",
]
_FAMILY_NAMES = [
    "Khan", "Ahmed", "Malik", "Butt", "Qureshi", "Siddiqui", "Sheikh", "Chaudhry", "Raza", "Iqbal",
    "Hussain", "Abbasi", "Mirza", "Awan", "Javed", "Aslam", "Hashmi", "Baig", "Rana", "Zafar",
    "Shah", "Bhatti", "Akhtar", "Rehman", "Farooq", "Anwar", "Nawaz", "Saleem", "Ansari", "Jamil",
]


def _faker() -> Faker:
    fake = Faker("en_PK")
    fake.seed_instance(RANDOM_SEED)
    return fake


def plan_patients() -> list[PatientSeed]:
    """The same ~40 Patients every run: a quarter children, the last few Walk-ins."""
    fake = _faker()
    rng = random.Random(RANDOM_SEED)
    patients: list[PatientSeed] = []
    names: set[str] = set()
    for number in range(1, PATIENT_COUNT + 1):
        gender = Gender.FEMALE if number % 2 else Gender.MALE
        while True:
            first = fake.random_element(_FEMALE_FIRST_NAMES) if gender == Gender.FEMALE else fake.first_name_male()
            name = f"{first} {fake.random_element(_FAMILY_NAMES)}"
            if name not in names:
                names.add(name)
                break
        age = rng.randint(1, 13) if number % 4 == 0 else rng.randint(18, 78)
        # Pakistani mobile, stored the way normalize_phone stores it: 03XXXXXXXXX
        phone = f"03{rng.randint(0, 49):02d}{rng.randint(0, 9_999_999):07d}"
        walk_in = number > PATIENT_COUNT - WALK_IN_COUNT
        cnic = f"42101-{rng.randint(0, 9_999_999):07d}-{rng.randint(1, 9)}" if walk_in and age >= 18 else None
        patients.append(PatientSeed(number, name, gender, age, phone, walk_in, cnic))
    return patients


def seeded_accounts() -> list[Account]:
    """Every seeded sign-in, Staff first."""
    accounts = [*STAFF, *(doctor_account(d) for d in DOCTORS)]
    accounts += [p.account for p in plan_patients() if p.account is not None]
    return accounts


# --- Visit Notes ---------------------------------------------------------------

# (subjective, objective, assessment, plan) per specialty
_NOTES: dict[str, list[tuple[str, str, str, str]]] = {
    "General Physician": [
        ("Fever and sore throat for 3 days.", "Temp 38.2 C, throat red, no rash.", "Viral pharyngitis.",
         "Paracetamol for fever, warm fluids, rest. Return if fever lasts beyond 5 days."),
        ("Cough and runny nose for a week.", "Chest clear, SpO2 98%.", "Upper respiratory tract infection.",
         "Steam inhalation, fluids. No antibiotics needed."),
        ("Loose stools since yesterday.", "Mild dehydration, abdomen soft.", "Acute gastroenteritis.",
         "ORS after each loose stool, light diet. Return if blood in stool."),
        ("Headache in the evenings for 2 weeks.", "BP 150/95, neuro exam normal.", "Raised blood pressure.",
         "Cut down salt, home BP readings for 2 weeks, follow-up visit."),
        ("Burning on urination for 2 days.", "Afebrile, mild suprapubic tenderness.", "Likely urinary tract infection.",
         "Urine test, plenty of water, antibiotic course as prescribed."),
    ],
    "Paediatrician": [
        ("Fever and ear pain for 2 days.", "Temp 38.5 C, right eardrum red.", "Acute otitis media.",
         "Paracetamol by weight, antibiotic course, review in 3 days."),
        ("Routine growth check.", "Weight and height on the 50th centile.", "Healthy child.",
         "Vaccinations up to date. Next check in 6 months."),
        ("Cough at night for 10 days.", "Mild wheeze, no distress.", "Reactive airway episode.",
         "Inhaler with spacer, avoid smoke exposure, review in a week."),
        ("Diarrhoea for 2 days, eating less.", "Alert, moist mouth, no dehydration.", "Acute gastroenteritis.",
         "ORS and zinc for 10 days, keep feeding."),
    ],
    "Gynaecologist": [
        ("Routine antenatal visit, 20 weeks.", "BP 110/70, fundal height matches dates.", "Normal pregnancy.",
         "Iron and folic acid, anomaly scan booked, next visit in 4 weeks."),
        ("Irregular periods for 4 months.", "BMI 29, no acne.", "Irregular cycles, PCOS to rule out.",
         "Ultrasound and hormone tests, diet and exercise advice."),
        ("Lower abdominal pain during periods.", "Abdomen soft, no masses.", "Primary dysmenorrhoea.",
         "Pain relief from day one of period, review if not better."),
        ("Postnatal check, 6 weeks.", "Wound healed, BP normal.", "Normal postnatal recovery.",
         "Family planning discussed, continue iron for one month."),
    ],
    "Diabetologist": [
        ("Follow-up for type 2 diabetes.", "Fasting sugar 160, HbA1c 8.1%.", "Type 2 diabetes, not at target.",
         "Increase metformin dose, diet plan, HbA1c again in 3 months."),
        ("Tingling in both feet.", "Reduced vibration sense in toes.", "Early diabetic neuropathy.",
         "Daily foot checks, proper footwear, sugar control, review in 6 weeks."),
        ("Recently diagnosed diabetes, first visit.", "Random sugar 245, BMI 31.", "New type 2 diabetes.",
         "Start metformin, education on diet and home sugar checks."),
        ("Sugar readings low in the mornings.", "Fasting readings 60 to 70 in diary.", "Hypoglycaemia on current dose.",
         "Reduce evening dose, carry glucose, review diary in 2 weeks."),
    ],
}


def _eligible(patient: Patient, specialty: str) -> bool:
    age = patient.age or 0
    if specialty == "Paediatrician":
        return age < 14
    if specialty == "Gynaecologist":
        return patient.gender == Gender.FEMALE and age >= 18
    if specialty == "Diabetologist":
        return age >= 30
    return age >= 14  # General Physician; children go to the Paediatrician


# --- Seeding -----------------------------------------------------------------


@dataclass
class SeedResult:
    accounts: list[Account]
    people_added: int
    appointments_added: int
    history_skipped: bool


def seed(session: Session, accounts: AccountService, passwords: DemoPasswords, clock: ClinicClock) -> SeedResult:
    """Make sure every seeded account exists, then add what the database is missing.
    Commits once at the end; the caller's session is left clean."""
    planned = seeded_accounts()
    for account in planned:  # before the database, so a Firebase failure changes nothing here
        accounts.ensure(account, passwords.for_role(account.role))

    try:
        users = UserRepository(session)
        added = 0
        for account in STAFF:
            if users.get_by_firebase_uid(account.uid) is None:
                users.add(User(firebase_uid=account.uid, role=account.role, name=account.name, email=account.email))
                added += 1
        _fill_staff_details(session, [*STAFF, *(doctor_account(d) for d in DOCTORS)])
        added += _add_doctors(session)
        added += _add_patients(session)

        appointments_added = 0
        has_history = session.scalar(select(func.count(Appointment.id))) > 0
        if not has_history:
            appointments_added = _add_history(session, clock)
        ActivityLog(session).record(
            None, None, "seed_demo_data", f"people_added={added}|appointments_added={appointments_added}"
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return SeedResult(planned, added, appointments_added, history_skipped=has_history)


def _fill_staff_details(session: Session, staff: list[Account]) -> None:
    """Give seeded Staff made before MA-12 their name and email (shown on the Staff list)."""
    users = UserRepository(session)
    for account in staff:
        user = users.get_by_firebase_uid(account.uid)
        if user is not None:
            user.name = user.name or account.name
            user.email = user.email or account.email


def _add_doctors(session: Session) -> int:
    users = UserRepository(session)
    added = 0
    for seed_doctor in DOCTORS:
        account = doctor_account(seed_doctor)
        if users.get_by_firebase_uid(account.uid) is not None:
            continue
        doctor = Doctor(
            name=seed_doctor.name,
            specialty=seed_doctor.specialty,
            user=User(firebase_uid=account.uid, role=Role.DOCTOR, name=account.name, email=account.email),
        )
        for weekday, start, end in seed_doctor.schedule:
            doctor.weekly_schedule.append(WeeklyScheduleEntry(weekday=weekday, start_time=time(start), end_time=time(end)))
        session.add(doctor)
        added += 1
    session.flush()
    return added


def _add_patients(session: Session) -> int:
    users = UserRepository(session)
    added = 0
    for seed_patient in plan_patients():
        account = seed_patient.account
        if account is not None:
            if users.get_by_firebase_uid(account.uid) is not None:
                continue
            user = User(firebase_uid=account.uid, role=Role.PATIENT)
        else:
            exists = session.scalar(
                # By phone: it comes from Python's own seeded random, so a Faker upgrade
                # that changes the names cannot make a second copy.
                select(Patient.id).where(Patient.is_walk_in.is_(True), Patient.phone == seed_patient.phone)
            )
            if exists is not None:
                continue
            user = None
        session.add(
            Patient(
                name=seed_patient.name,
                phone=seed_patient.phone,
                age=seed_patient.age,
                gender=seed_patient.gender,
                cnic=seed_patient.cnic,
                email=account.email if account else None,
                is_walk_in=seed_patient.walk_in,
                user=user,
            )
        )
        added += 1
    session.flush()
    return added


def _fill_rate(day: date, today: date) -> float:
    """Share of Slots taken: steady in the past, thinning out further ahead."""
    if day < today:
        return 0.3
    return max(0.08, 0.35 - 0.02 * (day - today).days)


def _add_history(session: Session, clock: ClinicClock) -> int:
    """About two weeks of past Appointments and upcoming Booked ones, inside every booking rule:
    each in its Doctor's Weekly Schedule, one per Doctor per Slot, one per Patient per
    Doctor per day, and no Patient in two places at once. Upcoming ones stay in the 14-day window."""
    rng = random.Random(RANDOM_SEED)
    now = clock.now()
    today = now.date()
    doctors: Sequence[Doctor] = session.scalars(select(Doctor).order_by(Doctor.id)).all()
    patients: Sequence[Patient] = session.scalars(select(Patient).order_by(Patient.id)).all()

    patient_busy: set[tuple[int, datetime]] = set()
    patient_doctor_days: set[tuple[int, int, date]] = set()
    added = 0
    for offset in range(-HISTORY_DAYS, BOOKING_WINDOW_DAYS + 1):
        day = today + timedelta(days=offset)
        for doctor in doctors:
            eligible = [p for p in patients if _eligible(p, doctor.specialty)]
            # A Doctor with fewer possible Patients sees fewer, so no one visits every few days.
            load = min(1.0, len(eligible) / 25)
            for slot_start in sorted(scheduled_slot_starts(doctor.weekly_schedule, day)):
                if rng.random() >= _fill_rate(day, today) * load:
                    continue
                free = [
                    p for p in eligible
                    if (p.id, slot_start) not in patient_busy and (p.id, doctor.id, day) not in patient_doctor_days
                ]
                if not free:
                    continue
                patient = rng.choice(free)
                patient_busy.add((patient.id, slot_start))
                patient_doctor_days.add((patient.id, doctor.id, day))
                session.add(_appointment(rng, clock, doctor, patient, slot_start, past=slot_start <= now))
                added += 1
    session.flush()
    return added


def _appointment(
    rng: random.Random, clock: ClinicClock, doctor: Doctor, patient: Patient, slot_start: datetime, *, past: bool
) -> Appointment:
    booked_at = clock.to_utc(slot_start - timedelta(days=rng.randint(1, 6), hours=rng.randint(0, 8)))
    # Upcoming ones were booked in the last few days, never "in the future".
    booked_at = min(booked_at, clock.utc_now() - timedelta(hours=rng.randint(1, 72)))
    appointment = Appointment(doctor=doctor, patient=patient, slot_start=slot_start, created_at=booked_at)
    roll = rng.random()
    if not past:
        if roll < 0.05:
            appointment.status, appointment.cancelled_by = AppointmentStatus.CANCELLED, CancelledBy.PATIENT
        appointment.updated_at = booked_at
        return appointment

    if roll < 0.8:
        appointment.status = AppointmentStatus.COMPLETED
        approved_at = clock.to_utc(slot_start + timedelta(minutes=20))
        subjective, objective, assessment, plan = rng.choice(_NOTES[doctor.specialty])
        appointment.visit_note = VisitNote(
            subjective=subjective,
            objective=objective,
            assessment=assessment,
            plan=plan,
            approved_by=doctor,
            approved_at=approved_at,
        )
        appointment.updated_at = approved_at
    elif roll < 0.9:
        appointment.status = AppointmentStatus.NO_SHOW
        appointment.updated_at = clock.to_utc(slot_start + timedelta(hours=1))
    else:
        appointment.status = AppointmentStatus.CANCELLED
        appointment.cancelled_by = CancelledBy.CLINIC if rng.random() < 0.3 else CancelledBy.PATIENT
        appointment.updated_at = clock.to_utc(slot_start - timedelta(hours=rng.randint(2, 20)))
    return appointment
