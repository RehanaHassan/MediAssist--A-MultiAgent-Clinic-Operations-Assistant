"""Notification Emails (stories 19-21): Booked, Rescheduled, Cancelled and Reminder.

How an email travels:
1. `NotificationHook` (an AppointmentHook) adds an Email outbox entry inside the
   Appointment change's own transaction, so the entry exists exactly when the
   change does. Patients with no email (e.g. Walk-in Patients) are skipped.
2. `queue_reminders` adds one Reminder entry the day before each Booked
   Appointment, never two for the same Appointment.
3. `EmailWorker` sends pending entries through a `Mailer`: on failure it retries
   once, then marks the entry failed and logs it (log line + Activity Log). The
   Appointment change was committed long before, so a failed send never blocks or
   rolls it back.

The worker runs in a background thread while the backend runs (woken right after
each change, and every `email_poll_seconds` for reminders). Tests call
`run_once()` instead.

Emails contain the Doctor, date, time and Clinic contact only, never clinical content.
"""

import logging
import smtplib
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from typing import Protocol

from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from mediassist.activity_log import ActivityLog
from mediassist.appointments import AppointmentChange, RefusedChange
from mediassist.clock import ClinicClock
from mediassist.models import (
    Appointment,
    AppointmentStatus,
    CancelledBy,
    EmailOutboxEntry,
    EmailStatus,
    NotificationEmailType,
)
from mediassist.repositories import AppointmentRepository, EmailOutboxRepository

log = logging.getLogger("mediassist.notifications")

MAX_ATTEMPTS = 2  # the first send and one retry


# --- Mailer -----------------------------------------------------------------


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str) -> None:
        """Send one plain-text email, or raise."""
        ...


class MailerNotConfigured(Exception):
    pass


class GmailMailer:
    """Gmail SMTP with an App Password from a dedicated account (spec § Notifications)."""

    host, port, timeout = "smtp.gmail.com", 465, 20

    def __init__(self, address: str, app_password: str, sender_name: str):
        self.address = address
        self.app_password = app_password
        self.sender_name = sender_name

    def send(self, to: str, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = formataddr((self.sender_name, self.address))
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout) as smtp:
            smtp.login(self.address, self.app_password)
            smtp.send_message(message)


class UnconfiguredMailer:
    """Used when GMAIL_ADDRESS / GMAIL_APP_PASSWORD are not set: every send fails, so
    entries end up failed (and visible in the Activity Log) instead of silently lost."""

    def send(self, to: str, subject: str, body: str) -> None:
        raise MailerNotConfigured("set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env")


def build_mailer(address: str, app_password: str | None, sender_name: str) -> Mailer:
    if address and app_password:
        return GmailMailer(address, app_password, sender_name)
    return UnconfiguredMailer()


# --- Templates --------------------------------------------------------------


@dataclass(frozen=True)
class ClinicContact:
    name: str
    phone: str


def _when(slot_start: datetime) -> str:
    """e.g. "Monday 21 December 2026 at 9:15 AM" (clinic time)."""
    hour = slot_start.strftime("%I").lstrip("0")
    return f"{slot_start:%A} {slot_start.day} {slot_start:%B %Y} at {hour}:{slot_start:%M %p}"


def render(kind: NotificationEmailType, appointment: Appointment, clinic: ClinicContact) -> tuple[str, str]:
    """Subject and plain-text body. Uses only the Patient's name, the Doctor, the
    Slot time and the Clinic's contact details: never clinical content."""
    doctor = appointment.doctor
    when = _when(appointment.slot_start)
    with_doctor = f"{doctor.name} ({doctor.specialty})"

    if kind == NotificationEmailType.BOOKED:
        subject = f"Appointment booked: {doctor.name}, {when}"
        lines = [f"Your appointment with {with_doctor} is booked for {when}."]
    elif kind == NotificationEmailType.RESCHEDULED:
        subject = f"Appointment rescheduled: {doctor.name}, {when}"
        lines = [f"Your appointment with {with_doctor} has been moved to {when}."]
    elif kind == NotificationEmailType.CANCELLED:
        by = "the Clinic" if appointment.cancelled_by == CancelledBy.CLINIC else "you"
        subject = f"Appointment cancelled: {doctor.name}, {when}"
        lines = [f"Your appointment with {with_doctor} on {when} was cancelled by {by}."]
        if appointment.cancelled_by == CancelledBy.CLINIC:
            lines.append("We are sorry for the inconvenience. Please book another time in the app or call us.")
    else:
        subject = f"Reminder: appointment tomorrow with {doctor.name}"
        lines = [f"This is a reminder of your appointment with {with_doctor} tomorrow, {when}."]

    contact = f"{clinic.name}, {clinic.phone}" if clinic.phone else clinic.name
    body = "\n".join(
        [
            f"Dear {appointment.patient.name or 'Patient'},",
            "",
            *lines,
            "",
            "To change or cancel, use the MediAssist app or call the Clinic.",
            "",
            contact,
        ]
    )
    return subject, body + "\n"


# --- Queueing ---------------------------------------------------------------

_EMAIL_FOR_ACTION = {
    "book": NotificationEmailType.BOOKED,
    "reschedule": NotificationEmailType.RESCHEDULED,
    "cancel": NotificationEmailType.CANCELLED,
}


class NotificationHook:
    """An AppointmentHook: queues one email per book / reschedule / cancel."""

    def __init__(self, on_queued: Callable[[], None] | None = None):
        self.on_queued = on_queued

    def changed(self, session: Session, change: AppointmentChange) -> None:
        kind = _EMAIL_FOR_ACTION.get(change.action)
        if kind is None or not change.appointment.patient.email:
            return  # No-show / Completed send nothing; Patients without email are skipped
        EmailOutboxRepository(session).add(EmailOutboxEntry(appointment_id=change.appointment.id, type=kind))
        if self.on_queued is not None:
            # Wake the worker once the change (and so the entry) is committed.
            event.listen(session, "after_commit", lambda _s: self.on_queued(), once=True)

    def refused(self, session: Session, refusal: RefusedChange) -> None:
        pass


def queue_reminders(session: Session, today: date) -> int:
    """Queue a Reminder for every Booked Appointment tomorrow (clinic date) whose
    Patient has an email and that has never had one. Returns how many were queued."""
    tomorrow = datetime.combine(today + timedelta(days=1), datetime.min.time())
    appointments = AppointmentRepository(session).search(
        start=tomorrow, end=tomorrow + timedelta(days=1), status=AppointmentStatus.BOOKED
    )
    outbox = EmailOutboxRepository(session)
    queued = 0
    for appointment in appointments:
        if appointment.patient.email and not outbox.exists(appointment.id, NotificationEmailType.REMINDER):
            outbox.add(EmailOutboxEntry(appointment_id=appointment.id, type=NotificationEmailType.REMINDER))
            queued += 1
    return queued


# --- Sending ----------------------------------------------------------------


@dataclass
class SendResult:
    sent: int = 0
    failed: int = 0
    skipped: int = 0


class EmailWorker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        mailer: Mailer,
        clinic: ClinicContact,
        clock: Callable[[], ClinicClock],
        poll_seconds: float = 60,
    ):
        self.session_factory = session_factory
        self.mailer = mailer
        self.clinic = clinic
        self.clock = clock  # a callable, so a clock swapped on app.state is picked up
        self.poll_seconds = poll_seconds
        self._lock = threading.Lock()  # one run at a time
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # One pass ---------------------------------------------------------------

    def run_once(self) -> SendResult:
        """Queue today's reminders, then send everything pending."""
        with self._lock, self.session_factory() as session:
            if queue_reminders(session, self.clock().today()):
                session.commit()
            result = SendResult()
            for entry_id in [e.id for e in EmailOutboxRepository(session).pending()]:
                outcome = self._send(session, entry_id)
                setattr(result, outcome, getattr(result, outcome) + 1)
            return result

    def _send(self, session: Session, entry_id: int) -> str:
        entry = session.get(EmailOutboxEntry, entry_id)
        appointment = entry.appointment
        to = appointment.patient.email

        skip = None
        if not to:
            skip = "skipped: Patient has no email"
        elif entry.type == NotificationEmailType.REMINDER and appointment.status != AppointmentStatus.BOOKED:
            skip = "skipped: Appointment no longer Booked"
        if skip:
            entry.status, entry.last_error = EmailStatus.FAILED, skip
            session.commit()
            return "skipped"

        subject, body = render(entry.type, appointment, self.clinic)
        error: Exception | None = None
        while entry.attempts < MAX_ATTEMPTS:
            entry.attempts += 1
            try:
                self.mailer.send(to, subject, body)
            except Exception as exc:  # any mailer failure: retry once, then give up
                error = exc
                continue
            entry.status, entry.last_error = EmailStatus.SENT, None
            session.commit()
            log.info("email_sent", extra={"entry_id": entry.id, "type": entry.type.value, "attempts": entry.attempts})
            return "sent"

        entry.status = EmailStatus.FAILED
        entry.last_error = f"{type(error).__name__}: {error}"[:500]
        ActivityLog(session).record(
            None,
            None,
            "email_failed",
            {"email_id": entry.id, "appointment_id": appointment.id, "type": entry.type, "attempts": entry.attempts},
            f"failed: {type(error).__name__}",
        )
        session.commit()
        log.warning(
            "email_failed",
            extra={"entry_id": entry.id, "type": entry.type.value, "attempts": entry.attempts, "error": entry.last_error},
        )
        return "failed"

    # Background thread ------------------------------------------------------

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="email-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("email_worker_error")
            self._wake.wait(self.poll_seconds)
            self._wake.clear()


def emails_for(session: Session, appointment_id: int) -> list[EmailOutboxEntry]:
    """Every outbox entry for one Appointment, oldest first (for screens and tests)."""
    return list(
        session.scalars(
            select(EmailOutboxEntry).where(EmailOutboxEntry.appointment_id == appointment_id).order_by(EmailOutboxEntry.id)
        )
    )
