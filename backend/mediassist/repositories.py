"""Repositories: the only code that queries the database.

REST endpoints and MCP tools both go through these (via the services built on top
of them in later tickets), so queries live in one place. Repositories never commit;
the caller owns the transaction (`session.commit()`), so one business action can
span several repositories atomically.
"""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Generic, TypeVar

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mediassist.models import (
    ActivityLogEntry,
    Appointment,
    AppointmentStatus,
    Base,
    CancelledBy,
    Conversation,
    Doctor,
    EmailOutboxEntry,
    EmailStatus,
    Leave,
    NotificationEmailType,
    Patient,
    ReferenceDocument,
    Role,
    User,
    VisitNote,
    WeeklyScheduleEntry,
)

M = TypeVar("M", bound=Base)


class Repository(Generic[M]):
    model: type[M]

    def __init__(self, session: Session):
        self.session = session

    def add(self, entity: M) -> M:
        self.session.add(entity)
        self.session.flush()  # assigns the id and surfaces constraint errors now
        return entity

    def get(self, entity_id: int) -> M | None:
        return self.session.get(self.model, entity_id)

    def list(self) -> Sequence[M]:
        return self.session.scalars(select(self.model).order_by(self.model.id)).all()

    def delete(self, entity: M) -> None:
        self.session.delete(entity)
        self.session.flush()


class UserRepository(Repository[User]):
    model = User

    def get_by_firebase_uid(self, firebase_uid: str) -> User | None:
        return self.session.scalar(select(User).where(User.firebase_uid == firebase_uid))


class PatientRepository(Repository[Patient]):
    model = Patient

    def get_by_user_id(self, user_id: int) -> Patient | None:
        return self.session.scalar(select(Patient).where(Patient.user_id == user_id))


class DoctorRepository(Repository[Doctor]):
    model = Doctor

    def get_by_user_id(self, user_id: int) -> Doctor | None:
        return self.session.scalar(select(Doctor).where(Doctor.user_id == user_id))

    def list_active(self) -> Sequence[Doctor]:
        return self.session.scalars(select(Doctor).where(Doctor.active).order_by(Doctor.id)).all()


class WeeklyScheduleRepository(Repository[WeeklyScheduleEntry]):
    model = WeeklyScheduleEntry

    def for_doctor(self, doctor_id: int) -> Sequence[WeeklyScheduleEntry]:
        return self.session.scalars(
            select(WeeklyScheduleEntry)
            .where(WeeklyScheduleEntry.doctor_id == doctor_id)
            .order_by(WeeklyScheduleEntry.weekday, WeeklyScheduleEntry.start_time)
        ).all()


class LeaveRepository(Repository[Leave]):
    model = Leave

    def overlapping(self, doctor_id: int, start: date, end: date) -> Sequence[Leave]:
        """Leave affecting this Doctor (their own or clinic-wide) that overlaps [start, end]."""
        return self.session.scalars(
            select(Leave)
            .where(or_(Leave.doctor_id == doctor_id, Leave.doctor_id.is_(None)))
            .where(Leave.start_date <= end, Leave.end_date >= start)
            .order_by(Leave.start_date)
        ).all()


class AppointmentRepository(Repository[Appointment]):
    model = Appointment

    def for_doctor_between(
        self,
        doctor_id: int,
        start: datetime,
        end: datetime,
        statuses: Sequence[AppointmentStatus] | None = None,
    ) -> Sequence[Appointment]:
        """Appointments with slot_start in [start, end), clinic wall-clock time."""
        query = select(Appointment).where(
            Appointment.doctor_id == doctor_id,
            Appointment.slot_start >= start,
            Appointment.slot_start < end,
        )
        if statuses:
            query = query.where(Appointment.status.in_(statuses))
        return self.session.scalars(query.order_by(Appointment.slot_start)).all()

    def for_patient(self, patient_id: int) -> Sequence[Appointment]:
        return self.session.scalars(
            select(Appointment).where(Appointment.patient_id == patient_id).order_by(Appointment.slot_start)
        ).all()

    def for_patient_doctor_on(self, patient_id: int, doctor_id: int, day: date) -> Sequence[Appointment]:
        start = datetime.combine(day, datetime.min.time())
        return self.session.scalars(
            select(Appointment).where(
                Appointment.patient_id == patient_id,
                Appointment.doctor_id == doctor_id,
                Appointment.slot_start >= start,
                Appointment.slot_start < start + timedelta(days=1),
            )
        ).all()


    def booked_at(self, doctor_id: int, slot_start: datetime) -> Appointment | None:
        """The Booked Appointment holding this Doctor's Slot, if any."""
        return self.session.scalar(
            select(Appointment).where(
                Appointment.doctor_id == doctor_id,
                Appointment.slot_start == slot_start,
                Appointment.status == AppointmentStatus.BOOKED,
            )
        )

    def search(
        self,
        *,
        patient_id: int | None = None,
        doctor_id: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        status: AppointmentStatus | None = None,
        cancelled_by: CancelledBy | None = None,
    ) -> Sequence[Appointment]:
        """Appointments matching every given filter; slot_start in [start, end), in time order."""
        query = select(Appointment)
        if patient_id is not None:
            query = query.where(Appointment.patient_id == patient_id)
        if doctor_id is not None:
            query = query.where(Appointment.doctor_id == doctor_id)
        if start is not None:
            query = query.where(Appointment.slot_start >= start)
        if end is not None:
            query = query.where(Appointment.slot_start < end)
        if status is not None:
            query = query.where(Appointment.status == status)
        if cancelled_by is not None:
            query = query.where(Appointment.cancelled_by == cancelled_by)
        return self.session.scalars(query.order_by(Appointment.slot_start, Appointment.id)).all()


class VisitNoteRepository(Repository[VisitNote]):
    model = VisitNote

    def get_by_appointment(self, appointment_id: int) -> VisitNote | None:
        return self.session.scalar(select(VisitNote).where(VisitNote.appointment_id == appointment_id))


class ConversationRepository(Repository[Conversation]):
    model = Conversation

    def for_owner(self, owner_id: int) -> Sequence[Conversation]:
        return self.session.scalars(
            select(Conversation).where(Conversation.owner_id == owner_id).order_by(Conversation.created_at.desc(), Conversation.id.desc())
        ).all()


class ActivityLogRepository(Repository[ActivityLogEntry]):
    model = ActivityLogEntry

    def recent(self, limit: int = 100) -> Sequence[ActivityLogEntry]:
        return self.session.scalars(
            select(ActivityLogEntry).order_by(ActivityLogEntry.timestamp.desc(), ActivityLogEntry.id.desc()).limit(limit)
        ).all()

    def search(
        self,
        *,
        user_id: int | None = None,
        role: Role | None = None,
        action: str | None = None,
        result: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[Sequence[ActivityLogEntry], int]:
        """One page of entries, newest first, and the total matching.

        `result` matches the start of the result ("refused" matches "refused: slot_taken").
        `start`/`end` are aware UTC times; timestamp in [start, end).
        """
        query = select(ActivityLogEntry)
        if user_id is not None:
            query = query.where(ActivityLogEntry.user_id == user_id)
        if role is not None:
            query = query.where(ActivityLogEntry.role == role)
        if action:
            query = query.where(ActivityLogEntry.action == action)
        if result:
            query = query.where(ActivityLogEntry.result.startswith(result, autoescape=True))
        if start is not None:
            query = query.where(ActivityLogEntry.timestamp >= start)
        if end is not None:
            query = query.where(ActivityLogEntry.timestamp < end)
        total = self.session.scalar(select(func.count()).select_from(query.subquery())) or 0
        entries = self.session.scalars(
            query.order_by(ActivityLogEntry.timestamp.desc(), ActivityLogEntry.id.desc()).offset(offset).limit(limit)
        ).all()
        return entries, total

    def actions(self) -> list[str]:
        """Every action recorded so far, for the Admin screen's filter."""
        return list(self.session.scalars(select(ActivityLogEntry.action).distinct().order_by(ActivityLogEntry.action)))


class ReferenceDocumentRepository(Repository[ReferenceDocument]):
    model = ReferenceDocument


class EmailOutboxRepository(Repository[EmailOutboxEntry]):
    model = EmailOutboxEntry

    def pending(self) -> Sequence[EmailOutboxEntry]:
        return self.session.scalars(
            select(EmailOutboxEntry).where(EmailOutboxEntry.status == EmailStatus.PENDING).order_by(EmailOutboxEntry.id)
        ).all()

    def exists(self, appointment_id: int, type_: NotificationEmailType) -> bool:
        """Whether this Appointment ever had an email of this type queued (any status)."""
        return (
            self.session.scalar(
                select(EmailOutboxEntry.id)
                .where(EmailOutboxEntry.appointment_id == appointment_id, EmailOutboxEntry.type == type_)
                .limit(1)
            )
            is not None
        )
