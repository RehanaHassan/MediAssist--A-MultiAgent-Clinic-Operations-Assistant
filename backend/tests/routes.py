"""The app's API routes, for access tests that must cover every endpoint (now and later).

Read from the OpenAPI schema: FastAPI wraps included routers, so `app.routes` does not
list their endpoints directly."""

from fastapi import FastAPI

_METHODS = {"get", "post", "put", "patch", "delete"}


def api_routes(app: FastAPI) -> list[tuple[str, str]]:
    """(METHOD, path template) for every API endpoint, e.g. ("POST", "/appointments/{appointment_id}/cancel")."""
    return [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
        if method in _METHODS
    ]


def is_visit_note_route(path: str) -> bool:
    return "visit-note" in path or path.endswith("/history")
