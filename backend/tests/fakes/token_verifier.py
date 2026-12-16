from dataclasses import dataclass, field

from mediassist.auth import InvalidTokenError, VerifiedToken


@dataclass
class FakeTokenVerifier:
    """Stands in for Firebase token verification (implements mediassist.auth.TokenVerifier).

    A test picks any identity, seeded or not, and gets a token for it:

        token = token_verifier.issue(user.firebase_uid)
        client.get("/me", headers={"Authorization": f"Bearer {token}"})
    """

    tokens: dict[str, VerifiedToken] = field(default_factory=dict)

    def issue(self, firebase_uid: str, *, email: str | None = None, name: str | None = None) -> str:
        token = f"test-token-{firebase_uid}"
        self.tokens[token] = VerifiedToken(firebase_uid=firebase_uid, email=email, name=name)
        return token

    def headers(self, firebase_uid: str, **claims: str | None) -> dict[str, str]:
        """Authorization header for `firebase_uid`, ready to pass to the test client."""
        return {"Authorization": f"Bearer {self.issue(firebase_uid, **claims)}"}

    def verify(self, token: str) -> VerifiedToken:
        try:
            return self.tokens[token]
        except KeyError:
            raise InvalidTokenError("unknown test token") from None
