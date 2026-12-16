"""Authentication (ADR 0003).

Firebase only proves *who* the caller is. Every request carries a Firebase ID token;
the backend verifies it, then looks up the caller's User (and so their Role) in our
own database. Nothing the client or the model says about identity or Role is trusted.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from mediassist.db import get_session
from mediassist.models import Role, User
from mediassist.repositories import UserRepository

log = logging.getLogger("mediassist.auth")

# Error details the frontend switches on.
NOT_REGISTERED = "not_registered"
INACTIVE = "inactive"
FORBIDDEN_ROLE = "forbidden_role"


# --- Token verification -----------------------------------------------------


@dataclass(frozen=True)
class VerifiedToken:
    """What a verified Firebase ID token tells us about the caller."""

    firebase_uid: str
    email: str | None = None
    name: str | None = None


class InvalidTokenError(Exception):
    """The token is missing, malformed, expired, revoked or signed by someone else."""


class AuthUnavailableError(Exception):
    """The server cannot verify tokens at all (e.g. Firebase is not configured)."""


class TokenVerifier(Protocol):
    def verify(self, token: str) -> VerifiedToken:
        """Return the caller's identity, or raise InvalidTokenError / AuthUnavailableError."""
        ...


class FirebaseTokenVerifier:
    """Verifies Firebase ID tokens with firebase-admin.

    The Firebase app is initialised on first use, so the backend still starts (and
    /health still works) before a service account is configured.
    """

    def __init__(self, service_account_path: Path | None):
        self._service_account_path = service_account_path
        self._app = None
        self._lock = threading.Lock()

    def _firebase_app(self):
        if self._app is not None:
            return self._app
        with self._lock:
            if self._app is None:
                path = self._service_account_path
                if path is None or not path.is_file():
                    raise AuthUnavailableError(
                        "Firebase is not configured: set FIREBASE_SERVICE_ACCOUNT_PATH to the service-account JSON"
                    )
                import firebase_admin
                from firebase_admin import credentials

                self._app = firebase_admin.initialize_app(
                    credentials.Certificate(str(path)), name=f"mediassist-{id(self)}"
                )
        return self._app

    def verify(self, token: str) -> VerifiedToken:
        from firebase_admin import auth as firebase_auth

        app = self._firebase_app()
        try:
            claims = firebase_auth.verify_id_token(token, app=app)
        except (ValueError, firebase_auth.InvalidIdTokenError) as exc:
            # ExpiredIdTokenError and RevokedIdTokenError subclass InvalidIdTokenError.
            raise InvalidTokenError(str(exc)) from exc
        except firebase_auth.CertificateFetchError as exc:
            raise AuthUnavailableError("could not fetch Firebase public keys") from exc
        return VerifiedToken(firebase_uid=claims["uid"], email=claims.get("email"), name=claims.get("name"))


# --- FastAPI dependencies ---------------------------------------------------

_bearer = HTTPBearer(auto_error=False)


def get_token_verifier(request: Request) -> TokenVerifier:
    return request.app.state.token_verifier


def verified_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    verifier: TokenVerifier = Depends(get_token_verifier),
) -> VerifiedToken:
    """The caller's verified Firebase identity. 401 without a valid Bearer token."""
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail="invalid_token", headers={"WWW-Authenticate": "Bearer"}
    )
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise unauthorized
    try:
        return verifier.verify(credentials.credentials)
    except InvalidTokenError:
        raise unauthorized from None
    except AuthUnavailableError as exc:
        log.error("auth_unavailable", extra={"reason": str(exc)})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="auth_unavailable") from None


def current_user(
    token: VerifiedToken = Depends(verified_token),
    session: Session = Depends(get_session),
) -> User:
    """The signed-in User, looked up by Firebase UID in our database.

    401: no valid token. 403 `not_registered`: valid Firebase account with no User yet
    (the client should call POST /auth/register). 403 `inactive`: deactivated User.
    """
    user = UserRepository(session).get_by_firebase_uid(token.firebase_uid)
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=NOT_REGISTERED)
    if not user.active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=INACTIVE)
    return user


def require_role(*roles: Role) -> Callable[..., User]:
    """Dependency factory: `user: User = Depends(require_role(Role.DOCTOR, Role.ADMIN))`."""
    if not roles:
        raise ValueError("require_role needs at least one Role")
    allowed = frozenset(roles)

    def dependency(user: User = Depends(current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_ROLE)
        return user

    return dependency
