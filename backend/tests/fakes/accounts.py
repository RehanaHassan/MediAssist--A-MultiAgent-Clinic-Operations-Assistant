from dataclasses import dataclass, field

from mediassist.seed import Account


@dataclass
class FakeAccounts:
    """Stands in for Firebase account creation (implements mediassist.seed.AccountService).

    Keeps the latest password per UID so tests can check which password each Role got."""

    passwords: dict[str, str] = field(default_factory=dict)
    accounts: dict[str, Account] = field(default_factory=dict)
    calls: int = 0

    def ensure(self, account: Account, password: str) -> None:
        self.calls += 1
        self.accounts[account.uid] = account
        self.passwords[account.uid] = password
