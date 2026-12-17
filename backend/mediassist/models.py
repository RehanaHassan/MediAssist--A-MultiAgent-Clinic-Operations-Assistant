"""SQLAlchemy models for every entity in the spec (§ Data). Names follow GLOSSARY.md."""

import enum
from datetime import date, datetime, time, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Time,
    TypeDecorator,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Stores aware datetimes as naive UTC; returns them aware (UTC). Rejects naive input."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=timezone.utc)


# --- Enums ------------------------------------------------------------------


class Role(str, enum.Enum):
    PATIENT = "Patient"
    RECEPTIONIST = "Receptionist"
    DOCTOR = "Doctor"
    ADMIN = "Admin"


class Gender(str, enum.Enum):
    MALE = "Male"
    FEMALE = "Female"
    OTHER = "Other"


class AppointmentStatus(str, enum.Enum):
    BOOKED = "Booked"
    CANCELLED = "Cancelled"
    COMPLETED = "Completed"
    NO_SHOW = "No-show"


class CancelledBy(str, enum.Enum):
    PATIENT = "Patient"
    CLINIC = "Clinic"


class NotificationEmailType(str, enum.Enum):
    BOOKED = "Booked"
    RESCHEDULED = "Rescheduled"
    CANCELLED = "Cancelled"
    REMINDER = "Reminder"


class EmailStatus(str, enum.Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


def _enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    """Store the enum's value, with a CHECK constraint so the database rejects anything else."""
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda members: [m.value for m in members],
        length=20,
    )


# --- Base -------------------------------------------------------------------


class Base(DeclarativeBase):
    pass


class _Timestamped:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)


# --- People -----------------------------------------------------------------


class User(Base):
    """A sign-in: one Firebase account with one Role."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    firebase_uid: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    role: Mapped[Role] = mapped_column(_enum(Role, "role"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Staff only (MA-12): shown on the Admin's Staff list. A Patient's name and email
    # live on their Patient record; a Doctor's name on the Doctor record.
    name: Mapped[str | None] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(254), index=True)

    patient: Mapped["Patient | None"] = relationship(back_populates="user")
    doctor: Mapped["Doctor | None"] = relationship(back_populates="user")


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(20))
    age: Mapped[int | None] = mapped_column(Integer)
    gender: Mapped[Gender | None] = mapped_column(_enum(Gender, "gender"))
    cnic: Mapped[str | None] = mapped_column(String(15))
    email: Mapped[str | None] = mapped_column(String(254))
    is_walk_in: Mapped[bool] = mapped_column(Boolean, default=False)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), unique=True)

    user: Mapped[User | None] = relationship(back_populates="patient")
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="patient")

    @property
    def profile_complete(self) -> bool:
        """Story 5: a Patient must give name, phone, age and gender before using the app."""
        return bool(self.name.strip() and self.phone and self.phone.strip()) and (
            self.age is not None and self.gender is not None
        )

    __table_args__ = (
        CheckConstraint("age IS NULL OR (age >= 0 AND age <= 130)", name="ck_patient_age"),
        # A Walk-in Patient has no sign-in of their own.
        CheckConstraint("NOT (is_walk_in AND user_id IS NOT NULL)", name="ck_patient_walk_in_no_user"),
    )


class Doctor(Base):
    __tablename__ = "doctors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    specialty: Mapped[str] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)

    user: Mapped[User] = relationship(back_populates="doctor")
    weekly_schedule: Mapped[list["WeeklyScheduleEntry"]] = relationship(
        back_populates="doctor",
        cascade="all, delete-orphan",
        order_by="(WeeklyScheduleEntry.weekday, WeeklyScheduleEntry.start_time)",
    )
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="doctor")


# --- Scheduling -------------------------------------------------------------


class WeeklyScheduleEntry(Base):
    """One block of a Doctor's Weekly Schedule. weekday: 0 = Monday ... 6 = Sunday."""

    __tablename__ = "weekly_schedule_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)

    doctor: Mapped[Doctor] = relationship(back_populates="weekly_schedule")

    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_schedule_weekday"),
        CheckConstraint("start_time < end_time", name="ck_schedule_start_before_end"),
    )


class Leave(Base):
    """Leave for one Doctor, or for every Doctor when doctor_id is NULL (clinic-wide holiday)."""

    __tablename__ = "leave"

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int | None] = mapped_column(ForeignKey("doctors.id"), index=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(200), default="")

    doctor: Mapped[Doctor | None] = relationship()

    @property
    def is_clinic_wide(self) -> bool:
        return self.doctor_id is None

    __table_args__ = (CheckConstraint("start_date <= end_date", name="ck_leave_dates"),)


class Appointment(_Timestamped, Base):
    """A Patient's reservation of one Slot. slot_start is clinic wall-clock time (naive)."""

    __tablename__ = "appointments"

    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"))
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    slot_start: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[AppointmentStatus] = mapped_column(
        _enum(AppointmentStatus, "appointment_status"), default=AppointmentStatus.BOOKED
    )
    cancelled_by: Mapped[CancelledBy | None] = mapped_column(_enum(CancelledBy, "cancelled_by"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now, onupdate=_utc_now)

    patient: Mapped[Patient] = relationship(back_populates="appointments")
    doctor: Mapped[Doctor] = relationship(back_populates="appointments")
    visit_note: Mapped["VisitNote | None"] = relationship(back_populates="appointment")

    @validates("slot_start")
    def _slot_start_is_wall_time(self, _key, value: datetime) -> datetime:
        if value.tzinfo is not None:
            raise ValueError("slot_start is clinic wall-clock time; convert with ClinicClock.to_clinic()")
        return value

    __table_args__ = (
        Index("ix_appointment_doctor_slot", "doctor_id", "slot_start"),
        # Serves "one Booked Appointment per Patient per Doctor per day" (a slot_start range per day).
        Index("ix_appointment_patient_doctor_date", "patient_id", "doctor_id", "slot_start"),
        # Safety net for "a Slot holds at most one Appointment": only one Booked per Doctor per Slot.
        Index(
            "uq_appointment_booked_slot",
            "doctor_id",
            "slot_start",
            unique=True,
            sqlite_where=text("status = 'Booked'"),
        ),
        CheckConstraint(
            "(status = 'Cancelled') = (cancelled_by IS NOT NULL)",
            name="ck_appointment_cancelled_by",
        ),
    )


# --- Clinical ---------------------------------------------------------------


class VisitNote(Base):
    """The Doctor-approved SOAP Draft for one Appointment."""

    __tablename__ = "visit_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id"), unique=True)
    subjective: Mapped[str] = mapped_column(Text, default="")
    objective: Mapped[str] = mapped_column(Text, default="")
    assessment: Mapped[str] = mapped_column(Text, default="")
    plan: Mapped[str] = mapped_column(Text, default="")
    approved_by_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    approved_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now)

    appointment: Mapped[Appointment] = relationship(back_populates="visit_note")
    approved_by: Mapped[Doctor] = relationship()


class ReferenceDocument(_Timestamped, Base):
    __tablename__ = "reference_documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str] = mapped_column(String(500))
    source_date: Mapped[date | None] = mapped_column(Date)
    file_path: Mapped[str] = mapped_column(String(500))


# --- Chat and oversight -----------------------------------------------------


class Conversation(_Timestamped, Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New conversation")

    owner: Mapped[User] = relationship()


class ActivityLogEntry(Base):
    """Who did what, when. user/role are NULL only for system actions (e.g. reminder scheduler)."""

    __tablename__ = "activity_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[Role | None] = mapped_column(_enum(Role, "activity_role"))
    action: Mapped[str] = mapped_column(String(80), index=True)
    args_summary: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[str] = mapped_column(Text, default="")
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, default=_utc_now, index=True)

    user: Mapped[User | None] = relationship()


class EmailOutboxEntry(_Timestamped, Base):
    """A Notification Email waiting to be sent (or already sent / failed)."""

    __tablename__ = "email_outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id"), index=True)
    type: Mapped[NotificationEmailType] = mapped_column(_enum(NotificationEmailType, "email_type"))
    status: Mapped[EmailStatus] = mapped_column(
        _enum(EmailStatus, "email_status"), default=EmailStatus.PENDING, index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)

    appointment: Mapped[Appointment] = relationship()
