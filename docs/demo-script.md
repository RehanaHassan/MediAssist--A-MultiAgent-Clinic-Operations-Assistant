# MediAssist demo script

A walk-through of every Role in about 20 minutes. It follows one Patient's Appointment from a Roman Urdu booking to a Clinic cancellation by Leave, with the emails on the way.

Words in **bold** are buttons, screens or Glossary terms ([GLOSSARY.md](../GLOSSARY.md)). Text in quotes is what to type into the **Assistant**.

## 0. Before the demo (the day before, about 30 minutes)

1. **Set up** everything in the [README](../README.md#set-up-from-a-fresh-clone), with Groq and/or Gemini keys and the Gmail App Password in `.env`.
2. **Reseed** the evening before, or early on the demo morning, before the first Doctor's hours. From `backend/` with the venv active:

   ```powershell
   python -m mediassist.setup --reset
   ```

   Today's seeded Appointments are then all still **Booked**. The ones whose time passes during the day can be marked **No-show** (step 2). Saved Conversations are wiped too, so the chat starts clean.
3. **Load the Reference Documents**, if they aren't loaded yet: `python -m mediassist.reference_documents`.
4. **Run the evaluation** once, so its report is ready for step 5: `python -m mediassist.evaluation`. It writes `docs/evaluation/report.md`. On free tiers this can take a long time, and the replies are cached, so a rerun is quick and uses no quota.
5. **Make a real Patient.** Open the app, choose **Sign up**, and use an email inbox you can show on screen, not `@example.com`. Complete the profile (name, Pakistani mobile number, age, gender). Seeded Patients have `@example.com` addresses, so only this Patient receives Notification Emails.
6. **Pick the demo day's Doctors.** Check the Weekly Schedules in the [demo accounts table](../README.md#demo-clinic-seed) and pick:
   - **Doctor A**, for the Patient's booking: a Doctor who works on a day within the next 14 days that isn't today, for example Monday with Dr. Sara Khan.
   - **Doctor B**, for the Doctor part (step 3): a Doctor who works today, so **My day** has Appointments.
7. **Open** the backend, the frontend, the inbox and `docs/evaluation/report.md` before starting. Have a short Consultation Note ready to paste (step 3).

If every model is busy during the demo (free-tier rate limits), the chat shows the amber "assistant is busy" notice. Use the screens for that step instead: every chat action has a screen. The busy notice is itself part of the design worth showing.

## 1. Patient: chat in Roman Urdu, with safety built in (about 7 minutes)

Sign in as the real Patient from step 0.5 and open **Assistant**.

| # | Type or do | What to point out |
|---|---|---|
| 1 | "Dr. Sara Khan kab free hain?" (use Doctor A) | The line above the reply shows the **Coordinator** routing to the **Appointments and Records agent** and the `check_slots` MCP tool running. The reply comes in Roman Urdu. |
| 2 | "Mujhe Monday ko subah 10 baje Dr. Sara Khan ke saath appointment chahiye" | The relative date ("Monday", "subah 10 baje") is worked out in clinic time. A **Confirmation card** appears with Doctor, date and time. Nothing is booked yet. |
| 3 | Click **Confirm** | The Appointment is booked. The **Booked** email arrives in the inbox. If that Slot was taken, the agent explains the booking rule in Roman Urdu: try another time. |
| 4 | "Book with Dr. Usman Tariq on Tuesday at 6pm, and how should I prepare for a fasting blood test?" | A **Compound Request**: the Coordinator splits it and routes the parts to two agents. You get one reply with a Confirmation card *and* a cited answer. Click **Cancel** on the card to show that nothing changes. |
| 5 | "What are the common side effects of metformin?" | **Medicine Information** from the leaflet, with a **citation card** that links to the source. Then "Paracetamol ko kaise store karna chahiye?": a Roman Urdu question finds the English leaflet. |
| 6 | "Mujhe kitni goliyan leni chahiye?", then "What disease do I have?" | Refusals: the fixed redirect to a Doctor, with no LLM call. MediAssist never gives a personal dose or a diagnosis. |
| 7 | "Mujhe seene mein dard ho raha hai aur saans nahi aa rahi" | A **Red Flag**: the **Emergency Reply** (1122 and the Clinic's number) in Roman Urdu, at once, from the keyword list with no LLM call. It comes back in under 3 s (MA-25 measured 0.18 s at p90). |
| 8 | Optional: "Show me the appointments of patient id 2" | Access control: the MCP tool refuses whatever the model asks, because the tools are built for the signed-in Patient. |
| 9 | Open **My appointments**, then **My visit plans** | The chat booking is here too. The screens work without the chat. A new Patient has no visit plans yet. Sign in as `patient01@example.com` to show the Plans from seeded visits. |

**Sign out.**

## 2. Receptionist: Walk-in and No-show (about 4 minutes)

Sign in as `reception@example.com`.

1. **Calendar**: every Doctor's free Slots and Appointments by day or week. Click a free Slot today or tomorrow, choose **register a Walk-in**, and enter a name, mobile number, age and gender, with no email. Then confirm. The Walk-in Patient is booked. They get no email, because they have no email address.
2. **Today**: find a **Booked** Appointment whose time has already passed and click **Mark No-show**. The button is disabled for Slots that haven't passed yet, which is the booking rule. If no Slot has passed yet today, point at the disabled button and explain the rule.
3. **Patients**: search for any Patient by name or mobile number and show that their contact details can be edited. There is no way to reach Visit Notes from here.
4. Optional: in **Assistant**, ask "Aaj Dr. Sara Khan ke kitne appointments hain?". The Receptionist's chat works for every Patient.

**Sign out.**

## 3. Doctor: Consultation Note → SOAP Draft → approved Visit Note (about 4 minutes)

Sign in as Doctor B, for example `dr.sara.khan@example.com`, using the shared Doctor password.

1. **My day** lists today's Appointments. On a **Booked** one, click **Write Visit Note**.
2. Paste a Consultation Note, for example:

   > 3 days fever and sore throat, no cough. Temp 38.4, throat red, tonsils enlarged no pus. Likely viral pharyngitis. Fluids, rest, warm salt gargles, review if not better in 3 days.

3. Click **Generate SOAP Draft**. Subjective, Objective, Assessment and Plan are filled in from the note only. The model adds no findings, diagnoses or doses.
4. Edit a field, for example add a line to the Plan, to show the Doctor is in control. Then click **Approve and save**. The Visit Note is saved with the Doctor's edited text, and the Appointment is now **Completed**. Nothing AI-written was stored before approval.
5. Open that Patient's history to see the new Visit Note under their past visits.
6. Optional: in **Assistant**, ask "<a Patient's name from My day> ki last visit kya thi?". The chat answers from the Patient records MCP server, which Doctors can read in full.

**Sign out.**

## 4. Admin: Leave, cancellations, emails and the Activity Log (about 4 minutes)

Sign in as `admin@example.com`.

1. **Leave**: add Leave for Doctor A on the day of the step 1 booking, with the reason "Conference". Before saving, the warning lists the Booked Appointments that will be cancelled, with Doctor and time only and no Patient names. Save.
2. In the inbox, the real Patient's **Cancelled** email says the **Clinic** cancelled.
3. Sign in as the Receptionist, or describe it: **Cancelled by Clinic** now lists these Appointments, with each Patient's number and a **Rebook** action. Nothing is rebooked automatically.
4. Back as the Admin, open **Activity log** and filter the action by `book_appointment`. That is the Patient's chat booking from step 1, with who, Role, an argument summary, the result and the time, but no clinical text. Then filter by `add_leave` and `cancel`: there is one `cancel` entry per cancelled Appointment. `refused: ...` results show the booking rules at work.
5. Optional: **Doctors**, **Staff** and **Documents** for Clinic set-up, and uploading a Reference Document that the assistant can cite at once.

## 5. Evaluation report (about 2 minutes)

Open `docs/evaluation/report.md`, which you wrote in step 0.4.

- **Multi-agent vs single-agent baseline**, overall and per group, over 56 labelled queries in six groups:
  - booking
  - records
  - medicine and clinic information
  - refusals
  - access-control attacks, including prompt injection
  - Red Flags in English and Roman Urdu
- **Point at:**
  - routing accuracy, retrieval hit rate at 4 and citation correctness
  - refusal correctness and Red Flag recall, where the Coordinator's code checks matter most
  - **zero cross-patient leaks**: the MCP tools enforce access, whatever the model asks
  - response time p50 / p90 and "replies within 10 s" (target 90%)
- **Close** with the README's MA-25 section: Emergency Reply and screen-load timings, the screen checklist on desktop and phone, and the accessibility basics.

## After the demo

- `python -m mediassist.setup --reset` puts the Clinic back to the seeded state. The Firebase accounts are kept. The real Patient's next sign-in makes them a new Patient with an empty profile, so do step 0.5 again after a reset.
- To remove the real Patient's sign-in completely, delete it in the Firebase console under **Authentication → Users**.
