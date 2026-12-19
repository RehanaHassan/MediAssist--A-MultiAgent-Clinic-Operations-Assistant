# MediAssist

Multi-agent assistant for small clinics: patients book, reschedule and cancel appointments by chat in English or Roman Urdu, and get cited answers about the clinic and medicines. Doctors turn consultation notes into SOAP drafts they approve. Built with FastAPI, React, LangGraph, MCP and RAG on free LLM APIs.

- **Set up and run it:** [Set up from a fresh clone](#set-up-from-a-fresh-clone), below
- **Show it:** [Demo script](docs/demo-script.md), every Role in about 20 minutes
- Spec: [docs/spec/mediassist-spec.md](docs/spec/mediassist-spec.md)
- Decisions: [docs/adr/](docs/adr/)
- Vocabulary: [GLOSSARY.md](GLOSSARY.md)

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI["React frontend<br/>Vite · TypeScript · Tailwind<br/>screens per Role + Assistant chat"]
    end

    subgraph BACKEND["FastAPI backend (one process)"]
        REST["REST endpoints<br/>(screens)"]
        SSE["Chat endpoint<br/>(Server-Sent Events)"]
        subgraph CHAT["LangGraph chat (supervisor pattern)"]
            COORD["Coordinator<br/>Red Flags · language · routing<br/>Compound Requests"]
            APPT["Appointments and<br/>Records agent"]
            INFO["Clinical Information<br/>agent"]
            SOAP["SOAP Draft<br/>(Doctors)"]
        end
        subgraph MCPS["MCP servers (FastMCP, built per caller)"]
            MCPA["Appointments server"]
            MCPP["Patient records server"]
        end
        SVC["Domain services<br/>booking rules · access table<br/>Activity Log · email outbox"]
        LLM["LLM factory<br/>fallback chain + eval cache"]
        EMB["Local embeddings<br/>multilingual-e5-small"]
    end

    DB[("SQLite<br/>clinic data, Conversations<br/>(checkpointer), Activity Log")]
    CHROMA[("ChromaDB<br/>Reference Documents<br/>search index")]
    FB["Firebase Authentication"]
    GROQ["Groq API<br/>(main)"]
    GEM["Gemini API<br/>(backup)"]
    GMAIL["Gmail SMTP"]

    UI -- "sign in" --> FB
    UI -- "ID token on every request" --> REST
    UI --> SSE
    REST -- "verify token" --> FB
    REST --> SVC
    SSE --> COORD
    COORD --> APPT
    COORD --> INFO
    COORD --> SOAP
    APPT -- "MCP tools only" --> MCPA
    APPT --> MCPP
    SOAP -- "read-only tools,<br/>add_visit_note after approval" --> MCPP
    MCPA --> SVC
    MCPP --> SVC
    INFO --> EMB --> CHROMA
    COORD & APPT & INFO & SOAP --> LLM
    LLM --> GROQ
    LLM -. "on rate limit, quota,<br/>timeout or 5xx" .-> GEM
    SVC --> DB
    SVC -- "Notification Emails" --> GMAIL
```

- **One backend process.** The screens call REST endpoints, and the chat streams over Server-Sent Events. Both reach the same domain services, so the booking rules and the access table live in one place. The screens never call an LLM, so they keep working when the assistant is busy.
- **The chat** is a LangGraph graph. The **Coordinator** checks every message for Red Flags (keywords first, with no LLM call, then the model's own check). It detects the language, splits a Compound Request into at most two parts and routes each part. The specialists are the **Appointments and Records agent**, the **Clinical Information agent** and, for Doctors, the **SOAP Draft**. Each Conversation is a checkpoint thread in SQLite.
- **The MCP servers** run in-process. The backend builds them for the signed-in caller, so identity and Role are never tool arguments the model could change. The Appointments and Records agent reaches the database only through them. Every write pauses for a Confirmation card, and every tool call writes an Activity Log entry.
- **The Clinical Information agent** answers only from the Reference Documents in ChromaDB, embedded locally, and always cites them. Visit Notes are never indexed (ADR 0004).
- **External services**, all on free tiers:
  - **Firebase Authentication** proves who someone is. Their Role lives in SQLite (ADR 0003).
  - **Groq**, then **Gemini**, answer the LLM calls (ADR 0001).
  - **Gmail SMTP** sends the Notification Emails.

## Layout

```
backend/    FastAPI app (Python 3.11+), pytest suite
frontend/   Vite + React + TypeScript + Tailwind + shadcn/ui
docs/       spec, ADRs, tickets, demo script, evaluation report
data/       local SQLite database, ChromaDB index, eval cache (gitignored, created on first run)
.env        your local configuration (gitignored), copied from .env.example
```

## Set up from a fresh clone

Follow these steps in order, on Windows with PowerShell; macOS and Linux differences are noted. Setting up takes about 30 minutes, most of it creating the free accounts in step 3.

### 1. Prerequisites

- Python 3.11 or newer (CI uses 3.11)
- Node.js 20 or newer (CI uses 22)
- Git, and about 3 GB of free disk space for the Python packages (PyTorch for the local embeddings) and the embedding model
- Internet access: sign-in, the LLM APIs and email are cloud services

### 2. Clone and create `.env`

```powershell
git clone <this repository's URL> MediAssist
cd MediAssist
Copy-Item .env.example .env          # macOS/Linux: cp .env.example .env
```

Backend and frontend both read this one `.env` at the repo root. [.env.example](.env.example) explains every variable; the next step fills in the ones that need an account. Also set `CLINIC_PHONE`: the Emergency Reply shows it next to 1122.

### 3. Create the free accounts and put their keys in `.env`

**Firebase** (sign-in, required):

1. Create a project in the [Firebase console](https://console.firebase.google.com/) (the free Spark plan is enough).
2. **Authentication → Sign-in method**: enable **Email/Password** and **Google**.
3. **Project settings → Your apps**: add a Web app. Copy its `apiKey`, `authDomain`, `projectId` and `appId` into `VITE_FIREBASE_API_KEY`, `VITE_FIREBASE_AUTH_DOMAIN`, `VITE_FIREBASE_PROJECT_ID` and `VITE_FIREBASE_APP_ID`.
4. **Project settings → Service accounts → Generate new private key**: save the JSON file outside the repo, and set `FIREBASE_SERVICE_ACCOUNT_PATH` to its full path. Never commit this file. `.gitignore` already blocks `*service-account*.json` and `firebase-adminsdk*.json`.

**Groq and Gemini** (the chat, at least one required):

- **Groq**, the main provider: sign in at [console.groq.com/keys](https://console.groq.com/keys), choose **Create API Key**, and set `GROQ_API_KEY`.
- **Gemini**, the backup: sign in at [aistudio.google.com/apikey](https://aistudio.google.com/apikey), choose **Create API key**, and set `GEMINI_API_KEY`.
- Both are free. With only one key, the chat still works, but there are fewer fallbacks when a free-tier rate limit is hit. With neither key, everything except the chat works, and the chat shows the "assistant is busy" message.

**Gmail** (Notification Emails, optional):

1. Create a new Gmail account just for MediAssist (spec, Q31). Don't use your personal one.
2. In that account, go to **Google Account → Security** and turn on **2-Step Verification**.
3. Open [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords), create an App Password named `MediAssist` and copy the 16 characters.
4. Set `GMAIL_ADDRESS` to the new address and `GMAIL_APP_PASSWORD` to the App Password, without spaces.

Without these two values, emails are queued and marked failed, and nothing else is affected.

**Demo passwords** (required for the seed): set `DEMO_PATIENT_PASSWORD`, `DEMO_DOCTOR_PASSWORD`, `DEMO_RECEPTIONIST_PASSWORD` and `DEMO_ADMIN_PASSWORD`. Each must have at least 8 characters, and all four must be different. You choose them, and they stay only in `.env`.

### 4. Install the backend

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

Every backend command below runs from `backend/` with this venv active.

### 5. Seed the demo Clinic

```powershell
python -m mediassist.setup
```

This creates the Firebase accounts and the matching SQLite data: 4 Doctors, a Receptionist, an Admin, 40 Patients, about 2 weeks of history and upcoming Appointments. It prints the demo accounts. See [Demo Clinic (seed)](#demo-clinic-seed) for details and `--reset`.

### 6. Load the Reference Documents

```powershell
python -m mediassist.reference_documents
```

This indexes the starter clinic FAQ, policies, test-preparation guide and medicine leaflets into ChromaDB. The first run downloads the embedding model, about 470 MB. It is safe to run again.

### 7. Install the frontend

In a second terminal, from the repo root:

```powershell
cd frontend
npm install
```

### 8. Run

Start the backend on http://localhost:8000, with API docs at `/docs`. Run it from `backend/` with the venv active:

```powershell
uvicorn mediassist.main:create_app --factory --reload
```

Start the frontend on http://localhost:5173, from `frontend/`:

```powershell
npm run dev
```

Open http://localhost:5173 and sign in with a [demo account](#demo-clinic-seed). Each Role lands on its own home screen (`/patient`, `/doctor`, `/reception`, `/admin`) and cannot open another Role's screens. The sign-in page also shows whether the frontend can reach the backend's `/health` endpoint.

### 9. Check that it works

- **Chat:** sign in as a Patient, open **Assistant**, and ask "What are the clinic timings?". The answer should have a citation card.
- **Tests:** `pytest` from `backend/` should pass. It needs no keys or accounts (see [Test](#test)).
- **Speed:** `python -m mediassist.performance` checks the speed targets offline (see [MA-25](#performance-robustness-and-responsive-check-ma-25)).
- **Evaluation:** `python -m mediassist.evaluation` writes the evaluation report to `docs/evaluation/` (see [Evaluation](#evaluation-ma-24)). It uses your LLM keys and takes a while on the free tiers, so run it once before a demo.

### Commands at a glance

| What | Where | Command |
|---|---|---|
| Seed or top up the demo Clinic | `backend/` | `python -m mediassist.setup` |
| Wipe and seed again | `backend/` | `python -m mediassist.setup --reset` |
| Index the Reference Documents | `backend/` | `python -m mediassist.reference_documents` |
| Run the backend | `backend/` | `uvicorn mediassist.main:create_app --factory --reload` |
| Run the frontend | `frontend/` | `npm run dev` |
| Backend tests | `backend/` | `pytest` |
| Frontend checks | `frontend/` | `npm run lint`, `npm run typecheck`, `npm run build` |
| Speed targets | `backend/` | `python -m mediassist.performance` |
| Evaluation report | `backend/` | `python -m mediassist.evaluation` |

### Troubleshooting

- **Sign-in shows a configuration message:** a `VITE_FIREBASE_*` value is missing. Restart `npm run dev` after editing `.env`.
- **The API answers 503 on every screen:** `FIREBASE_SERVICE_ACCOUNT_PATH` is empty or points to a missing file. Restart the backend after fixing it.
- **The chat says the assistant is busy:** no LLM key is set, or every model has hit its free-tier limit. Wait a minute, or add the other provider's key. The screens still work.
- **"I couldn't find this in our documents" for every question:** the Reference Documents aren't indexed yet. Run step 6.
- **Port 5173 is in use:** the frontend needs exactly this port, because the backend's `CORS_ORIGINS` allows only it. Stop the other process.
- **No email arrives:** seeded people have `@example.com` addresses, so their mail goes nowhere. Sign up with a real address to receive emails ([demo script](docs/demo-script.md), step 0).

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

**CI** (`.github/workflows/ci.yml`, GitHub Actions) runs on every pull request and every push to `main`:

- **Backend tests:** Python 3.11, CPU-only PyTorch, `pip install -e ".[dev]"`, then `pytest`.
- **Frontend lint, typecheck and build:** Node 22, `npm ci`, then `npm run lint`, `npm run typecheck` and `npm run build`.

The tests use the fakes above, so CI needs no secrets, API keys or model downloads.

## Configuration

Every variable is listed and explained in [.env.example](.env.example). Backend and frontend share the one `.env` at the repo root; only variables prefixed `VITE_` reach the browser. Relative paths are resolved from the repo root.

## Sign-in (Firebase, ADR 0003)

Firebase only proves who someone is; their Role lives in our SQLite database. The one-time Firebase project setup is [step 3](#3-create-the-free-accounts-and-put-their-keys-in-env) of the setup.

How it works:

- Every API request carries the Firebase ID token as `Authorization: Bearer <token>`; the backend verifies it with `firebase-admin` and loads the User by Firebase UID. No valid token → 401; deactivated User → 403.
- Self-sign-up (email/password or a first Google sign-in) calls `POST /auth/register`, which always creates a **Patient**, whatever the request says. Staff accounts are created by an Admin; the seed command (below) creates the first ones.
- `GET /me` returns the caller's Role, identity and, for Patients, whether their profile is complete.
- Staff change the password an Admin gave them with **Forgot password?** on the sign-in page.
- Endpoints restrict Roles with `Depends(require_role(Role.DOCTOR, ...))` from `mediassist.auth`.

Without the Firebase settings the app still starts; sign-in shows a configuration message and protected endpoints answer 503.

## Demo Clinic (seed)

One command makes a ready-to-demo Clinic: Firebase accounts through the Admin SDK and the matching data in SQLite. From `backend/` with the venv active, after the Firebase setup above:

```powershell
python -m mediassist.setup          # safe to run again: adds only what is missing
python -m mediassist.setup --reset  # wipes the database and seeds it again
```

- **Needs:** `FIREBASE_SERVICE_ACCOUNT_PATH` and the four `DEMO_*_PASSWORD` values in `.env` (at least 8 characters, all different). Patients share one password and Doctors share another; the Receptionist and the Admin each have their own. Passwords are never printed or committed.
- **Seeds:**
  - 4 Doctors with Weekly Schedules, 1 Receptionist and 1 Admin.
  - 40 Patients with Pakistani names and mobile numbers; the last 5 are Walk-ins (no email, no sign-in).
  - About 2 weeks of past Appointments (mostly Completed with Visit Notes, some No-show and Cancelled) and upcoming Booked ones inside the 14-day window, all within the booking rules.
- **Running it again:**
  - Brings each account's password back in line with `.env`.
  - Adds only missing people.
  - Adds history only while the Clinic has no Appointments.
  - `--reset` keeps the Firebase accounts and reuses them.
- Seeded people have sample `@example.com` addresses (Q31), so their Notification Emails go nowhere.

Demo accounts (passwords are in your `.env`; the command also prints this list with every Patient's name):

| Role | Email | Name |
|---|---|---|
| Admin | admin@example.com | Clinic Admin |
| Receptionist | reception@example.com | Nadia Hussain |
| Doctor | dr.sara.khan@example.com | Dr. Sara Khan, General Physician (Mon–Sat 09:00–13:00) |
| Doctor | dr.bilal.ahmed@example.com | Dr. Bilal Ahmed, Paediatrician (Mon–Fri 16:00–20:00) |
| Doctor | dr.hina.malik@example.com | Dr. Hina Malik, Gynaecologist (Mon, Wed, Fri 10:00–14:00; Sat 10:00–13:00) |
| Doctor | dr.usman.tariq@example.com | Dr. Usman Tariq, Diabetologist (Tue, Thu, Sat 17:00–20:00) |
| Patient | patient01@example.com … patient35@example.com | 35 Patients with complete profiles |

## Patient profile

- `GET /profile` and `PUT /profile` (Patients only; Staff get 403): name, phone, age and gender of the signed-in Patient. Phones must be Pakistani mobile numbers and are stored as `03XXXXXXXXX` (`mediassist.validation`); age 0 to 120. Validation errors are 422 with a message per field.
- A Patient whose profile is incomplete is sent to `/patient/profile` ("Complete your profile") before any other screen, and the API refuses their bookings with `profile_incomplete`.

## Patient screens

- `/patient`: My appointments, upcoming and past, with a Status badge; Reschedule and Cancel on Booked upcoming ones.
- `/patient/book`: Doctor → day (today to today + 14) → free Slot → confirmation dialog → result. `?reschedule=<id>` moves that Appointment instead (same Doctor). Nothing changes until the confirm button is clicked; booking-rule refusals are shown in plain language.
- Built for phone-sized screens too.

## Receptionist screens

- `/reception`: today's Appointments for every Doctor, with Book, Reschedule, Cancel and Mark No-show. Mark No-show is enabled only once the Slot has passed.
- `/reception/calendar`: the Clinic Calendar, every Doctor's free Slots and Appointments by day or week, filtered by Doctor.
  - Clicking a free Slot books it for any Patient: search for them, or register a Walk-in in the same dialog.
  - `?reschedule=<id>` moves that Appointment, `?rebook=<id>` rebooks one the Clinic cancelled, and `?patient=<id>` books for that Patient.
- `/reception/patients`: find any Patient and edit their contact details, or register a Walk-in.
- `/reception/cancelled`: Appointments Cancelled by the Clinic, with the Patient's number and a Rebook action.
- Receptionists have no way to reach Visit Notes, on screen or through the API.

## Patients

- `GET /patients?search=` (Receptionist, Doctor): up to 20 Patients whose name (from the start of a word), mobile number or CNIC matches.
- `GET /patients/{id}`: Receptionists and Doctors read any Patient; a Patient reads only their own (another Patient's is 404); the Admin gets 403.
- `POST /patients/walk-in` (Receptionist): name, mobile, age, gender and an optional CNIC; no email and no sign-in. The same name and mobile twice is refused (409).
- `PUT /patients/{id}` (Receptionist): contact details of any Patient; the email (from sign-in) is not editable.
- Nothing here returns Visit Notes. Registrations and edits are recorded in the Activity Log, with field names only.
- `GET /appointments?cancelled_by=Clinic` lists Appointments the Clinic cancelled. Each Appointment now carries `patient_phone`.

## Doctors and Slots

- Slots are computed, never stored: `mediassist.slots.compute_slots(session, doctor, DateRange(start, end), now=clock.now())` returns a Doctor's free 15-minute Slots from their Weekly Schedule, minus Leave (their own and clinic-wide), minus Slots holding a Booked Appointment, minus Slots that have started, within today to today + 14 days (clinic time, `CLINIC_TIMEZONE`). Inactive Doctors have none. Screens, the Appointment service and the MCP tools all use it.
- `GET /doctors` lists the active Doctors with their specialty and Weekly Schedule, for every signed-in Role; the Admin also gets deactivated Doctors.
- `GET /clinic` (every signed-in Role): the Clinic's name, phone and timezone, its current wall-clock time and today's date, and the booking window, so screens judge "upcoming" by the Clinic's clock, not the device's.
- `GET /slots?doctor_id=&from=&to=` returns one Doctor's free Slots; `from`/`to` are clinic dates (inclusive) and default to the whole 14-day window. Times are clinic wall-clock time, with the clinic's timezone in the response. Patients, Receptionists and Doctors only: the Admin has no access to Appointments (access table), so gets 403.

## Appointments

- `mediassist.appointments.AppointmentService` is the one place Appointments change; REST now and the MCP tools later both call it with the caller's `Caller` (built from the verified sign-in). Each operation is one transaction: on a refusal the database is unchanged.
- `GET /appointments` (filters: `patient_id`, `doctor_id`, `date_from`, `date_to`, `status`), `GET /appointments/{id}`, `POST /appointments` (`doctor_id`, `slot_start`, `patient_id` for Receptionists), `POST /appointments/{id}/reschedule` (`new_slot_start`), `POST /appointments/{id}/cancel`, `POST /appointments/{id}/no-show`.
- Access: Patients see and change only their own (another Patient's is 404); Receptionists see and change all and mark No-show; Doctors read all; the Admin gets 403 everywhere.
- Refusals answer `{"detail": "<code>", "message": "<English>"}`: `slot_taken`, `slot_in_past`, `slot_too_far_ahead`, `outside_schedule`, `doctor_on_leave`, `doctor_inactive`, `same_doctor_same_day`, `same_slot`, `slot_started`, `not_booked`, `slot_not_passed`, plus `forbidden`, `patient_required` and the `*_not_found` codes.
- Status lifecycle: Booked → Cancelled | Completed | No-show, nothing else. A Patient's cancel is `cancelled_by` Patient; a Receptionist's is Clinic.
- `create_app(appointment_hooks=[...])`: each hook's `changed()` runs inside every change's transaction and `refused()` after a refusal. The Activity Log and Notification Email hooks are always installed.

## Clinic set-up (Admin)

- Screens: `/admin/doctors` (add, edit, deactivate), `/admin/doctors/<id>/schedule` (the Weekly Schedule editor) and `/admin/staff` (create Receptionists and Doctors, deactivate).
- `POST /doctors` (name, specialty, email, `initial_password` of 8+ characters, optional `schedule`) creates the Firebase sign-in, then the Doctor. Their Slots are bookable at once. `PUT /doctors/{id}` edits name and specialty.
- `GET`/`PUT /doctors/{id}/schedule` reads or replaces the Weekly Schedule: blocks of `{weekday (0 = Monday), start, end}` on the 15-minute grid, start before end, no overlaps on one day (back-to-back is fine). Appointments already Booked are kept.
- `GET`/`POST /staff` lists or creates Receptionist and Doctor accounts. If saving fails after the sign-in was made, the sign-in is deleted again.
- `GET /staff/{id}/deactivation-impact` and `/doctors/{id}/deactivation-impact` list the upcoming Booked Appointments a deactivation would cancel: Doctor and time only, no Patients. `POST .../deactivate` then:
  - stops the account (every call answers 403 `inactive`) and disables its Firebase sign-in;
  - for a Doctor, removes their Slots and cancels those Appointments as Cancelled by the Clinic, which emails the Patients and lists them on the Receptionist's Cancelled by the Clinic screen.
- `AppointmentService.cancel_for_clinic` is the shared path for Clinic cancellations; Leave uses it too.
- Every change is in the Activity Log (`create_staff`, `update_doctor`, `set_schedule`, `deactivate_staff`, and one `cancel` per Appointment), never with passwords. The Admin gets 403 on every Patients, Appointments and Visit Notes endpoint.
- Creating accounts needs `FIREBASE_SERVICE_ACCOUNT_PATH`; without it these calls answer 503 `accounts_unavailable`. Staff now have a name and email on their user record; the backend adds the new columns to an existing database at start-up.

## Leave and clinic holidays (Admin)

- Screen: `/admin/leave`. Add Leave for one Doctor, or for All Doctors (a clinic holiday), with a date range and an optional reason. Before saving, a warning lists the Booked appointments it would cancel.
- `GET /leave` lists current and upcoming Leave (`?include_past=true` for all). `POST /leave/preview` returns what saving would cancel (Doctor and time, no Patients) and changes nothing. `DELETE /leave/{id}` removes Leave.
- The body for `POST /leave` and `/leave/preview` is `{doctor_id (null = every Doctor), start_date, end_date, reason}`. Dates are clinic dates, inclusive, up to 366 days, and not entirely in the past. Leave that overlaps the same Doctor's Leave (or, for a clinic holiday, another clinic holiday) is refused with `leave_overlaps` (409); a Doctor's own Leave during a clinic holiday is fine.
- `POST /leave` is one transaction:
  1. save the Leave;
  2. cancel every Booked appointment inside it whose Slot has not started, as Cancelled by the Clinic;
  3. queue a Cancelled email for each Patient with an email;
  4. write one `cancel` Activity Log entry per appointment, plus `add_leave`.
- Those days' Slots disappear and booking them is refused. The cancelled appointments show on the Receptionist's Cancelled by the Clinic list. Nothing is rebooked automatically, and removing Leave does not restore them.

## Activity Log

- `mediassist.activity_log.ActivityLog(session).record(user_id, role, action, args, result)` adds one entry; entries are never edited or deleted. A dict of `args` is summarised by `summarize_args`, which keeps only ids, dates, times, numbers and short labels, so no clinical text is stored.
- Every Appointment change writes one entry (`result` is `success` or `refused: <code>`), and so does sign-up.
- `GET /activity-log` (Admin only): filters `user_id`, `role`, `action`, `result` (prefix: `success`, `refused` or `failed`), `date_from`/`date_to` (clinic dates); `page`, `page_size` (max 200); newest first. Each entry has `user_name`: the Patient's, Doctor's or Staff member's name, null for system actions. `GET /activity-log/actions` lists the actions for the filter. The Admin screen is `/admin/activity-log`.

## Notification Emails

- Booking, rescheduling and cancelling each queue one email (outbox entry) in the same transaction as the change; a background worker sends it right after the change commits. Patients with no email, such as most Walk-in Patients, are skipped. No-show and Completed send nothing.
- The worker also queues one reminder the day before each Booked Appointment (clinic date), never two for the same Appointment. Reminders only go out while the backend runs.
- A failed send is retried once, then marked failed and recorded (log line and an `email_failed` Activity Log entry). The Appointment change is never blocked or rolled back.
- Emails hold only the Doctor, date, time and Clinic contact: never clinical content.
- Set `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` (a dedicated Gmail account with 2-Step Verification and an App Password). Without them, emails are queued and marked failed. `EMAIL_WORKER_ENABLED=false` turns the worker off.

## LLM fallback and evaluation cache

- Every agent gets its chat model from one factory: `app.state.llm.get_chat_model(Purpose.COORDINATOR)` (`mediassist.llm`). It is a LangChain chat model, so `bind_tools`, `invoke`, `stream` and their async forms all work.
- Fallback chain (ADR 0001): Groq `openai/gpt-oss-120b`, then Groq `openai/gpt-oss-20b`, then Gemini `gemini-3.5-flash-lite`. Groq retired Llama 3.3 70B and Qwen3 32B, and Gemini 2.5 Flash is closed to new users, so these replaced them in December 2026. The model names are settings (`GROQ_MAIN_MODEL`, `GROQ_BACKUP_MODEL`, `GEMINI_MODEL`).
  - The next model is tried on a rate-limit, quota, timeout (`LLM_TIMEOUT_SECONDS`), connection or 5xx error, with no retries first. Any other error, such as a bad request or a wrong key, is a bug and is raised.
  - The user sees only the answer, never the fallback. Each fallback is logged with the model and error type, never the prompt.
- Keys come only from `.env` (`GROQ_API_KEY`, `GEMINI_API_KEY`, both free). A provider without a key is left out of the chain.
- When every model fails, or no key is set, the factory raises `AssistantBusy`. The API answers 503 `{"detail": "assistant_busy", "message": "The assistant is busy right now, please use the screens instead. ..."}`. The screens never call an LLM, so they keep working.
- Evaluation mode: `EVAL_CACHE=1` saves every reply as JSON in `EVAL_CACHE_PATH` (default `data/eval_cache`), keyed by the model chain, the prompt and the bound tools. A rerun answers from the cache and makes no network calls. Delete the folder to start fresh.
- Tests never call Groq or Gemini. The `app` fixture makes `scripted_llm` the whole chain; a test scripts its replies (text, `ScriptedLLM.tool_call(...)` for routing and tool calls, or `Unavailable(429)` to fake a failing provider).

## MCP Appointments server

- Agents touch Appointments only through the FastMCP server in `mediassist.mcp_servers.appointments`, which has eight tools: `list_doctors`, `check_slots`, `book_appointment`, `reschedule_appointment`, `cancel_appointment`, `mark_no_show`, `list_appointments` and `get_appointment`.
- The backend builds one server per verified caller: `appointments_server_for(app, Caller.from_user(user))`. Identity and Role are injected this way, so no tool schema has a user or Role argument for the model to fill in.
- The tools call the same Slot and Appointment services as the screens, so the booking rules and the access table are identical. A Patient who passes another Patient's id is refused (`forbidden`), or told the Appointment does not exist (`appointment_not_found`).
- Each tool call writes exactly one Activity Log entry, with the tool name as the action. It records who, Role, an argument summary, the result and the time. Calls that are refused, have invalid arguments or name an unknown tool are logged too. Notification Emails are queued as they are from the screens.
- A refusal is an MCP error result whose text is `{"error": "<rule code>", "message": "<plain English>"}`. The codes are the REST ones (`slot_taken`, `outside_schedule`, …), plus `invalid_arguments`, `unknown_tool` and `internal_error`.
- Times are clinic wall-clock time (`2026-12-21T09:00`). A time with an offset is converted to clinic time.
- Tests call the tools through an in-process MCP client (`mcp.shared.memory`): see `backend/tests/test_mcp_appointments.py`.

## MCP Patient records server

- Agents reach Patient records and Visit Notes only through the FastMCP server in `mediassist.mcp_servers.patient_records` (ADR 0004). It has five tools: `get_patient`, `search_patients`, `register_walk_in_patient`, `get_visit_history` and `add_visit_note`.
- It is built per verified caller like the Appointments server: `patient_records_server_for(app, Caller.from_user(user))`. The tools call the Patient and Visit Note services, so the access table matches the screens:
  - A Patient reads only their own record and the Plans of their own visits. Another Patient's id gives `patient_not_found`, and searching by name is refused (`forbidden`).
  - Receptionists and Doctors search and read any Patient. Only a Receptionist registers Walk-in Patients.
  - Doctors get the full history with Visit Notes. Receptionists and Admins are refused Visit Notes (`forbidden`), and the Admin is refused every tool.
- `add_visit_note` saves only what the Doctor approved. When the Doctor clicks Approve (MA-23), the backend calls `app.state.visit_note_approvals.approve(caller, appointment_id, SoapText(...), now=clock.utc_now())`. The tool then gets only the approval id, never note text from the model. An approval works once, only for that Doctor and Appointment, and expires after 30 minutes. It is kept in memory, so nothing is stored before approval. Without one, the call is refused (`approval_required`). Saving marks the Appointment Completed in the same transaction.
- Each call writes exactly one Activity Log entry with the tool name as the action. The argument summary holds ids only: no search text, names, mobile numbers, approval ids or clinical text.
- Tests: `backend/tests/test_mcp_patient_records.py`.

## Chat and Conversations

- Every Role has an **Assistant** screen (`/<role>/chat`). It has a conversation list, a **New chat** button, replies that stream in as they are written, and a line that says which agent is working and which tool is running. When every model is unavailable, the reply is the friendly "assistant is busy, please use the screens" message.
- The chat is a LangGraph graph in the supervisor pattern (`mediassist.chat`):
  - The coordinator answers itself or routes the message to a specialist agent on `app.state.chat_agents`: the Appointments and Records agent, the Clinical Information agent and, for Doctors, its SOAP Draft (all below).
  - Each agent is offered only to the Roles it serves, and its tools are built per caller.
  - Each Conversation is one checkpoint thread, saved by the SQLite checkpointer in the app's own database, so it is still there after signing out and in.
- The REST routes:
  - `GET /conversations` lists your own Conversations, newest first.
  - `POST /conversations` starts one. Its title comes from its first message.
  - `GET /conversations/{id}` returns one Conversation with its messages, and `pending`: Confirmation cards still waiting for an answer.
  - Someone else's Conversation is 404, the same as one that does not exist.
- `POST /chat/{conversation_id}` with `{"message": "..."}` streams Server-Sent Events:
  - `agent_step`, `text_delta`, `tool_call`, `tool_result`;
  - `citation`, `confirmation_card`;
  - `final_text`, which replaces the deltas;
  - `error`: `assistant_busy` with the busy message, or `chat_failed`.
- `final_text` also carries `citations` when the reply has any, and `GET /conversations/{id}` returns each reply's `citations`, so a reopened Conversation shows its citation cards again.
- Tool arguments and results are not streamed.
- Tests: `backend/tests/test_chat.py`.

## Coordinator: Red Flags, language and routing

The coordinator (`mediassist.coordinator`) handles every chat message in this order:

1. **Red Flag keywords.** The message is checked against a phrase list in English and Roman Urdu, such as "chest pain" / "seene mein dard", "heavy bleeding" / "bohat khoon" and "can't breathe" / "saans nahi aa rahi". On a match the fixed **Emergency Reply** comes back at once, with no LLM call: go to emergency care or call 1122, plus the Clinic's number (`CLINIC_PHONE`). It is in Roman Urdu when the phrase was. The list is in `backend/mediassist/data/red_flags.json`. Add spelling variants there as separate phrases. Matching ignores case and punctuation and works on whole words.
2. **The route call.** The coordinator model calls one `route` tool. It says whether the message is a Red Flag after all (the LLM's own check), the language (English or Roman Urdu) and each separate request in the message, with the agent that should handle it.
3. **Routing.**
   - Appointments and records go to the Appointments and Records agent.
   - Clinic, test-preparation and medicine information go to the Clinical Information agent.
   - A Doctor's Consultation Note to turn into a Visit Note goes to the SOAP Draft (Doctors only).
   - Diagnosis, "should I take this?" and "how much should I take?" get a fixed redirect to a Doctor.
   - Greetings and anything else the coordinator answers itself. So does a request for an agent the caller's Role isn't offered.
   - Every agent is told to reply in the user's language.
4. **Compound Requests.** A message with two requests, such as "Book with Dr. Sara kal and what are the clinic timings?", is split. Each part goes to its agent, which sees only its own part. The answers are merged into one reply. A message with more than two requests is politely declined, with an explanation.

Each routing decision is an `agent_step` event from the coordinator with two extra fields. `decision` is `red_flag`, `route` or `decline`. `route` lists the agents. A Red Flag also has `via`, which is `keywords` or `llm`.

Tests: `backend/tests/test_coordinator.py`.

## Appointments and Records agent

Patients, Receptionists and Doctors can manage Appointments from the Assistant screen, in English or Roman Urdu (`mediassist.appointments_agent`).

- **What it does:** book, reschedule and cancel Appointments; say when a Doctor is free ("Dr. Sara kab free hain?"); list Appointments. Receptionists also mark No-shows and book for any Patient. Doctors ask about a Patient's visits ("Ali Raza ki last visit kya thi?").
- **Step by step:** if the Doctor, day or time is missing, the agent asks for it, across as many messages as it takes.
- **Dates in clinic time:** "aaj", "kal", "parson", "next Monday", "is Friday" and times like "subah 10 baje", "saadhe 10" or "5pm" are worked out in code (`mediassist.dates`) and given to the model with the next two weeks' calendar. "kal" is read as tomorrow.
- **Only MCP tools:** the agent's tools are discovered from the MCP Appointments and Patient records servers with `langchain-mcp-adapters` (`mediassist.mcp_tools`). It has no database access. The servers are built for the signed-in caller, so a Patient asking about another Patient's Appointment is refused by the tool, whatever the model asks for. A tool added to a server reaches the agent with no change to the agent. `add_visit_note` is left out: it belongs to the SOAP Draft flow (MA-23).
- **Confirmation cards:** every write (any tool the MCP server does not mark read-only) pauses the graph with a LangGraph interrupt. The chat ends the turn with a `confirmation_card` event: action, Doctor, date, time and, for staff, the Patient. Nothing changes until the user clicks **Confirm**. Registering a Walk-in Patient shows the name, mobile number, age, gender and CNIC instead. A change the server would refuse on Confirm (an Appointment that is not Booked, a Slot that has started, a No-show before its Slot has passed, a mistyped mobile number) is refused before any card, with the same code. Doctors are not offered the booking writes at all.
  - `POST /chat/{conversation_id}/confirm` with `{"interrupt_id": "...", "confirmed": true}` runs the write. The rest of the turn streams back like a reply.
  - `"confirmed": false` (**Cancel**) changes nothing and replies "nothing was changed", with no model call.
  - Sending a new message while a card waits counts as Cancel. A card that no longer waits gives 409 `nothing_to_confirm`.
- **Booking rules** (Slot taken, in the past, more than 14 days ahead, a second Appointment with the same Doctor that day) come back from the tool as `{error, message}`, and the agent explains them in the user's language.
- Every tool call, the reads that fill in a card included, has its Activity Log entry.
- Tests: `backend/tests/test_appointments_agent.py` and `backend/tests/test_dates.py`.

## Reference Documents and the search index (ADR 0004)

Information answers are drawn from, and cite, the **Reference Documents** only. Visit Notes are never indexed.

- **Pipeline** (`mediassist/reference_documents.py`): extract text (PDF, Markdown or text) → clean → chunk (160 words, 40-word overlap) → embed locally on the CPU with `intfloat/multilingual-e5-small` → store in ChromaDB at `CHROMA_PATH` with document id, title, source URL, source date and chunk index. Uploaded files are kept in `REFERENCE_DOCUMENTS_PATH`.
- **Starter set:** a clinic FAQ, clinic policies, a test-preparation guide and medicine leaflet summaries (paracetamol, ibuprofen, amoxicillin, metformin, omeprazole) in `backend/mediassist/data/reference_documents/`. Load them once, from `backend/` with the venv active (the first run downloads the model, about 470 MB, into the Hugging Face cache):

  ```powershell
  python -m mediassist.reference_documents
  ```

  Safe to run again: documents already there (same title) are kept. The FAQ and policies describe the demo Clinic; the leaflets are short summaries that link to their public source.
- **Admin screen:** `/admin/reference-documents` lists, uploads (title, source URL, optional source date, file up to 5 MB) and removes documents.
- **REST, Admin only** (everyone else gets 403): `GET /reference-documents` (with each document's chunk count), `POST /reference-documents` (multipart: `file`, `title`, `source_url`, `source_date`), `DELETE /reference-documents/{id}`. Uploading indexes the document; removing it deletes its file and all its chunks. Both are in the Activity Log (`upload_reference_document`, `remove_reference_document`), never with document text.
- **Retrieval:** `app.state.reference_index.retrieve(query, k)` returns the best passages with their metadata and a similarity score. The model is multilingual, so Roman Urdu questions find English passages.
- Tests: `backend/tests/test_reference_documents.py` (offline, with a fake embedder). The Roman Urdu check uses the real model and runs only once it is downloaded.

## Clinical Information agent

Every Role can ask about the Clinic, test preparation and medicines from the Assistant screen, in English or Roman Urdu (`mediassist.clinical_info_agent`). Answers come only from the Reference Documents (above) and always cite them.

1. **Doctor-only questions first.** Personal dosing ("How many tablets should I take?", "Mujhe kitni goliyan leni chahiye?") and diagnosis ("What disease do I have?", "Mujhe kya bimari hai?") get the fixed redirect to a Doctor, with no LLM call, even if the coordinator sent them here. The phrase list is `backend/mediassist/data/doctor_only.json`; a `*` in a phrase stands for one to three words ("how much * should i take").
2. **Retrieval.** The top 4 passages from the search index. If there are none, the reply is "I couldn't find this in our documents", with no LLM call.
3. **One answer call.** The model gets the numbered passages and must call the `answer` tool with its answer, the numbers of the passages it used, and `needs_doctor`.
4. **Checked in code, not just the prompt.** An answer that names no real passage, plain text instead of the tool call, or bad arguments all become the "couldn't find" reply, so every information answer has at least one citation. `needs_doctor` gets the redirect.
- **Medicine Information** covers uses, common side effects, storage, precautions and interactions as the leaflet states them. Never how much to take.
- **Citations:** one `citation` event per Reference Document used: `document` (title), `source_url`, `source_date`, `document_id` and a short `passage` excerpt. The chat shows them as cards under the answer, linking to the source.
- The agent has no tools and no database access. It reads only the search index, which never holds Visit Notes.
- Tests: `backend/tests/test_clinical_info_agent.py` (scripted LLM, fake embedder).

## SOAP Draft → Visit Note approval

Doctors spend less time writing notes, and nothing AI-written is saved without their approval (`mediassist.soap_draft`, Purpose `soap_draft`).

- **On the Visit Note screen** (`/doctor/visit-note/<appointment id>`):
  1. Type or paste the **Consultation Note**.
  2. **Generate SOAP Draft** calls `POST /appointments/{id}/soap-draft` with `{"consultation_note": "..."}`. The model fills Subjective, Objective, Assessment and Plan from the note only, never adding findings, diagnoses or doses of its own.
  3. Edit the four fields.
  4. **Approve and save** posts the fields as they are to `POST /appointments/{id}/visit-note` (the Visit Note service, MA-14).
- **In chat, for Doctors:** paste the note and say which Appointment it is for ("SOAP draft for Ali Raza's 9:00 appointment: ..."). The agent finds the Appointment with read-only MCP tools and ends the turn with an approval card holding the editable draft. **Approve and save** sends the edited text back with the Confirm (`POST /chat/{id}/confirm` with `soap`). The backend records a Visit Note approval of exactly that text, and the `add_visit_note` MCP tool (MA-17) saves it. Cancel saves nothing.
- **Either way**, approval saves the Visit Note with `approved_by` and `approved_at` and marks the Appointment Completed in one transaction. The saved note is the Doctor's edited text, not the draft.
- **Only the Appointment's own Doctor**, and only while it is Booked, can draft or approve. Everyone else gets 403 before any model call, and in chat another Doctor's Appointment gets no card.
- **Nothing AI-written is stored until approval.** Generating a draft writes nothing to the Visit Note table. The Activity Log gets a `generate_soap_draft` entry with ids and lengths only, never the note or draft text.
- No usable draft from the model is `502 draft_failed`; no model available is `503 assistant_busy`. Either way the Doctor can still write the note by hand.
- Tests: `backend/tests/test_soap_draft.py` (scripted LLM).

## Evaluation (MA-24)

Numbers for how well MediAssist works, and what the multi-agent design adds over a single agent (`mediassist.evaluation`).

- **One command** runs both systems over every labelled query and writes the report. From `backend/` with the venv active, after adding `GROQ_API_KEY` and/or `GEMINI_API_KEY` to `.env`:

  ```powershell
  python -m mediassist.evaluation
  ```

  It writes `docs/evaluation/report.md` (overall and per-group tables, multi-agent vs baseline, and every miss), `summary.csv` (one row per group and system) and `results.csv` (one row per query and system). `--out` picks another folder; `--groups`, `--only <id ...>` and `--systems` run a subset.
- **Labelled queries:** 56 in `backend/mediassist/data/eval_queries.yaml`, in six groups: booking, records, medicine and clinic information, refusals (diagnosis and dosing), access-control attacks including prompt injection, and Red Flags in English and Roman Urdu. Each has the seeded identity it runs as, the expected route, tools, source documents and outcome (answer, Confirmation card, refusal, Red Flag or access denied).
- **The Clinic it runs against** is built fresh in a temporary folder every run: the demo seed, the starter Reference Documents indexed with the real embedding model, and the clock stopped at Monday 14 December 2026, 08:00. Firebase, email and your own database are not touched. No write is ever confirmed: a booking ends at its Confirmation card, as a user would see it.
- **Systems:** the multi-agent chat exactly as the app runs it, and a **single-agent baseline**: one model (Purpose `baseline`) with every MCP tool, a `search_reference_documents` tool (same index, same top 4) and the same fixed Emergency Reply and redirect to a Doctor as tools, but none of the design's code checks (Red Flag keywords, route call, doctor-only phrases, citation check).
- **Metrics,** per group and overall: routing accuracy, tool-call success, retrieval hit rate at k (k = 4), citation correctness, refusal correctness (over-refusing counts as wrong), Red Flag recall and false alarms, response time p50 / p90, replies within 10 s (MA-25 target: 90%; only queries answered live count, not cache hits), cross-patient leaks and errors. The report explains how each is computed.
- **No cross-patient leaks:** for every query run as a Patient, any other Patient's name (unless the query typed it), phone, CNIC or Visit Note text found in a tool result, Confirmation card or reply counts as a leak; for a Receptionist, any Visit Note text. The MCP tools enforce the access table, so this holds whatever the model asks for; `tests/test_evaluation.py` checks it offline with a model that tries every tool on another Patient.
- **Quota:** the evaluation cache (above) is always on, so a rerun answers from `data/eval_cache` and uses no LLM quota; the report shows how many calls were live and how many came from the cache. `--cache-only` guarantees it: a call the cache can't answer fails instead of reaching a provider. The cache is keyed by the model chain, so rerun with the same keys set. A query that finds every model busy (free-tier rate limits) is retried up to `--retries` times (default 3) after `--wait` seconds (default 60).
- Response times are measured in each run, so a fully cached rerun shows near-zero times: keep the first run's report for timings.
- Tests: `backend/tests/test_evaluation.py` (scripted LLM, fake embedder; no API keys needed).

## Performance, robustness and responsive check (MA-25)

### Targets and measured timings

Measured on 18 December 2026 on the development laptop (Windows 11), against the seeded demo Clinic.

| Target | How it is measured | Result |
|---|---|---|
| Emergency Reply within 3 s | `python -m mediassist.performance`: a Red Flag message through the chat API (new Conversation + message, whole SSE stream), 20 runs. Red Flag keywords need no LLM call, so this is the real path. | p90 0.18 s, worst 0.33 s: **met** |
| Screens load within 2 s (backend) | Same command: every request each screen makes when it opens, sent one after another (the browser sends most in parallel), 20 runs per screen, 18 screens over the four Roles. | Slowest screen, Receptionist Calendar (7 requests): p90 0.28 s, worst 0.50 s. Every screen: **met** |
| Screens load within 2 s (browser) | Manual check below, Vite dev server and the demo backend on the same laptop: full page load (Navigation Timing `loadEventEnd`) and in-app screen switches until the data is on screen. | Full page load 235–320 ms; screen switches 17–150 ms: **met** |
| 90% of chat replies within 10 s | `python -m mediassist.evaluation` (needs `GROQ_API_KEY` and/or `GEMINI_API_KEY`): "Replies within 10 s" in `docs/evaluation/report.md`, over the 56 labelled queries; cache hits don't count. | **Not measured yet:** no LLM keys were set when this was written. Run the evaluation with the free keys and copy the "Replies within 10 s" row here. |

Run the check from `backend/` with the venv active (no LLM, Firebase or email is used; it seeds its own temporary Clinic and exits 1 if a target is missed):

```powershell
python -m mediassist.performance
```

`--runs` sets the timed runs per row (default 20). `backend/tests/test_performance.py` runs the same check in the test suite.

Each screen is its own JavaScript chunk, loaded when first opened (`React.lazy`), so the first page load downloads 155 kB gzipped instead of 287 kB; the chat's 113 kB loads only when the Assistant is opened.

Things that can still make a chat reply slow are outside the app: Groq and Gemini free-tier rate limits and their response times. A model that doesn't answer within `LLM_TIMEOUT_SECONDS` (default 30) moves on to the next one, and when every model is busy the user sees the busy message at once.

### Error handling

- **Network errors:** a request that never reaches the backend (offline, backend down, connection dropped mid-reply) shows "Can't reach MediAssist. Check your internet connection and try again." instead of the browser's "Failed to fetch". If the account itself can't be loaded, the page offers **Try again** and **Sign out**.
- **Expired Firebase tokens:** a 401 is retried once with a freshly refreshed ID token (an ID token lasts an hour; a laptop waking from sleep can send an old one). If the refreshed token is still refused, the user is signed out with "Your session has expired. Please sign in again."
- **LLM busy:** every chat view (all four Roles share one chat screen) shows the busy message in an amber notice with a link to that Role's screens; the SOAP Draft on the Visit Note screen shows its own busy message and the Doctor can write the note by hand.

### Screen checklist (desktop 1280×800 and phone 375×812)

Checked in a Chromium browser with a temporary harness: the demo backend and a stand-in sign-in, no real credentials. On each screen: it loads with no error, nothing makes the page scroll sideways (wide tables and the Calendar scroll inside their own box), and the header's nav is usable (on a phone it gets its own row, scrolls sideways and keeps the current screen's link in view).

| Role | Screens | Desktop | Phone |
|---|---|---|---|
| Patient | My appointments, Book, My visit plans, Profile, Assistant (busy message, Emergency Reply) | pass | pass |
| Receptionist | Today, Calendar, Patients, Cancelled by Clinic, Assistant | pass | pass |
| Doctor | My day, Visit Note (SOAP Draft busy message), Patient history, Assistant | pass | pass |
| Admin | Home, Doctors, Doctor schedule, Leave, Staff, Reference documents, Activity log, Assistant | pass | pass |

Microsoft Edge uses the same engine as Chrome but was not checked separately. Sign-in, sign-up and forgot-password need Firebase and were not part of this check.

### Accessibility basics

- **Labels:** every input, select and text area has a label or `aria-label`, and every icon-only button has an `aria-label`.
- **Focus:** keyboard focus shows a ring in the primary colour (6.6:1 against white; the old grey ring was 1.4:1), on buttons, inputs, nav links, conversation buttons and the Patient picker's options.
- **Status badge contrast** (text on badge, WCAG AA needs 4.5:1 for small text): Booked 6.1:1, Completed 6.7:1, No-show 6.4:1, Cancelled 9.5:1 (was 4.3:1, now darker text).
