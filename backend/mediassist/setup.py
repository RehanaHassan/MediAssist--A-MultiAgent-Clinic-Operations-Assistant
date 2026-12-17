"""Set up a ready-to-demo Clinic: `python -m mediassist.setup [--reset]`.

Creates the seeded Firebase accounts through the Admin SDK and the matching data in
SQLite (see mediassist.seed). Safe to run again. `--reset` wipes the database
first. Passwords come from `.env` and are never printed.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from mediassist.clock import ClinicClock
from mediassist.config import Settings, get_settings
from mediassist.db import build_engine, build_session_factory, init_db
from mediassist.models import Base, Role
from mediassist.seed import Account, AccountService, DemoPasswords, SeedResult, SetupError, seed


class FirebaseAccounts:
    """Seeded sign-ins in Firebase Authentication, keyed by a fixed UID."""

    def __init__(self, service_account_path: Path | None):
        if service_account_path is None or not service_account_path.is_file():
            raise SetupError(
                "Firebase is not configured: set FIREBASE_SERVICE_ACCOUNT_PATH in .env to the service-account JSON."
            )
        import firebase_admin
        from firebase_admin import credentials

        self._app = firebase_admin.initialize_app(
            credentials.Certificate(str(service_account_path)), name="mediassist-setup"
        )

    def ensure(self, account: Account, password: str) -> None:
        from firebase_admin import auth

        details = {"email": account.email, "password": password, "display_name": account.name, "email_verified": True}
        try:
            try:
                auth.get_user(account.uid, app=self._app)
            except auth.UserNotFoundError:
                auth.create_user(uid=account.uid, **details, app=self._app)
            else:
                auth.update_user(account.uid, **details, disabled=False, app=self._app)
        except auth.EmailAlreadyExistsError:
            raise SetupError(
                f"{account.email} already belongs to another Firebase account. "
                "Delete that account in the Firebase console, then run setup again."
            ) from None


_ROLE_ORDER = {Role.ADMIN: 0, Role.RECEPTIONIST: 1, Role.DOCTOR: 2, Role.PATIENT: 3}


def run(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    accounts: AccountService | None = None,
    clock: ClinicClock | None = None,
) -> SeedResult:
    """The command, with its outside services replaceable (tests pass fakes)."""
    parser = argparse.ArgumentParser(prog="python -m mediassist.setup", description="Set up a ready-to-demo Clinic.")
    parser.add_argument("--reset", action="store_true", help="wipe the database and seed it again")
    args = parser.parse_args(argv)

    settings = settings or get_settings()
    passwords = DemoPasswords.from_settings(settings)  # checked before anything changes
    accounts = accounts or FirebaseAccounts(settings.firebase_service_account_path)
    clock = clock or ClinicClock(settings.clinic_timezone)

    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = build_engine(settings.database_url)
    try:
        if args.reset:
            Base.metadata.drop_all(engine)
            print(f"Wiped {settings.database_path}")
        init_db(engine)
        with build_session_factory(engine)() as session:
            result = seed(session, accounts, passwords, clock)
    finally:
        engine.dispose()

    print(f"Accounts ready: {len(result.accounts)}. People added: {result.people_added}.")
    if result.history_skipped:
        print("History kept: the Clinic already has Appointments (use --reset to start over).")
    else:
        print(f"Appointments added: {result.appointments_added}.")
    print("\nDemo accounts (passwords are in .env):")
    for account in sorted(result.accounts, key=lambda a: (_ROLE_ORDER[a.role], a.email)):
        print(f"  {account.role.value:<12} {account.email:<32} {account.name}")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    try:
        run(argv)
    except SetupError as exc:
        print(f"Setup stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
