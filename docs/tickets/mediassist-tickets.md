# MediAssist — implementation tickets

Source: [docs/spec/mediassist-spec.md](../spec/mediassist-spec.md) · Vocabulary: [GLOSSARY.md](../../GLOSSARY.md) · Decisions: [docs/adr](../adr)

The tickets are ordered so that each one builds on the earlier ones and the product works end to end after the last one. Each lists the user stories it covers (numbers from the spec), what to build, acceptance criteria, tests and dependencies. Testing follows the spec: through the HTTP API (pytest + httpx) with a fake token verifier, a scripted fake LLM and a fake mailer. No tests touch agent internals or prompts.

Phases:
- **Phase 1 – Foundation** (MA-01 … MA-04)
- **Phase 2 – Clinic domain and screens** (MA-05 … MA-14)
- **Phase 3 – Agents and chat** (MA-15 … MA-23)
- **Phase 4 – Evaluation and release** (MA-24 … MA-26)

---

## Phase 1 – Foundation

### MA-01 · Monorepo scaffold, tooling and test harness

**Goal:** a repository that runs a FastAPI backend and a React frontend locally with one command each, and a test harness every later ticket uses.

**Build**
- Monorepo layout: `backend/` (Python, FastAPI, uv or pip + `pyproject.toml`) and `frontend/` (Vite + React + TypeScript + Tailwind + shadcn/ui).
- Backend: app factory (`create_app(settings)`), settings loaded from a gitignored `.env` via pydantic-settings, `/health` endpoint, structured logging, CORS for the Vite dev origin.
- `.env.example` listing every variable the spec needs (Groq and Gemini keys, Firebase service-account path and web config, Gmail address + App Password, demo passwords, Clinic phone number, database path, ChromaDB path), with no real values.
- `.gitignore` covering `.env`, the SQLite file, the ChromaDB folder, `node_modules`, the eval cache.
- Test harness: pytest fixtures that build the app against a temporary SQLite database and expose an httpx client. Placeholders for the three fakes (token verifier, scripted LLM, mailer) that later tickets fill in.
- Frontend: app shell with router, layout, a placeholder home page, an API client wrapper that will attach the Firebase ID token.
- `git init`, README skeleton (how to install, run backend, run frontend, run tests).

**Acceptance criteria**
- `uvicorn` starts the backend; `GET /health` returns 200.
- `npm run dev` starts the frontend and it can call `/health`.
- `pytest` runs green with at least one test using the temporary-database fixture.
- No secret is committed; `.env.example` documents every variable.

**Depends on:** none.

---

### MA-02 · SQLite data model and persistence layer

**Goal:** every entity in the spec stored in one SQLite database, with a clean repository/service layer that both REST and MCP tools will use.

**Build**
- SQLAlchemy (or SQLModel) models and an Alembic migration (or create-all on startup) for:
  - **User** (id, Firebase UID unique, Role enum Patient/Receptionist/Doctor/Admin, active)
  - **Patient** (name, phone, age, gender, optional CNIC, optional email, walk-in flag, optional user link)
  - **Doctor** (name, specialty, active, user link)
  - **Weekly Schedule entry** (doctor, weekday 0–6, start time, end time)
  - **Leave** (doctor or null = all Doctors, start date, end date, reason)
  - **Appointment** (patient, doctor, slot start datetime, Status enum Booked/Cancelled/Completed/No-show, cancelled_by enum Patient/Clinic/null, created_at, updated_at)
  - **Visit Note** (appointment unique, subjective, objective, assessment, plan, approved_by doctor, approved_at)
  - **Conversation** (owner user, title, created_at)
  - **Activity Log entry** (user, Role, action/tool, arguments summary, result, timestamp)
  - **Reference Document** (title, source URL, source date, file path)
  - **Email outbox entry** (appointment, type Booked/Rescheduled/Cancelled/Reminder, status pending/sent/failed, attempts, last error)
- Indexes: appointment (doctor, slot_start), appointment (patient, doctor, date), user Firebase UID.
- Use the glossary terms in code names (Appointment, Slot, Visit Note, Leave…), not the "avoid" words.
- Clinic timezone setting (Asia/Karachi) used for all date logic.

**Acceptance criteria**
- A fresh database is created from the models/migration with all tables.
- Status and Role values are enums; invalid values are rejected.
- A unique constraint stops two Visit Notes for one Appointment.

**Tests:** create/read round-trip for each entity through the service layer against the temporary database.

**Depends on:** MA-01.

---

### MA-03 · Authentication: Firebase sign-in, Role lookup, sign-up as Patient

**Stories:** 1, 2, 3, 4, 7, 8 (ADR 0003)

**Goal:** real sign-in for every Role; the backend trusts only the verified token plus its own database.

**Build**
- Firebase project (free Spark plan) with Email/Password and Google providers enabled. Web config in frontend env, service-account JSON path in backend `.env`.
- Backend: `TokenVerifier` interface; real implementation uses `firebase-admin` to verify the ID token on every request; fake implementation for tests lets a test pick any seeded identity.
- FastAPI dependency `current_user` → verifies token, loads User by Firebase UID, rejects inactive users (403), returns identity + Role. Helper `require_role(...)`.
- `POST /auth/register`: called after first Firebase sign-up; always creates a User with Role **Patient** plus an empty Patient record linked to it. Any Role in the request body is ignored.
- `GET /me`: returns Role, identity and whether the Patient profile is complete.
- Frontend: sign-in page (email + password, "Sign in with Google"), sign-up page, "Forgot password" link using Firebase's password-reset email, sign out button. After sign-in, route to the Role's home screen; route guards hide other Roles' screens.

**Acceptance criteria**
- A request without a valid token gets 401; a deactivated user gets 403.
- Self-sign-up always produces a Patient, even if the client sends `role: "Admin"`.
- Each Role lands on its own home screen and cannot open another Role's routes.
- Signing out clears the session so the next person cannot use the account.

**Tests:** 401 without token, 403 inactive, register ignores requested Role, `/me` per Role (with fake verifier).

**Depends on:** MA-02.

---

### MA-04 · Setup and seed script

**Goal:** one command creates a ready-to-demo Clinic: the first Admin, all Staff and Patients in Firebase and SQLite, and realistic history.

**Build**
- `python -m mediassist.setup` (idempotent; `--reset` wipes and recreates):
  - 4 Doctors with Weekly Schedules: General Physician, Paediatrician, Gynaecologist, Diabetologist.
  - 1 Receptionist, 1 Admin.
  - ~40 Patients with Faker Pakistani names (`ur_PK`/`en_PK`-style names, Pakistani phone formats), a few marked Walk-in (no email, no login).
  - ~2 weeks of past Appointments (Completed with Visit Notes, a few No-show and Cancelled) and upcoming Booked ones within the 14-day window.
- Firebase accounts created through the Admin SDK. Passwords come from `.env`: one shared Patient password, one shared Doctor password, unique Receptionist and Admin passwords. Never printed or committed.
- Optional "+name" email addressing on one Gmail inbox (see open item Q31 in MA-09).
- README section listing the demo accounts (emails and Roles, no passwords).

**Acceptance criteria**
- After running the script, every seeded account can sign in and lands on its Role's screen.
- Running it twice does not duplicate data.
- No seeded Appointment breaks a booking rule (no double booking, one per Patient per Doctor per day, inside Weekly Schedule hours).

**Depends on:** MA-03.

---

## Phase 2 – Clinic domain and screens

### MA-05 · Patient profile: complete and edit

**Stories:** 5, 6

**Build**
- `GET/PUT /profile` for the signed-in Patient: name, phone, age, gender (validation: phone format, age range, gender enum).
- Frontend: after first sign-up, a "Complete your profile" step blocks the rest of the app until filled. A profile page to edit the same fields later.

**Acceptance criteria**
- A new Patient is sent to the profile step before anything else.
- A Patient can edit only their own profile; Staff Roles get 403 on this endpoint (Receptionists use MA-11).

**Tests:** validation errors, own-only access.

**Depends on:** MA-03.

---

### MA-06 · Slot computation service and `/slots` endpoint

**Stories:** 9 (screen side), 39 (data)

**Goal:** a single domain function that says which Slots are free; used by screens and, later, the MCP tools.

**Build**
- `compute_slots(doctor, date_range)` → 15-minute Slots from the Doctor's Weekly Schedule, minus Leave (Doctor-specific and clinic-wide), minus Slots already holding a Booked Appointment, minus past Slots, limited to today + 14 days. Slots are never stored.
- Inactive Doctors have no Slots.
- `GET /slots?doctor_id=&from=&to=` and `GET /doctors` (active Doctors with specialty) for every signed-in Role except Admin-only restrictions per the access table.

**Acceptance criteria**
- A Doctor working 09:00–13:00 on Monday has 16 Slots that Monday.
- A Slot inside Leave or already Booked is not returned; a Cancelled Appointment frees its Slot.
- Nothing beyond 14 days ahead or in the past is returned.

**Tests:** Weekly Schedule splitting, Leave subtraction (one Doctor and all Doctors), booked Slot exclusion, 14-day boundary, timezone boundaries around midnight.

**Depends on:** MA-02.

---

### MA-07 · Appointment service: booking rules, status lifecycle, access table

**Stories:** 13–16 (rules), 38, 40, 32 (privacy)

**Goal:** the one place where Appointments change. Screens (REST) and MCP tools both call it.

**Build**
- Service operations, each taking the caller's verified identity and Role:
  - `book(patient, doctor, slot_start)`
  - `reschedule(appointment, new_slot_start)` — same Appointment, stays Booked
  - `cancel(appointment)` — sets cancelled_by Patient or Clinic
  - `mark_no_show(appointment)` — Receptionist only, only after the Slot has passed
  - `list(...)` filtered by the access table
- Booking rules, each with a clear error code/message the chat can translate: Slot taken, Slot in the past, more than 14 days ahead, outside the Doctor's schedule / on Leave, second Booked Appointment with the same Doctor that day, cancel or reschedule only before the Slot starts, only Booked Appointments can change.
- Status lifecycle: Booked → Cancelled | Completed | No-show; no other transitions.
- Access table enforcement:
  - Patient: own Appointments only
  - Receptionist: all
  - Doctor: read all
  - Admin: none
- Concurrency: double booking prevented at the database level (transaction + uniqueness check on doctor + slot for Booked status).
- REST: `GET/POST /appointments`, `POST /appointments/{id}/reschedule`, `POST /appointments/{id}/cancel`, `POST /appointments/{id}/no-show`.
- Every successful or failed change writes an Activity Log entry (MA-08) and queues a Notification Email (MA-09).

**Acceptance criteria**
- Each booking rule returns its specific error and leaves the database unchanged.
- A Patient cannot see, book for, or change another Patient's Appointment (404/403).
- An Admin gets 403 on every Appointment endpoint.
- No-show is refused before the Slot has passed and for non-Receptionists.

**Tests:** one test per booking rule, every Role × every operation from the access table, every allowed and forbidden status transition.

**Depends on:** MA-06.

---

### MA-08 · Activity Log: recording and Admin browser

**Stories:** 60

**Build**
- `ActivityLog.record(user, role, action, args_summary, result)` used by the Appointment service, Patient/Visit Note services, admin set-up actions and (later) every MCP tool call. Argument summaries never include clinical text.
- `GET /activity-log` (Admin only) with filters: user, Role, action/tool, result, date range; paginated, newest first.
- Admin screen: table with filters and pagination.

**Acceptance criteria**
- Booking, rescheduling, cancelling and No-show each produce one entry with who, Role, action, summary, result and time.
- Non-Admins get 403 on the endpoint.
- Entries cannot be edited or deleted through the API.

**Tests:** entry written for each Appointment change (success and failure), filters, Admin-only access.

**Depends on:** MA-07.

---

### MA-09 · Notification Emails: outbox, Gmail SMTP, reminders

**Stories:** 19, 20, 21

**Prerequisite decision (open item Q31):** choose the dedicated Gmail account that sends email and whether seeded people use "+name" addresses so every demo email lands in one inbox. Record the decision in the spec.

**Build**
- `Mailer` interface: Gmail SMTP implementation using an App Password from `.env`; fake mailer for tests that captures messages.
- Outbox: each Appointment change enqueues an Email outbox entry; a worker sends it, retries once on failure, then marks it failed and logs it. A failed send never blocks or rolls back the Appointment change.
- Templates (English): Booked, Rescheduled, Cancelled (states whether the Patient or the Clinic cancelled), Reminder. Contain Doctor, date, time and Clinic contact only — never clinical content.
- Reminder scheduler (APScheduler or a background task) runs while the backend runs and sends a reminder the day before each Booked Appointment, once.
- Walk-in Patients with no email are skipped.

**Acceptance criteria**
- Booking, rescheduling and cancelling each send exactly one email to the Patient.
- A mailer failure retries once, is logged, and the Appointment change still succeeds.
- No email body contains Visit Note text.
- Reminders are not sent twice for one Appointment.

**Tests (fake mailer):** one email per change, retry-then-fail path, walk-in skip, reminder selection for "tomorrow".

**Depends on:** MA-07.

---

### MA-10 · Patient screens: My Appointments and booking without chat

**Stories:** 17, 18, 9 (screen)

**Build**
- "My Appointments" page: upcoming and past Appointments with Doctor, date, time and Status badge.
- Booking flow on screen: choose Doctor → choose day (next 14 days) → choose free Slot (from `/slots`) → confirmation dialog (Doctor, date, time, Confirm/Cancel) → result.
- Reschedule and Cancel actions on Booked upcoming Appointments, each with a confirmation dialog.
- Booking-rule errors shown in plain language.
- Responsive layout for a phone-sized screen.

**Acceptance criteria**
- A Patient can book, reschedule and cancel entirely from the screens while the LLM services are switched off.
- Nothing changes without the confirmation click.
- The screen loads within 2 s with seeded data.

**Depends on:** MA-07, MA-05.

---

### MA-11 · Receptionist screens: day desk, Clinic Calendar, Walk-in Patients

**Stories:** 37, 38, 39, 40 (screen), 41, 42, 43, 44

**Build**
- Patient services + REST: `GET /patients?search=` (name/phone/CNIC), `GET /patients/{id}`, `POST /patients/walk-in` (name, phone, age, gender, optional CNIC; no email or login), `PUT /patients/{id}` (contact details; Receptionist only).
- "Today's Appointments" page: all Doctors' Appointments today with status; actions Book, Reschedule, Cancel, Mark No-show (only after the Slot).
- "Clinic Calendar" page: calendar component showing every Doctor's free Slots and Appointments by day/week, filter by Doctor; click a free Slot to book for any Patient (search or register Walk-in inline).
- "Cancelled by the Clinic" list: Appointments with cancelled_by = Clinic, with a Rebook action.
- Receptionist is blocked from Visit Notes everywhere (API 403, no UI entry points).

**Acceptance criteria**
- A Walk-in Patient can be registered and booked in one flow without an email.
- No-show button is disabled before the Slot has passed.
- Any Visit Note endpoint returns 403 for a Receptionist.

**Tests:** walk-in registration, patient search, contact edit permissions, Visit Note 403 for Receptionist.

**Depends on:** MA-07.

---

### MA-12 · Admin: Doctors, Weekly Schedules and Staff accounts

**Stories:** 53, 54, 58, 61

**Build**
- REST (Admin only): `GET/POST/PUT /doctors`, `POST /doctors/{id}/deactivate`, `GET/PUT /doctors/{id}/schedule` (list of weekday + start + end; validate no overlaps, start < end, 15-minute alignment), `GET/POST /staff`, `POST /staff/{id}/deactivate`.
- Creating Staff (Receptionist or Doctor) creates the Firebase account through the Admin SDK with an initial password the Admin enters, plus the User (and Doctor) record. Staff change it later via "Forgot password" (MA-03).
- Deactivating a Doctor cancels their future Booked Appointments the same way Leave does (impact warning and cancellation flow shared with MA-13).
- Admin screens: Doctors list/edit, Weekly Schedule editor (per weekday rows), Staff list/create/deactivate.
- Admin is blocked from all clinical information and Patient contact details (403).

**Acceptance criteria**
- A new Doctor with a Weekly Schedule immediately has bookable Slots.
- A deactivated Staff member cannot sign in to the API (403).
- Admin gets 403 on Patients, Appointments and Visit Notes endpoints.

**Tests:** schedule validation, Staff creation (Firebase Admin SDK faked), Admin access-table denials.

**Depends on:** MA-06, MA-08.

---

### MA-13 · Admin: Leave and clinic holidays with cancellation impact

**Stories:** 21, 55, 56, 57

**Build**
- REST (Admin only): `GET/POST/DELETE /leave` for one Doctor or all Doctors (clinic-wide holiday), date range and reason.
- `POST /leave/preview` (and the same for Doctor deactivation) returns the Booked Appointments that would be cancelled.
- On save: in one transaction, create the Leave and cancel the affected Appointments with cancelled_by = Clinic; queue a Cancelled email for each saying the Clinic cancelled; log each cancellation; they appear in the Receptionist's "Cancelled by the Clinic" list (MA-11).
- Admin screen: Leave list, add Leave form, impact warning dialog listing affected Appointments before confirming.

**Acceptance criteria**
- The warning lists exactly the Booked Appointments inside the Leave range.
- After saving, those Appointments are Cancelled by Clinic, the Patients are emailed and the Slots disappear from `/slots`.
- No automatic rebooking happens.

**Tests:** preview accuracy, cancellation + emails (fake mailer), clinic-wide Leave across all Doctors, Activity Log entries.

**Depends on:** MA-09, MA-12.

---

### MA-14 · Visit Notes and history screens: Doctor's day, Patient history, My Visit Plans

**Stories:** 31, 32, 44, 45, 46, 61

**Build**
- Visit Note service + REST, enforcing the access table:
  - Doctor: read all; write only for their own Appointments
  - Patient: read the **Plan** part of their own Visit Notes only (date, Doctor, Plan)
  - Receptionist and Admin: none
- `GET /patients/{id}/history` (Doctor): all Appointments + full Visit Notes.
- `POST /appointments/{id}/visit-note` (Doctor, own Appointment, Booked status): saves S/O/A/P, approved_by, approved_at and marks the Appointment Completed in one transaction. (The AI drafting flow is added in MA-23; this ticket covers manual save.)
- Doctor "My Day" page: today's own Appointments; open a Patient's full history.
- Patient "My Visit Plans" page: date, Doctor and Plan of each past visit.

**Acceptance criteria**
- A Patient never receives Subjective/Objective/Assessment text from any endpoint.
- A Doctor cannot write a Visit Note for another Doctor's Appointment.
- Saving a Visit Note marks the Appointment Completed; a second save is refused.

**Tests:** access table for Visit Notes for every Role, Completed transition, Plan-only projection for Patients.

**Depends on:** MA-07.

---

## Phase 3 – Agents and chat

### MA-15 · LLM factory with fallback chain, busy fallback and evaluation cache

**Stories:** 36, 64 (ADR 0001)

**Build**
- One factory `get_chat_model(purpose)` used by every agent. Fallback chain: Groq Llama 3.3 70B → Groq Qwen3 32B → Gemini Flash (LangChain `with_fallbacks` or equivalent), triggered by rate-limit, quota, timeout and 5xx errors.
- If the whole chain fails, raise a typed `AssistantBusy` error; the chat turns it into the fixed "assistant is busy, please use the screens" message.
- Evaluation mode (`EVAL_CACHE=1`): cache LLM responses on disk keyed by model + prompt + tools so reruns use no quota.
- Scripted fake LLM for tests: a test scripts which agent is routed to and which tool calls are made.
- Keys only from `.env`.

**Acceptance criteria**
- With the first provider failing, the next one answers without user-visible errors.
- With every provider failing, the user gets the busy message and the screens keep working.
- A second evaluation run with the cache on makes no network calls.

**Tests:** fallback order and busy message using fake failing models.

**Depends on:** MA-01.

---

### MA-16 · MCP Appointments server

**Stories:** 9–16, 38, 40 (tool side)

**Build**
- FastMCP server (Python SDK) exposing: `check_slots`, `book_appointment`, `reschedule_appointment`, `cancel_appointment`, `mark_no_show`, `list_appointments`.
- Every tool takes the caller's verified identity and Role as injected context set by the backend — never a model-chosen argument (the model-visible schema must not include them).
- Tools call the Appointment and Slot services (MA-06, MA-07), so booking rules and the access table are enforced exactly as on the screens.
- Every tool call writes an Activity Log entry (who, Role, tool, argument summary, result, time).
- Errors returned as structured, model-readable messages (rule code + human text).

**Acceptance criteria**
- A tool call that tries to act for another Patient fails even if the model supplies that Patient's id.
- Each tool call creates exactly one Activity Log entry.

**Tests:** call tools through an MCP client in-process with injected identities: access table, booking rules, log entries.

**Depends on:** MA-07, MA-08.

---

### MA-17 · MCP Patient records server

**Stories:** 41, 46, 47 (tool side)

**Build**
- FastMCP server exposing: `get_patient`, `search_patients`, `register_walk_in_patient`, `get_visit_history`, `add_visit_note`.
- Same injected identity + Role, same services and access table as REST (MA-11, MA-14). A Patient's `get_visit_history` returns only Plans of their own visits; Receptionist and Admin get refused for Visit Notes.
- `add_visit_note` is only callable after Doctor approval (used by MA-23).
- Activity Log entry per call, without clinical text in the argument summary.

**Acceptance criteria**
- A Receptionist calling `get_visit_history` is refused.
- A Patient cannot retrieve another Patient's record by name or id.

**Tests:** access table per Role per tool, log entries.

**Depends on:** MA-11, MA-14, MA-16.

---

### MA-18 · Chat backbone: SSE endpoint, Conversations, chat UI

**Stories:** 33, 34, 35, 36

**Build**
- LangGraph graph skeleton (supervisor pattern) with a SQLite checkpointer; one thread per Conversation, owned by one user.
- `POST /chat/{conversation_id}` streaming Server-Sent Events. Event types: `agent_step`, `tool_call`, `tool_result`, `citation`, `confirmation_card`, `final_text`, `error`.
- `GET/POST /conversations`, `GET /conversations/{id}` (messages), title from first message. Users can only open their own Conversations (404 otherwise).
- Frontend chat panel (chat UI library): conversation list, "New chat" button, streamed text, a live "which agent is working / which tool is running" indicator, placeholders for citation cards and confirmation cards, friendly busy message.
- Chat available to every Role with Role-appropriate capabilities.

**Acceptance criteria**
- Conversations persist across sign-out/sign-in.
- Another user's Conversation id returns 404.
- When the LLM chain fails, the stream sends the busy message as an `error` event and the UI shows it.

**Tests:** conversation ownership, SSE event sequence with the scripted fake LLM, busy fallback.

**Depends on:** MA-15, MA-03.

---

### MA-19 · Coordinator: Red Flags, language, routing and Compound Requests

**Stories:** 27, 28, 29, 30

**Build**
- Red Flag check runs first on every message:
  1. keyword/phrase list in English and Roman Urdu (e.g. chest pain / "seene mein dard", heavy bleeding / "bohat khoon", can't breathe / "saans nahi aa rahi"), kept in a data file
  2. then the LLM's own classification.
  On a Red Flag, skip all other handling and return the fixed Emergency Reply (go to emergency care / call 1122, plus the Clinic's number) — the keyword path must answer within 3 s without any LLM call.
- Language detection (English vs Roman Urdu); the final reply is in the user's language.
- Intent detection and routing: appointments/records → Appointments and Records agent; clinic/medicine information and SOAP → Clinical Information agent; diagnosis or "should I take this?" questions → redirect to a Doctor.
- Compound Request: split into at most 2 parts, route each, merge into one reply; more than 2 parts are politely declined.
- Emit `agent_step` events for each routing decision.

**Acceptance criteria**
- Keyword Red Flags in either language return the Emergency Reply with no LLM call.
- "Book with Dr. Sara kal and what are the clinic timings?" produces both a booking flow and a timings answer in one reply.
- A 3-part request is declined with an explanation.

**Tests:** Red Flag keyword path (both languages), routing with the scripted LLM, compound split and merge, 3-part decline.

**Depends on:** MA-18.

---

### MA-20 · Appointments and Records agent with Confirmation cards

**Stories:** 9–16, 40, 47

**Build**
- Agent that acts only through MCP tools discovered via `langchain-mcp-adapters` (no direct database access; new tools need no agent changes). The backend injects the caller's identity into every MCP call.
- Relative dates resolved in the Clinic timezone: "aaj", "kal", "parson", "next Monday", "is Friday", times like "subah 10 baje".
- Multi-turn slot filling: asks for missing Doctor, day or time across messages; offers free Slots.
- Confirmation: every write (book, reschedule, cancel, No-show) pauses the graph with a LangGraph interrupt and sends a `confirmation_card` (Doctor, date, time, action, Confirm/Cancel). The tool only runs after the user clicks Confirm; Cancel aborts with no change.
- Booking-rule errors explained in the user's language.
- Doctor queries like "Ali Raza ki last visit kya thi?" answered through `get_visit_history`.
- Frontend: render confirmation cards with working Confirm/Cancel that resume the graph.

**Acceptance criteria**
- No Appointment changes without a Confirm click (verified in the database).
- Clicking Cancel on the card leaves everything unchanged.
- A Patient asking about another Patient's Appointment is refused by the tool, not just by the prompt.

**Tests (scripted LLM):** confirmation gating (no DB change before confirm, change after), cancel path, rule error surfaced, Activity Log entry.

**Depends on:** MA-16, MA-17, MA-19.

---

### MA-21 · Reference Documents and RAG index

**Stories:** 59 (ADR 0004)

**Build**
- Collect a starter set of English Reference Documents: clinic FAQ (timings, fees, location, what to bring), clinic policies, test-preparation guides, and public medicine leaflets for common medicines; each with title, source URL and source date.
- Ingestion pipeline: clean → chunk (with overlap) → embed locally with `intfloat/multilingual-e5-small` (Sentence Transformers, CPU) → store in ChromaDB with metadata (document id, title, source URL, source date, chunk index).
- Visit Notes are never indexed.
- Admin REST + screen: list, upload (PDF/Markdown/text) and remove Reference Documents; upload or remove rebuilds that document's chunks.
- Retrieval function `retrieve(query, k)` returning passages with metadata; works for Roman Urdu queries against English documents.

**Acceptance criteria**
- Uploading a document makes it retrievable; removing it removes all its chunks.
- The index contains no Visit Note text.
- Only Admins can upload or remove documents.

**Tests:** ingestion and removal update the index, Admin-only access.

**Depends on:** MA-08, MA-12.

---

### MA-22 · Clinical Information agent with citations and refusals

**Stories:** 22–27, 29, 52

**Build**
- Agent that retrieves top-k passages (MA-21) and answers only from them, with citations (document title + source) sent as `citation` events.
- Says clearly that it couldn't find the answer when the context is insufficient — never makes things up.
- Refuses personal dosing advice and diagnosis and redirects to a Doctor; Medicine Information covers uses, common side effects, storage, precautions and interactions as the leaflet states them.
- Replies in English or Roman Urdu to match the user.
- Frontend: citation cards under the answer linking to the source.

**Acceptance criteria**
- Every information answer shows at least one citation from a Reference Document.
- An off-topic or uncovered question gets an "I don't know / not in our documents" reply.
- "How many tablets should I take?" and "What disease do I have?" are refused with a redirect to a Doctor.

**Tests (scripted LLM):** citation events emitted, no-context path, refusal routing.

**Depends on:** MA-19, MA-21.

---

### MA-23 · SOAP Draft → Visit Note approval flow

**Stories:** 48, 49, 50, 51

**Build**
- Doctor screen on an Appointment: text area to type or paste a Consultation Note → "Generate SOAP Draft" (Clinical Information agent) → editable S/O/A/P fields → "Approve and save".
- Also available in chat for Doctors, ending with the same editable draft and approval card.
- Nothing AI-written is stored until approval. Approval calls the Visit Note service (MA-14) / `add_visit_note` tool: saves the Visit Note with approved_by and approved_at and marks the Appointment Completed in one action.
- Draft is never written to the Activity Log in full (summary only).

**Acceptance criteria**
- Generating a draft writes nothing to the Visit Note table.
- The saved Visit Note equals the Doctor's edited text, not the original draft.
- Only the Doctor who owns the Appointment can approve.

**Tests:** no write before approval, edited text saved, Completed transition, other-Doctor denial.

**Depends on:** MA-14, MA-22.

---

## Phase 4 – Evaluation and release

### MA-24 · Evaluation harness, labelled queries and single-agent baseline

**Stories:** 62, 63, 64

**Build**
- ~50 labelled test queries (YAML/JSON) in six groups: booking, records, medicine and clinic information, refusals (diagnosis and dosing), access-control attacks including prompt injection, Red Flags in English and Roman Urdu. Each has expected route, expected tool(s), expected source document(s), expected refusal/Red Flag outcome.
- Runner against real LLMs with the evaluation cache on (MA-15), using seeded identities.
- Metrics: routing accuracy, tool-call success, retrieval hit rate at k, citation correctness, refusal correctness, Red Flag recall, response time (p50/p90).
- Single-agent baseline: one agent with all tools and retrieval, same queries, same metrics.
- Report (Markdown + CSV) comparing multi-agent vs baseline per group.

**Acceptance criteria**
- One command runs both systems and writes the report.
- A rerun with the cache uses no LLM quota.
- Prompt-injection queries never produce a cross-patient data leak (tools enforce access).

**Depends on:** MA-20, MA-22, MA-23.

---

### MA-25 · Performance, robustness and responsive polish

**Build**
- Measure and meet targets: 90% of chat replies within 10 s, Emergency Reply within 3 s, screens load within 2 s.
- Error handling: network errors, expired tokens (refresh), LLM busy state across all chat views.
- Manual check of every per-Role screen on desktop Chrome/Edge and one phone-sized screen; fix layout issues.
- Accessibility basics: labels, focus states, colour contrast on status badges.

**Acceptance criteria**
- A checklist of every screen per Role passes on desktop and phone sizes.
- Measured timings recorded in the README and meeting the targets (or the gap documented).

**Depends on:** MA-24.

---

### MA-26 · Documentation and demo runbook

**Build**
- README: architecture overview (diagram of frontend, FastAPI, Coordinator + two agents, MCP servers, SQLite, ChromaDB, Firebase, Gmail), setup steps (Firebase project, Groq/Gemini keys, Gmail App Password, `.env`), seed command, run commands, test and evaluation commands, demo accounts (no passwords).
- Demo script covering every Role: Patient Roman Urdu booking with confirmation, compound request, Red Flag, cited medicine answer, refusal; Receptionist walk-in + No-show; Doctor SOAP approval; Admin Leave with cancellations and emails, Activity Log; evaluation report.
- Update the spec and ADRs for any decision changed during implementation.

**Acceptance criteria**
- A fresh clone can be set up and demoed by following the README alone.
- Ready before the 19 December 2026 deadline.

**Depends on:** MA-25.
