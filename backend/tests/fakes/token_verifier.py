from dataclasses import dataclass, field


@dataclass
class FakeTokenVerifier:
    """Stands in for Firebase token verification.

    Tests register a token -> Firebase UID mapping, then send
    `Authorization: Bearer <token>`. Wired into the app in MA-03.
    """

    tokens: dict[str, str] = field(default_factory=dict)

    def issue(self, firebase_uid: str) -> str:
        token = f"test-token-{firebase_uid}"
        self.tokens[token] = firebase_uid
        return token

    def verify(self, token: str) -> str:
        try:
            return self.tokens[token]
        except KeyError:
            raise ValueError("invalid token") from None
