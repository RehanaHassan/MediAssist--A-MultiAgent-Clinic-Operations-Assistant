from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from mediassist import __version__
from mediassist.db import get_session

router = APIRouter(tags=["health"])


@router.get("/health")
def health(session: Session = Depends(get_session)) -> dict:
    session.execute(text("SELECT 1"))
    return {"status": "ok", "version": __version__, "database": "ok"}
