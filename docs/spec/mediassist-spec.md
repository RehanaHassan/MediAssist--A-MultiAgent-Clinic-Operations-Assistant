# Spec: MediAssist prototype

Status: implemented (MA-01 … MA-26) · Written 2026-12-14 from the grilling session, updated 2026-12-18 for the changes listed under [Changes during implementation](#changes-during-implementation) · Vocabulary: [GLOSSARY.md](../../GLOSSARY.md) · Decisions: [docs/adr](../adr)

## Problem Statement

Small clinics handle repetitive work by hand:
- booking, rescheduling and cancelling **Appointments** over the phone or at the desk
- digging through paper for a **Patient**'s past visits
- answering the same questions about timings, fees, test preparation and medicines
- writing up visit notes.

This takes **Staff** time, causes double bookings and missed follow-ups, and patients wait for simple answers. Large hospitals have IT systems for this work; a small **Clinic** with 3–5 **Doctors** usually has nothing, and can't pay for one.

## Solution

MediAssist is a web app where each person signs in and gets the screens for their **Role**, plus one chat assistant.

- **Patients** book, reschedule and cancel their own **Appointments**, see the **Plan** from past visits, and ask clinic and **Medicine Information** questions in English or Roman Urdu.
- **Receptionists** manage every **Appointment**, register **Walk-in Patients** and mark **No-shows**.
- **Doctors** see their day and any **Patient**'s history. They turn a **Consultation Note** into a **SOAP Draft**, approve it, and it is saved as the **Visit Note**.
- **Admins** manage **Staff**, **Doctors**, **Weekly Schedules**, **Leave**, **Reference Documents** and the **Activity Log**.

The chat runs on cooperating agents:
- a **Coordinator**, which detects **Red Flags**, splits **Compound Requests**, routes each part and merges the replies
- an **Appointments and Records agent**, which works only through MCP tools
- a **Clinical Information agent**, which answers from the **Reference Documents** with citations
- for **Doctors**, a **SOAP Draft** agent, which turns a **Consultation Note** into a draft for the Doctor to approve.

Every change to an **Appointment** needs a **Confirmation** click. Every clinical decision stays with the **Doctor**. The system never diagnoses or prescribes, and everything it uses is free.

## User Stories

### Signing in and accounts
1. As a new Patient, I want to sign up with email and password, so that I can book Appointments online.
2. As a new Patient, I want to sign up with my Google account, so that I don't need another password.
3. As any user, I want to sign in and land on the screens for my Role, so that I only see what applies to me.
4. As a Patient, I want self-sign-up to always make me a Patient, so that nobody can make themselves a Doctor or Admin.
5. As a Patient, I want to complete my profile (name, phone, age, gender) after signing up, so that the Clinic can contact me.
6. As a Patient, I want to edit my name, phone, age and gender, so that my details stay correct.
7. As a Staff member, I want to reset my password through a "Forgot password" email, so that I can change the password the Admin gave me.
8. As any user, I want to sign out, so that the next person on a shared computer can't use my account.

### Booking and managing Appointments (Patient)
9. As a Patient, I want to ask "Dr. Sara kab free hain?" (when is Dr. Sara free?), so that I can see free Slots without calling the Clinic.
10. As a Patient, I want to book an Appointment by chat, in English or Roman Urdu, so that booking feels like talking to the front desk.
11. As a Patient, I want relative dates like "kal" (tomorrow) or "next Monday" understood correctly, so that I don't have to type exact dates.
12. As a Patient, I want the assistant to ask for missing details (doctor, day, time) over several messages, so that I can book step by step.
13. As a Patient, I want a confirmation card (Doctor, date, time, with Confirm/Cancel) before anything is booked, so that nothing happens by mistake.
14. As a Patient, I want to be told when a Slot is taken, in the past, more than 14 days ahead, or would give me a second Appointment with the same Doctor that day, so that I understand why booking failed.
15. As a Patient, I want to reschedule a Booked Appointment to another Slot, so that I keep my Appointment when my plans change.
16. As a Patient, I want to cancel a Booked Appointment any time before its Slot starts, so that the Slot is freed for someone else.
17. As a Patient, I want a "My Appointments" screen with upcoming and past Appointments and their status, so that I can check them without the chat.
18. As a Patient, I want to book, reschedule and cancel from the screens too, so that I can work without the chat when it is busy.
19. As a Patient, I want an email when an Appointment is Booked, Rescheduled or Cancelled, so that I have a record.
20. As a Patient, I want a reminder email the day before my Appointment, so that I don't forget it.
21. As a Patient, I want a cancellation email saying the Clinic cancelled, when my Doctor goes on Leave, so that I know to rebook.

### Patient information and safety
22. As a Patient, I want to ask about clinic timings, fees, location and what to bring, so that I get answers at any hour.
23. As a Patient, I want to ask how to prepare for a test (e.g. fasting before a blood test), so that I arrive ready.
24. As a Patient, I want to ask what a medicine is for, its common side effects, storage and precautions, so that I understand my medicines.
25. As a Patient, I want every information answer to show which Reference Document it came from, so that I can trust it.
26. As a Patient, I want the assistant to say it doesn't know when the documents don't cover my question, so that it never makes things up.
27. As a Patient, I want questions like "should I take this?" or "what do I have?" redirected to a Doctor, so that I don't act on unsafe advice.
28. As a Patient describing chest pain, heavy bleeding or difficulty breathing, I want an immediate Emergency Reply with 1122 and the Clinic's number, so that I get urgent help instead of an appointment.
29. As a Patient, I want replies in the language I wrote in (English or Roman Urdu), so that I understand them.
30. As a Patient, I want one message to handle both a booking and a question, so that I don't have to split my request.
31. As a Patient, I want a "My Visit Plans" screen with the date, Doctor and Plan of each past visit, so that I remember what to do next.
32. As a Patient, I want to be unable to see any other Patient's Appointments or Visit Notes, so that my own information is private too.

### Conversations
33. As any user, I want my Conversations saved, so that I can return to them after signing in again.
34. As any user, I want a "New chat" button, so that I can start a fresh topic.
35. As any user, I want to see which agent is working and which tools it is calling while it answers, so that I understand what the assistant is doing.
36. As any user, I want a friendly "assistant is busy" message when the AI services are unavailable, so that I know to use the screens instead.

### Receptionist
37. As a Receptionist, I want a "Today's Appointments" screen, so that I can manage the day at the desk.
38. As a Receptionist, I want to mark an Appointment No-show after its Slot has passed, so that attendance is recorded.
39. As a Receptionist, I want a Clinic Calendar of every Doctor's Slots and Appointments, so that I can find free times quickly.
40. As a Receptionist, I want to book, reschedule and cancel for any Patient, by chat or screen, so that I can help callers and walk-ins.
41. As a Receptionist, I want to register a Walk-in Patient without an email or login, so that patients who don't use the app can still be booked.
42. As a Receptionist, I want to edit any Patient's contact details, so that records stay correct.
43. As a Receptionist, I want a list of Appointments Cancelled by the Clinic, so that I can rebook those Patients.
44. As a Receptionist, I want to be blocked from reading Visit Notes, so that clinical information stays with Doctors.

### Doctor
45. As a Doctor, I want a "My Day" screen with today's Appointments, so that I know who is coming.
46. As a Doctor, I want to open any Patient's full history (Appointments and Visit Notes), so that I have context before a consultation.
47. As a Doctor, I want to ask the chat "Ali Raza ki last visit kya thi?" (what was Ali Raza's last visit?), so that I get history without clicking around.
48. As a Doctor, I want to type or paste a Consultation Note and get a SOAP Draft, so that I spend less time writing.
49. As a Doctor, I want to edit the SOAP Draft before approving it, so that the saved note is accurate.
50. As a Doctor, I want approving the SOAP Draft to save it as the Visit Note and mark the Appointment Completed, so that one action closes the visit.
51. As a Doctor, I want nothing AI-written saved without my approval, so that I stay responsible for the record.
52. As a Doctor, I want to look up medicine leaflet facts with citations, so that I can check details quickly.

### Admin
53. As an Admin, I want to add, edit and deactivate Doctors, so that the Clinic's list stays current.
54. As an Admin, I want to set each Doctor's Weekly Schedule, so that the correct Slots are bookable.
55. As an Admin, I want to give a Doctor Leave, and set clinic-wide holidays as Leave for all Doctors, so that nobody books when the Doctor is away.
56. As an Admin, I want a warning listing the Booked Appointments that Leave or deactivation would cancel, so that I know the impact before saving.
57. As an Admin, I want those Appointments Cancelled by the Clinic, the Patients emailed and the Appointments listed for the Receptionist, so that nobody is left uninformed.
58. As an Admin, I want to create Receptionist and Doctor accounts with an initial password, so that Staff can sign in.
59. As an Admin, I want to upload and remove Reference Documents and have the search index rebuilt, so that answers stay current.
60. As an Admin, I want to browse and filter the Activity Log, so that I can see who did what and when.
61. As an Admin, I want to be blocked from seeing any Patient's clinical information, so that my role stays operational.

### Evaluation (project owner)
62. As the project owner, I want an evaluation run over about 50 labelled test queries that reports each metric, so that I can show how well the system works.
63. As the project owner, I want the same queries run through a single-agent baseline, so that I can show what the multi-agent design adds.
64. As the project owner, I want LLM responses cached during evaluation runs, so that reruns don't use up free-tier quotas.

## Implementation Decisions

**Architecture**
- **Monorepo** with a Python backend (FastAPI) and a React frontend (Vite, TypeScript, Tailwind, shadcn/ui and the assistant-ui chat library; the Clinic Calendar is built by hand). It runs locally for the demo. (ADR 0002)
- **The backend exposes:**
  - a streaming chat endpoint, using Server-Sent Events. It streams events for agent steps, tool calls, citations, confirmation cards, the final text and errors.
  - REST endpoints for every screen: appointments, slots, patients, visit notes, staff, doctors, schedules, leave, reference documents, activity log, conversations and profile.
- **Screens and chat call the same domain services.** Business rules live in one place, and the screens keep working when the LLMs are down.

**Agents** (LangGraph, supervisor pattern)
- **Coordinator:**
  1. Runs the Red Flag check: a keyword list in English and Roman Urdu first, then the LLM's own classification.
  2. Detects language and intent, and splits a Compound Request into at most 2 parts.
  3. Routes each part to an agent.
  4. Merges the replies.
- **Appointments and Records agent:** acts only through MCP tools. It never gets database access directly.
- **Clinical Information agent:**
  - retrieves the top 4 passages from the Reference Documents and answers with citations
  - says it couldn't find the answer when the context is insufficient
  - refuses personal dosing advice and diagnosis.
  - **The safety rules are checked in code, not just the prompt.** A doctor-only phrase list (dosing, diagnosis) gets the redirect to a Doctor before any LLM call. An answer that cites no real passage becomes "couldn't find", so every information answer has a citation.
- **SOAP Draft** (Doctors only): turns a Consultation Note into Subjective, Objective, Assessment and Plan, from the note only. It runs from the Visit Note screen or in chat. It finds the Appointment with read-only MCP tools and ends with an approval card. The Visit Note is saved through `add_visit_note` only with a one-time approval of the Doctor's edited text.
- **Confirmation:** write actions pause the graph (LangGraph interrupt) and send a confirmation card. The tool call only runs after the person clicks Confirm.
- **Conversation state:** a LangGraph checkpointer in SQLite, with one thread per Conversation, owned by one user.

**LLM layer** (ADR 0001)
- One factory supplies every agent's chat model, with this fallback chain:
  1. Groq Llama 3.3 70B
  2. Groq Qwen3 32B
  3. Gemini Flash.
- If the whole chain fails, the chat returns the fixed "assistant is busy" message.
- Keys live in a gitignored `.env`.
- An evaluation mode caches responses.

**MCP servers** (FastMCP, Python SDK)
- **Appointments server:** list doctors, check slots, book, reschedule, cancel, mark No-show, list appointments, get appointment.
- **Patient records server:** get patient, search patients, register Walk-in Patient, get visit history, add Visit Note.
- **Every tool takes the caller's verified identity and Role**, injected by the backend, never chosen by the model. Each tool enforces:
  - the access table
  - the booking rules: 14-day window, no past Slots, no double booking, one Booked Appointment per Patient per Doctor per day, cancel or reschedule only before the Slot starts.
- **Agents find tools through the MCP client** (langchain-mcp-adapters), so new tools need no agent changes.
- **Every tool call writes an Activity Log entry:** who, Role, tool, arguments summary, result, time.

**Access table** (enforced in tools and REST, never by the model)

| Role | Appointments | Patient contact details | Visit Notes | Admin set-up |
|---|---|---|---|---|
| Patient | own only | own only | Plan of own only | none |
| Receptionist | all | all, editable | none | none |
| Doctor | all (read), own day | all | all, write own | none |
| Admin | none | none | none | all |

**Authentication** (ADR 0003)
- **Firebase Authentication** (free Spark plan) with email + password and Google sign-in. No email verification, no phone/SMS.
- **The backend verifies the Firebase ID token on every request** with firebase-admin, then looks up the user's Role and identity in SQLite by Firebase UID.
- **New accounts:**
  - self-sign-up always creates a Patient
  - the Admin creates Staff accounts through the Firebase Admin SDK
  - a setup script creates the first Admin and all seeded accounts.

**Data** (SQLite, single database)
- **Entities:**
  - User (Firebase UID, Role, active)
  - Patient (name, phone, age, gender, optional CNIC, optional email, walk-in flag, optional user link)
  - Doctor (name, specialty, active, user link)
  - Weekly Schedule entry (doctor, weekday, start, end)
  - Leave (doctor or all, start date, end date, reason)
  - Appointment (patient, doctor, slot start, status, cancelled-by, created/updated)
  - Visit Note (appointment, S/O/A/P text, approved by, approved at)
  - Conversation (owner, title, created)
  - Activity Log entry
  - Reference Document (title, source URL, source date, file)
  - Email outbox entry (appointment, type, status, attempts).
- **Slots are computed** from the Weekly Schedule minus Leave, in 15-minute steps, never stored.
- **Appointment Status lifecycle:**
  - Booked → Cancelled (by Patient or Clinic) | Completed (Visit Note saved) | No-show (Receptionist, after the Slot)
  - Reschedule changes the slot of a Booked Appointment and stays Booked.

**RAG** (ADR 0004)
- Reference Documents are cleaned, chunked, embedded locally and stored in ChromaDB with source metadata.
- **Embedding model:** a multilingual Sentence Transformers model, multilingual-e5-small.
- **Visit Notes are never indexed.**
- Uploading or removing a document rebuilds its chunks.

**Notifications**
- **Gmail SMTP** with an App Password from a new Gmail account made only for MediAssist (decided in Q31); its address and App Password live in `.env`, never in the repo.
- **Emails sent:** Booked, Rescheduled, Cancelled (states who cancelled), and a reminder the day before (sent by a scheduler while the backend runs).
- **Emails never contain clinical content.**
- **A failed send never blocks the Appointment change:** it is retried once, then logged. Walk-in Patients with no email are skipped.

**Seed data** (a setup script, using Faker with Pakistani names)
- 4 Doctors (General Physician, Paediatrician, Gynaecologist, Diabetologist), each with a Weekly Schedule
- 1 Receptionist and 1 Admin
- about 40 Patients, a few of them Walk-ins
- about 2 weeks of past Appointments with Visit Notes, plus upcoming Booked ones.

**Demo passwords:** one shared by all seeded Patients, one shared by all Doctors, and unique ones for the Receptionist and the Admin. They're read from `.env` and never committed. The README lists the demo accounts without passwords.

## Testing Decisions

**Good tests check external behaviour through the highest seam:** a request in, a response and database state out. They never touch agent internals or prompts.

**Seam 1: the backend HTTP API** (primary, used by almost every test)
- The test harness runs the FastAPI app against a temporary SQLite database, with three fakes:
  - a fake token verifier (pick any seeded identity)
  - a scripted fake LLM (decides the routing and tool calls)
  - a fake mailer (captures emails).
- **Covers:**
  - booking rules
  - the access table for every Role
  - status transitions
  - Leave cancellations and emails
  - Confirmation gating
  - the Red Flag keyword path
  - the busy fallback when the LLM fails
  - Visit Note approval
  - Activity Log entries.
- **Tool:** pytest + httpx test client.

**Seam 2: the evaluation harness** (real LLMs, used for quality, not pass/fail)
- About 50 labelled queries in six groups:
  - booking
  - records
  - medicine and clinic information
  - refusals (diagnosis and dosing)
  - access-control attacks, including prompt injection
  - Red Flags, in English and Roman Urdu.
- **Metrics:** routing accuracy, tool-call success, retrieval hit rate at k, citation correctness, refusal correctness, Red Flag recall, response time.
- **Baseline:** the same set runs against a single-agent baseline (one agent with all tools).

**Prior art:** none yet. This is a new project, so these tests set the pattern.

**The frontend** gets a manual check of the per-role screens on desktop Chrome/Edge and one phone-sized screen. No automated UI tests.

## Out of Scope

**Product features**
- Diagnosis, prescribing or any personal dosing advice.
- Real patient data. All data is synthetic.
- Multiple branches, rooms and variable Slot lengths.
- Dental clinics, small hospitals and other extensions.
- Phone/SMS sign-in, SMS reminders, email verification, and a welcome email for Staff.
- Linking a Walk-in Patient's record to a later self-sign-up, and account deletion.
- Changing a sign-in email.
- Automatic rebooking after Leave.
- Urdu script; Reference Documents are English only.

**Technical and testing**
- Cloud hosting. The demo runs locally; free hosting needs a different database approach.
- Running LLMs locally.
- Automated frontend tests.

## Further Notes

- **Decided (Q31, MA-09):**
  - a new, dedicated Gmail account sends the emails (set in `.env`)
  - seeded people (MA-04) get sample email addresses (e.g. `@example.com`), not "+name" addresses on the sending account; mail to them goes nowhere, and only real sign-ups receive emails.
- **Performance targets:**
  - 90% of chat replies within 10 s
  - the Emergency Reply within 3 s
  - screens load within 2 s.
- **Reminder emails** go out only while the backend is running.
- **The app needs internet access** for sign-in, the LLM APIs and email. Everything else is local.
- **The deadline is 19 December 2026.** (moved from 23 December on 2026-12-14)
- **Measured performance** (MA-25): the Emergency Reply and screen loads meet their targets. The README records the timings, and the evaluation report has the chat reply times.

## Changes during implementation

Decisions made while building, which change or add to the sections above:

- **SOAP drafting is its own agent** (MA-23), not part of the Clinical Information agent. The Clinical Information agent has no tools and reads only the search index. The SOAP Draft needs the Patient records MCP tools to find the Appointment and save the approved Visit Note. Keeping them apart keeps the information agent away from clinical records (ADR 0004).
- **Visit Note approval is a one-time token** (MA-17, MA-23). `add_visit_note` takes an approval id, never note text from the model. The approval works once, only for that Doctor and Appointment, expires after 30 minutes and is held in memory, so nothing AI-written is stored before approval.
- **More read-only MCP tools** (MA-16): `list_doctors`, `list_appointments` and `get_appointment`, so the agent can resolve "Dr. Sara" and "my 10 o'clock" without database access. Read-only tools need no Confirmation; every other tool does.
- **Relative dates are resolved in code** (MA-20). "kal", "parson", "next Monday" and "subah 10 baje" are worked out in clinic time and given to the model with the next two weeks' calendar, instead of leaving date arithmetic to the model.
- **Code checks back the prompts** (MA-19, MA-22). Red Flag keywords, a doctor-only phrase list and a citation check all run in code. The single-agent baseline (MA-24) leaves them out, to measure what they add.
- **A Compound Request with more than two parts is declined** with an explanation (MA-19), instead of handling only the first two parts.
- **Screens are loaded per route** (MA-25), and an expired Firebase token is refreshed and retried once before signing the user out.
