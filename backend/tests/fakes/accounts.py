from dataclasses import dataclass, field
from itertools import count

from mediassist.accounts import Account, AccountRejected, EmailTaken


@dataclass
class FakeAccounts:
    """Stands in for Firebase Authentication (implements mediassist.accounts.AccountService).

    Keeps the latest password per UID so tests can check which password each account got."""

    passwords: dict[str, str] = field(default_factory=dict)
    accounts: dict[str, Account] = field(default_factory=dict)
    emails: dict[str, str] = field(default_factory=dict)  # uid -> email, for every account
    disabled: set[str] = field(default_factory=set)
    deleted: set[str] = field(default_factory=set)
    calls: int = 0
    fail_next_create: Exception | None = None
    _ids: count = field(default_factory=lambda: count(1))

    def ensure(self, account: Account, password: str) -> None:
        self.calls += 1
        self.accounts[account.uid] = account
        self.passwords[account.uid] = password
        self.emails[account.uid] = account.email

    def create(self, email: str, password: str, name: str) -> str:
        if self.fail_next_create is not None:
            error, self.fail_next_create = self.fail_next_create, None
            raise error
        if email.lower() in {e.lower() for uid, e in self.emails.items() if uid not in self.deleted}:
            raise EmailTaken()
        if len(password) < 6:
            raise AccountRejected("Firebase refused it: password too short")
        uid = f"firebase-{next(self._ids)}"
        self.emails[uid] = email
        self.passwords[uid] = password
        return uid

    def disable(self, uid: str) -> None:
        self.disabled.add(uid)

    def delete(self, uid: str) -> None:
        self.deleted.add(uid)
