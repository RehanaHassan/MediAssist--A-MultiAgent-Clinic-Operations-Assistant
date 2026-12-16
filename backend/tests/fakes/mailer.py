from dataclasses import dataclass, field


@dataclass
class SentEmail:
    to: str
    subject: str
    body: str


@dataclass
class FakeMailer:
    """Captures emails instead of sending them through Gmail (implements mediassist.notifications.Mailer)."""

    sent: list[SentEmail] = field(default_factory=list)
    fail_next: int = 0  # make the next N sends fail, to test retries

    def send(self, to: str, subject: str, body: str) -> None:
        if self.fail_next:
            self.fail_next -= 1
            raise ConnectionError("fake mailer failure")
        self.sent.append(SentEmail(to=to, subject=subject, body=body))
