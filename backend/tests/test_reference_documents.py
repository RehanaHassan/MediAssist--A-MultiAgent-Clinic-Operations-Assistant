"""MA-21: Reference Documents and the RAG index (story 59, ADR 0004).

The index is a real ChromaDB in the test's temporary folder; the embedding model is
FakeEmbedder (word hashing), so these tests run offline. The one test that needs the
real multilingual model runs only when it is already downloaded."""

from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from mediassist.appointments import Caller
from mediassist.models import ActivityLogEntry, AppointmentStatus, ReferenceDocument, Role, VisitNote
from mediassist.reference_documents import (
    EMBEDDING_MODEL,
    STARTER_DIR,
    E5Embedder,
    ReferenceDocumentError,
    ReferenceDocumentService,
    ReferenceIndex,
    chunk,
    clean,
    extract_text,
    split_front_matter,
    strip_markdown,
)
from tests.factories import make_appointment, make_doctor, make_patient, make_user

FAQ = b"""---
title: ignored here
---
# Clinic timings

The clinic opens at **nine in the morning** and closes at eight in the evening.
Bring your [CNIC](https://example.com/cnic) and old prescriptions.
"""

LEAFLET = (
    "Cetirizine is an antihistamine used for hay fever, itchy skin and hives. "
    "Common side effects are drowsiness and a dry mouth. Store at room temperature."
)


@pytest.fixture
def people(db_session):
    admin = make_user(db_session, Role.ADMIN)
    doctor = make_doctor(db_session)
    patient = make_patient(db_session)
    receptionist = make_user(db_session, Role.RECEPTIONIST)
    db_session.commit()
    return {"admin": admin, "doctor": doctor.user, "patient": patient.user, "receptionist": receptionist}


def as_(token_verifier, user):
    return token_verifier.headers(user.firebase_uid)


def upload(client, headers, *, name="faq.md", data=FAQ, title="Clinic FAQ", source_url="https://clinic.example/faq",
           source_date="2026-12-01"):
    form = {"title": title, "source_url": source_url}
    if source_date:
        form["source_date"] = source_date
    return client.post("/reference-documents", headers=headers, data=form, files={"file": (name, data)})


# --- Text pipeline --------------------------------------------------------------------


def test_chunks_overlap_and_cover_every_word():
    words = [f"w{i}" for i in range(350)]
    chunks = chunk(" ".join(words), size=160, overlap=40)
    assert [len(c.split()) for c in chunks] == [160, 160, 110]
    assert chunks[0].split()[-40:] == chunks[1].split()[:40]  # the overlap
    assert chunks[-1].split()[-1] == "w349"
    assert chunk("") == []
    assert chunk("one two", size=160, overlap=40) == ["one two"]


def test_chunk_refuses_an_overlap_as_big_as_the_chunk():
    with pytest.raises(ValueError):
        chunk("a b c", size=10, overlap=10)


def test_markdown_is_cleaned_to_plain_text():
    text = extract_text("faq.md", FAQ)
    assert text.startswith("Clinic timings")
    assert "nine in the morning" in text and "**" not in text
    assert "Bring your CNIC and old prescriptions." in text
    assert "title: ignored" not in text and "https://" not in text


def test_clean_joins_pdf_line_breaks_and_squeezes_space():
    assert clean("pre-\nparation  of the\r\n\n\n\nnext") == "preparation of the\n\nnext"


def test_front_matter_is_read():
    meta, body = split_front_matter(FAQ.decode())
    assert meta == {"title": "ignored here"}
    assert body.lstrip().startswith("# Clinic timings")
    assert strip_markdown("[a](b) ![c](d)") == "a c"


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("leaflet.docx", b"PK...", "unsupported_file_type"),
        ("empty.txt", b"  \n\n ", "no_text"),
        ("latin1.txt", "café".encode("latin-1"), "unreadable_file"),
        ("broken.pdf", b"not a pdf", "unreadable_file"),
    ],
)
def test_unusable_files_are_refused(name, data, code):
    with pytest.raises(ReferenceDocumentError) as refused:
        extract_text(name, data)
    assert refused.value.code == code


def _pdf(text: str) -> bytes:
    """A one-page PDF with `text` on it (no library writes text PDFs, so build it by hand)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return out


def test_pdf_text_is_extracted():
    assert extract_text("guide.pdf", _pdf("Fast for ten hours before a lipid profile.")) == (
        "Fast for ten hours before a lipid profile."
    )


# --- Acceptance: uploading makes a document retrievable; removing removes all its chunks ---


def test_an_uploaded_document_is_retrievable_with_its_metadata(app, client, token_verifier, people, db_session):
    response = upload(client, as_(token_verifier, people["admin"]), name="cetirizine.txt", data=LEAFLET.encode(),
                      title="Cetirizine leaflet", source_url="https://www.nhs.uk/medicines/cetirizine/")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Cetirizine leaflet" and body["file_type"] == "txt" and body["chunks"] == 1

    passages = app.state.reference_index.retrieve("cetirizine side effects drowsiness", k=3)
    assert passages and passages[0].document_id == body["id"]
    best = passages[0]
    assert "antihistamine" in best.text
    assert (best.title, best.source_url, best.source_date, best.chunk_index) == (
        "Cetirizine leaflet", "https://www.nhs.uk/medicines/cetirizine/", date(2026, 12, 1), 0
    )
    stored = db_session.get(ReferenceDocument, body["id"])
    assert (app.state.settings.reference_documents_path / stored.file_path).read_bytes() == LEAFLET.encode()


def test_a_long_document_is_stored_as_many_chunks_in_order(app, client, token_verifier, people):
    text = " ".join(f"word{i}" for i in range(500)).encode()
    body = upload(client, as_(token_verifier, people["admin"]), name="long.txt", data=text).json()
    assert body["chunks"] == 4
    index = app.state.reference_index
    assert index.chunk_count(body["id"]) == 4
    last = index.retrieve("word499 word498 word497", k=1)[0]
    assert last.chunk_index == 3


def test_removing_a_document_removes_all_its_chunks_and_its_file(app, client, token_verifier, people, db_session):
    headers = as_(token_verifier, people["admin"])
    kept = upload(client, headers, title="Clinic FAQ").json()
    removed = upload(client, headers, name="long.txt", data=(" ".join(["fasting"] * 400)).encode(),
                     title="Fasting guide").json()
    path = app.state.settings.reference_documents_path / db_session.get(ReferenceDocument, removed["id"]).file_path
    index = app.state.reference_index
    assert index.chunk_count(removed["id"]) == 3

    assert client.delete(f"/reference-documents/{removed['id']}", headers=headers).status_code == 204

    assert index.chunk_count(removed["id"]) == 0
    assert {p.document_id for p in index.retrieve("fasting", k=10)} == {kept["id"]}
    assert not path.exists()
    db_session.expire_all()
    assert db_session.get(ReferenceDocument, removed["id"]) is None
    assert [d["id"] for d in client.get("/reference-documents", headers=headers).json()] == [kept["id"]]


def test_indexing_a_document_again_replaces_its_chunks(app, db_session):
    document = ReferenceDocument(title="FAQ", source_url="https://x.example", source_date=None, file_path="1.txt")
    db_session.add(document)
    db_session.commit()
    index = app.state.reference_index
    index.index_document(document, " ".join(["old"] * 300))
    assert index.index_document(document, "new text") == 1
    assert index.all_text() == ["new text"]


def test_removing_an_unknown_document_is_404(client, token_verifier, people):
    response = client.delete("/reference-documents/999", headers=as_(token_verifier, people["admin"]))
    assert response.status_code == 404 and response.json()["detail"] == "document_not_found"


def test_list_shows_every_document_with_its_chunk_count(client, token_verifier, people):
    headers = as_(token_verifier, people["admin"])
    upload(client, headers, title="Zinc leaflet", source_date=None)
    upload(client, headers, title="Antacid leaflet")
    listed = client.get("/reference-documents", headers=headers).json()
    assert [d["title"] for d in listed] == ["Antacid leaflet", "Zinc leaflet"]
    assert all(d["chunks"] == 1 for d in listed)
    assert listed[1]["source_date"] is None


def test_retrieve_on_an_empty_index_or_blank_query_finds_nothing(app):
    assert app.state.reference_index.retrieve("anything") == []
    assert app.state.reference_index.retrieve("   ") == []


# --- Upload checks ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"title": "  "}, 422, "title_required"),
        ({"source_url": ""}, 422, "source_url_required"),
        ({"source_url": "nhs.uk/medicines"}, 422, "source_url_invalid"),
        ({"name": "leaflet.docx"}, 422, "unsupported_file_type"),
        ({"data": b"x" * (5 * 1024 * 1024 + 1), "name": "big.txt"}, 413, "file_too_large"),
    ],
)
def test_bad_uploads_are_refused_and_change_nothing(app, client, token_verifier, people, db_session, changes, status, code):
    response = upload(client, as_(token_verifier, people["admin"]), **changes)
    assert response.status_code == status, response.text
    assert response.json()["detail"] == code
    assert db_session.scalars(select(ReferenceDocument)).all() == []
    assert app.state.reference_index.all_text() == []


def test_a_failed_index_write_leaves_no_document_behind(app, client, token_verifier, people, db_session, embedder):
    def broken(_texts):
        raise RuntimeError("model crashed")

    embedder.embed_passages = broken
    with pytest.raises(RuntimeError):
        upload(client, as_(token_verifier, people["admin"]))
    assert db_session.scalars(select(ReferenceDocument)).all() == []
    folder = app.state.settings.reference_documents_path
    assert not folder.exists() or list(folder.iterdir()) == []


# --- Acceptance: only Admins can upload or remove documents ---------------------------


@pytest.mark.parametrize("who", ["receptionist", "doctor", "patient"])
def test_only_the_admin_lists_uploads_or_removes(app, client, token_verifier, people, db_session, who):
    existing = upload(client, as_(token_verifier, people["admin"])).json()
    headers = as_(token_verifier, people[who])

    assert client.get("/reference-documents", headers=headers).status_code == 403
    assert upload(client, headers, title="Sneaky upload").status_code == 403
    assert client.delete(f"/reference-documents/{existing['id']}", headers=headers).status_code == 403

    titles = [d.title for d in db_session.scalars(select(ReferenceDocument))]
    assert titles == ["Clinic FAQ"]
    assert app.state.reference_index.chunk_count(existing["id"]) == 1


def test_signed_out_callers_are_refused(client):
    assert client.get("/reference-documents").status_code == 401
    assert upload(client, {}).status_code == 401


# --- Acceptance: the index holds no Visit Note text (ADR 0004) -------------------------


def test_the_index_holds_no_visit_note_text(app, db_session):
    patient, doctor = make_patient(db_session), make_doctor(db_session)
    appointment = make_appointment(db_session, patient, doctor, datetime(2026, 12, 14, 9, 0))
    appointment.status = AppointmentStatus.COMPLETED
    db_session.add(VisitNote(appointment=appointment, subjective="VISITNOTE-SECRET chest pain",
                             objective="VISITNOTE-SECRET bp 150/95", assessment="VISITNOTE-SECRET hypertension",
                             plan="VISITNOTE-SECRET amlodipine", approved_by=doctor))
    db_session.commit()
    service = ReferenceDocumentService(db_session, app.state.reference_index, app.state.settings.reference_documents_path)
    service.load_starter_documents(None)

    texts = app.state.reference_index.all_text()
    assert texts and not any("VISITNOTE-SECRET" in t for t in texts)
    # Every chunk belongs to a Reference Document: nothing else is ever indexed.
    document_ids = set(db_session.scalars(select(ReferenceDocument.id)))
    assert set(app.state.reference_index.chunk_counts()) == document_ids
    assert all(p.document_id in document_ids for p in app.state.reference_index.retrieve("hypertension amlodipine", k=50))


# --- The starter set and the Activity Log ----------------------------------------------


def test_the_starter_set_loads_once_with_source_metadata(app, db_session):
    service = ReferenceDocumentService(db_session, app.state.reference_index, app.state.settings.reference_documents_path)
    files = sorted(STARTER_DIR.glob("*.md"))
    assert len(files) >= 6
    assert service.load_starter_documents(None) == len(files)
    assert service.load_starter_documents(None) == 0  # already there: nothing added twice

    documents = service.list()
    assert {d.title for d in documents} >= {"Clinic FAQ", "Clinic policies", "Preparing for common tests"}
    assert any("leaflet" in d.title for d in documents)
    assert all(d.source_url.startswith("https://") and d.source_date for d in documents)
    best = app.state.reference_index.retrieve("fasting before a blood sugar test water", k=1)[0]
    assert best.title == "Preparing for common tests"


def test_uploads_and_removals_are_in_the_activity_log_without_document_text(client, token_verifier, people, db_session):
    headers = as_(token_verifier, people["admin"])
    document = upload(client, headers, title="Clinic FAQ").json()
    client.delete(f"/reference-documents/{document['id']}", headers=headers)
    entries = db_session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id)).all()
    assert [(e.action, e.user_id, e.result) for e in entries] == [
        ("upload_reference_document", people["admin"].id, "success"),
        ("remove_reference_document", people["admin"].id, "success"),
    ]
    assert f"document_id={document['id']}" in entries[0].args_summary
    assert "title=Clinic FAQ" in entries[0].args_summary
    assert all("nine in the morning" not in e.args_summary for e in entries)


def test_the_service_logs_the_set_up_command_as_a_system_action(app, db_session):
    service = ReferenceDocumentService(db_session, app.state.reference_index, app.state.settings.reference_documents_path)
    service.load_starter_documents(None, STARTER_DIR)
    entry = db_session.scalars(select(ActivityLogEntry)).first()
    assert (entry.user_id, entry.role) == (None, None)
    admin = make_user(db_session, Role.ADMIN)
    db_session.commit()
    service.remove(Caller.from_user(admin), service.list()[0].id)
    assert db_session.scalars(select(ActivityLogEntry).order_by(ActivityLogEntry.id.desc())).first().user_id == admin.id


# --- Roman Urdu against English, with the real model ---------------------------------


def _model_downloaded() -> bool:
    cache = Path.home() / ".cache" / "huggingface" / "hub" / f"models--{EMBEDDING_MODEL.replace('/', '--')}"
    return cache.exists()


@pytest.mark.skipif(not _model_downloaded(), reason="multilingual-e5-small is not downloaded")
def test_roman_urdu_questions_find_the_english_passage(tmp_path, db_session):
    index = ReferenceIndex(tmp_path / "chroma", E5Embedder())
    try:
        service = ReferenceDocumentService(db_session, index, tmp_path / "files")
        service.load_starter_documents(None)
        cases = {
            "khoon ke test se pehle kitne ghante khana nahi khana": "Preparing for common tests",
            "clinic kitne baje khulta hai aur fees kitni hai": "Clinic FAQ",
            "paracetamol zyada lene se jigar ko nuqsan": "Paracetamol (medicine leaflet summary)",
            "metformin ke side effects kya hain": "Metformin (medicine leaflet summary)",
        }
        for query, title in cases.items():
            titles = [p.title for p in index.retrieve(query, k=3)]
            assert title in titles, (query, titles)
    finally:
        index.close()
