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

Open http://localhost:5173 and sign in. Each Role lands on its own home screen (`/patient`, `/doctor`, `/reception`, `/admin`) and cannot open another Role's screens. The sign-in page also shows whether the frontend can reach the backend's `/health` endpoint.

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

## Sign-in (Firebase, ADR 0003)

Firebase only proves who someone is; their Role lives in our SQLite database. One-time setup:

1. Create a project in the [Firebase console](https://console.firebase.google.com/) (free Spark plan).
2. **Authentication → Sign-in method**: enable **Email/Password** and **Google**.
3. **Project settings → Your apps**: add a Web app and copy its config into the `VITE_FIREBASE_*` variables in `.env`.
4. **Project settings → Service accounts → Generate new private key**: save the JSON outside the repo (or anywhere gitignored) and set `FIREBASE_SERVICE_ACCOUNT_PATH` to it.

How it works:

- Every API request carries the Firebase ID token as `Authorization: Bearer <token>`; the backend verifies it with `firebase-admin` and loads the User by Firebase UID. No valid token → 401; deactivated User → 403.
- Self-sign-up (email/password or a first Google sign-in) calls `POST /auth/register`, which always creates a **Patient**, whatever the request says. Staff accounts are created by an Admin (MA-04 seeds the first one).
- `GET /me` returns the caller's Role, identity and, for Patients, whether their profile is complete.
- Staff change the password an Admin gave them with **Forgot password?** on the sign-in page.
- Endpoints restrict Roles with `Depends(require_role(Role.DOCTOR, ...))` from `mediassist.auth`.

Without the Firebase settings the app still starts; sign-in shows a configuration message and protected endpoints answer 503.

## Coming later

Seed command (MA-04), evaluation command (MA-24) and demo accounts get documented here as those tickets land.
