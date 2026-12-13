# MediAssist

Multi-agent assistant for small clinics: patients book, reschedule and cancel appointments by chat in English or Roman Urdu, and get cited answers about the clinic and medicines. Doctors turn consultation notes into SOAP drafts they approve. Built with FastAPI, React, LangGraph, MCP and RAG on free LLM APIs.

- Spec: [docs/spec/mediassist-spec.md](docs/spec/mediassist-spec.md)
- Decisions: [docs/adr/](docs/adr/)
- Vocabulary: [GLOSSARY.md](GLOSSARY.md)

## Layout

```
backend/    FastAPI app (Python 3.11+), pytest suite
frontend/   Vite + React + TypeScript + Tailwind + shadcn/ui
docs/       spec, ADRs, tickets
data/       local SQLite database, ChromaDB index, eval cache (gitignored, created on first run)
.env        your local configuration (gitignored), copied from .env.example
```

## Prerequisites

- Python 3.11 or newer
- Node.js 20 or newer

## Setup

```powershell
Copy-Item .env.example .env   # then fill in the values you have
```

Backend:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

Frontend:

```powershell
cd frontend
npm install
```

## Run

Backend (http://localhost:8000, API docs at `/docs`), from `backend/` with the venv active:

```powershell
uvicorn mediassist.main:create_app --factory --reload
```

Frontend (http://localhost:5173), from `frontend/`:

```powershell
npm run dev
```

The home page shows whether the frontend can reach the backend's `/health` endpoint.

## Test

From `backend/` with the venv active:

```powershell
pytest
```

Each test gets the app built against a fresh temporary SQLite database, plus an httpx test client (`client`) and the fakes in `backend/tests/fakes/`: a token verifier, a scripted LLM and a mailer. Tests never read your `.env`.

Frontend checks, from `frontend/`:

```powershell
npm run lint
npm run build
```

## Configuration

Every variable is listed and explained in [.env.example](.env.example). Backend and frontend share the one `.env` at the repo root; only variables prefixed `VITE_` reach the browser. Relative paths are resolved from the repo root.

## Coming later

Seed command (MA-04), evaluation command (MA-24) and demo accounts get documented here as those tickets land.
