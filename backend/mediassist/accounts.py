"""Sign-in accounts in Firebase Authentication, created through the Admin SDK (ADR 0003).

Used by the setup script (MA-04: the seeded accounts) and by the Admin's Staff
screens (MA-12: new Receptionists and Doctors with an initial password, and
deactivation). Tests replace it with tests.fakes.FakeAccounts.
"""

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mediassist.models import Role


@dataclass(frozen=True)
class Account:
    """A sign-in. Never carries a password."""

    uid: str
    email: str
    role: Role
    name: str


class AccountError(Exception):
    code = "account_error"
    status = 400
    message = "The sign-in account could not be changed."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class AccountsUnavailable(AccountError):
    code, status, message = (
        "accounts_unavailable",
        503,
        "Sign-in accounts cannot be created: set FIREBASE_SERVICE_ACCOUNT_PATH in .env to the service-account JSON.",
    )


class EmailTaken(AccountError):
    code, status, message = "email_taken", 409, "That email already has a sign-in account."


class AccountRejected(AccountError):
    code, status, message = "account_rejected", 422, "Firebase refused that email or password."


class AccountService(Protocol):
    def ensure(self, account: Account, password: str) -> None:
        """Create the sign-in with this fixed UID, or bring its email, name and password up to date."""
        ...

    def create(self, email: str, password: str, name: str) -> str:
        """Create a new sign-in and return its UID. Raises EmailTaken / AccountRejected."""
        ...

    def disable(self, uid: str) -> None:
        """Stop the sign-in from signing in again. A missing account is ignored."""
        ...

    def delete(self, uid: str) -> None:
        """Remove a sign-in (undoes `create` when saving the Staff member fails)."""
        ...


class FirebaseAccounts:
    """AccountService on Firebase Authentication. Initialised on first use, so the
    backend still starts (and the rest of the API works) before Firebase is configured."""

    def __init__(self, service_account_path: Path | None, *, app_name: str = "mediassist-accounts"):
        self._path = service_account_path
        self._app_name = f"{app_name}-{id(self)}"
        self._app = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return self._path is not None and self._path.is_file()

    def _firebase(self):
        if self._app is None:
            with self._lock:
                if self._app is None:
                    if not self.configured:
                        raise AccountsUnavailable()
                    import firebase_admin
                    from firebase_admin import credentials

                    self._app = firebase_admin.initialize_app(
                        credentials.Certificate(str(self._path)), name=self._app_name
                    )
        return self._app

    def ensure(self, account: Account, password: str) -> None:
        from firebase_admin import auth

        app = self._firebase()
        details = {"email": account.email, "password": password, "display_name": account.name, "email_verified": True}
        try:
            try:
                auth.get_user(account.uid, app=app)
            except auth.UserNotFoundError:
                auth.create_user(uid=account.uid, **details, app=app)
            else:
                auth.update_user(account.uid, **details, disabled=False, app=app)
        except auth.EmailAlreadyExistsError:
            raise EmailTaken(
                f"{account.email} already belongs to another Firebase account. "
                "Delete that account in the Firebase console, then try again."
            ) from None

    def create(self, email: str, password: str, name: str) -> str:
        from firebase_admin import auth

        app = self._firebase()
        try:
            user = auth.create_user(email=email, password=password, display_name=name, email_verified=True, app=app)
        except auth.EmailAlreadyExistsError:
            raise EmailTaken() from None
        except ValueError as exc:
            raise AccountRejected(f"Firebase refused it: {exc}") from None
        return user.uid

    def disable(self, uid: str) -> None:
        from firebase_admin import auth

        app = self._firebase()
        try:
            auth.update_user(uid, disabled=True, app=app)
            auth.revoke_refresh_tokens(uid, app=app)
        except auth.UserNotFoundError:
            pass

    def delete(self, uid: str) -> None:
        from firebase_admin import auth

        try:
            auth.delete_user(uid, app=self._firebase())
        except auth.UserNotFoundError:
            pass
