"""Set up a ready-to-demo Clinic: `python -m mediassist.setup [--reset]`.

Creates the seeded Firebase accounts through the Admin SDK and the matching data in
SQLite (see mediassist.seed). Safe to run again. `--reset` wipes the database
first. Passwords come from `.env` and are never printed.
"""

import argparse
import sys
from collections.abc import Sequence

from mediassist.accounts import AccountError, AccountService, FirebaseAccounts
from mediassist.clock import ClinicClock
from mediassist.config import Settings, get_settings
from mediassist.db import build_engine, build_session_factory, init_db
from mediassist.models import Base, Role
from mediassist.seed import DemoPasswords, SeedResult, SetupError, seed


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
    if accounts is None:
        accounts = FirebaseAccounts(settings.firebase_service_account_path, app_name="mediassist-setup")
        if not accounts.configured:
            raise SetupError(
                "Firebase is not configured: set FIREBASE_SERVICE_ACCOUNT_PATH in .env to the service-account JSON."
            )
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
    except AccountError as exc:
        raise SetupError(exc.message) from None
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
