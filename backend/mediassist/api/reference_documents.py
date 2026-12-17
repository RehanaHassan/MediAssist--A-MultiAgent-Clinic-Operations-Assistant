"""Reference Documents over REST, Admin only (story 59). The rules live in
mediassist.reference_documents.

- GET /reference-documents: every document, with its chunk count in the index
- POST /reference-documents (multipart: file, title, source_url, source_date): store,
  chunk and index it
- DELETE /reference-documents/{id}: remove it and all its chunks

Refusals come back as {"detail": "<code>", "message": "<plain English>"}.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, File, Form, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from mediassist.appointments import Caller
from mediassist.auth import require_role
from mediassist.db import get_session
from mediassist.models import ReferenceDocument, Role, User
from mediassist.reference_documents import (
    MAX_UPLOAD_BYTES,
    ReferenceDocumentError,
    ReferenceDocumentService,
    Upload,
)

router = APIRouter(prefix="/reference-documents", tags=["reference documents"])


def get_caller(user: User = Depends(require_role(Role.ADMIN))) -> Caller:
    return Caller.from_user(user)


def get_service(request: Request, session: Session = Depends(get_session)) -> ReferenceDocumentService:
    settings = request.app.state.settings
    return ReferenceDocumentService(session, request.app.state.reference_index, settings.reference_documents_path)


def register_error_handler(app: FastAPI) -> None:
    @app.exception_handler(ReferenceDocumentError)
    async def _error(_request: Request, error: ReferenceDocumentError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


class ReferenceDocumentOut(BaseModel):
    id: int
    title: str
    source_url: str
    source_date: date | None
    file_type: str  # pdf, md, markdown or txt
    chunks: int
    created_at: str

    @classmethod
    def of(cls, document: ReferenceDocument, chunks: int) -> "ReferenceDocumentOut":
        return cls(
            id=document.id,
            title=document.title,
            source_url=document.source_url,
            source_date=document.source_date,
            file_type=document.file_path.rpartition(".")[2],
            chunks=chunks,
            created_at=document.created_at.isoformat(),
        )


def _required(value: str, field: str, label: str, max_length: int) -> str:
    value = " ".join(value.split())
    if not value:
        raise ReferenceDocumentError(f"{field}_required", f"Enter the {label}.")
    if len(value) > max_length:
        raise ReferenceDocumentError(f"{field}_too_long", f"The {label} is longer than {max_length} characters.")
    return value


@router.get("", response_model=list[ReferenceDocumentOut])
def list_documents(
    _caller: Caller = Depends(get_caller), service: ReferenceDocumentService = Depends(get_service)
) -> list[ReferenceDocumentOut]:
    counts = service.index.chunk_counts()
    return [ReferenceDocumentOut.of(d, counts.get(d.id, 0)) for d in service.list()]


@router.post("", response_model=ReferenceDocumentOut, status_code=201)
async def upload_document(
    file: Annotated[UploadFile, File(description="PDF, Markdown or text, at most 5 MB")],
    title: Annotated[str, Form()] = "",
    source_url: Annotated[str, Form()] = "",
    source_date: Annotated[date | None, Form()] = None,
    caller: Caller = Depends(get_caller),
    service: ReferenceDocumentService = Depends(get_service),
) -> ReferenceDocumentOut:
    title = _required(title, "title", "title", 200)
    source_url = _required(source_url, "source_url", "source URL", 500)
    if not source_url.startswith(("http://", "https://")):
        raise ReferenceDocumentError("source_url_invalid", "The source URL must start with http:// or https://.")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    document, chunks = service.upload(
        caller, Upload(title, source_url, source_date, file.filename or "", data)
    )
    return ReferenceDocumentOut.of(document, chunks)


@router.delete("/{document_id}", status_code=204)
def remove_document(
    document_id: int, caller: Caller = Depends(get_caller), service: ReferenceDocumentService = Depends(get_service)
) -> Response:
    service.remove(caller, document_id)
    return Response(status_code=204)
