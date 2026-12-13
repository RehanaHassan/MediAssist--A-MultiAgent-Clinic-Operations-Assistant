# MediAssist

A multi-agent assistant that handles the routine administrative and informational work of a single small clinic, while every clinical decision stays with the **Doctor**.

## People and roles

**Role**:
The kind of user someone acts as in MediAssist, which decides what they may see and do. There are exactly four: **Patient**, **Receptionist**, **Doctor** and **Admin**.
_Avoid_: User type, account type, permission level

**Patient**:
A person registered with the **Clinic** who books **Appointments** and asks clinic or medicine questions about themselves only. A Patient either signs up themselves or is a **Walk-in Patient**.
_Avoid_: Customer, client, user

**Walk-in Patient**:
A **Patient** registered by the **Receptionist** who has no sign-in of their own, so the **Receptionist** books for them.
_Avoid_: Offline patient, guest, unregistered patient

**Staff**:
Everyone at the **Clinic** whose **Role** is **Receptionist**, **Doctor** or **Admin**. Staff can't sign themselves up; an **Admin** creates them.
_Avoid_: Employees, team, users

**Receptionist**:
Clinic staff who manage **Appointments** for every **Patient** but do not read clinical notes.
_Avoid_: Front desk, staff, operator

**Doctor**:
A clinician at the **Clinic** who sees **Patients** in their **Slots** and owns every clinical decision.
_Avoid_: Physician, consultant, provider

**Admin**:
The person who sets up and maintains the **Clinic** inside MediAssist: its **Staff**, **Doctors**, their **Weekly Schedules**, the **Reference Documents** and the review of the **Activity Log**. An Admin never sees clinical information.
_Avoid_: Superuser, manager, owner

## Clinic and scheduling

**Clinic**:
The single practice MediAssist serves: one location, three to five **Doctors**, no branches.
_Avoid_: Hospital, branch, practice

**Weekly Schedule**:
The recurring hours a **Doctor** works each week, which are divided into **Slots**.
_Avoid_: Roster, timetable, availability

**Leave**:
A day or period when a **Doctor** isn't working although their **Weekly Schedule** says they are. Clinic-wide holidays are **Leave** for every **Doctor** at once.
_Avoid_: Holiday, day off, absence

**Slot**:
A fixed 15-minute period in a **Doctor**'s **Weekly Schedule** that holds at most one **Appointment**.
_Avoid_: Time slot, opening, booking window

**Appointment**:
A **Patient**'s reservation of one **Slot** with one **Doctor**. It is always in exactly one **Appointment Status**.
_Avoid_: Booking, visit, consultation

**Appointment Status**:
Where an **Appointment** stands: **Booked**, **Cancelled**, **Completed** or **No-show**.
_Avoid_: State, stage

**Booked**:
An **Appointment** that holds its **Slot** and has not happened yet.
_Avoid_: Active, confirmed, scheduled

**Cancelled**:
An **Appointment** withdrawn before its **Slot** started, which frees that **Slot**. It is cancelled either by the **Patient** or by the **Clinic**, for example because the **Doctor** is on **Leave**.
_Avoid_: Deleted, void

**Completed**:
An **Appointment** the **Doctor** has seen, marked by the **Doctor** saving a **Visit Note** for it.
_Avoid_: Done, closed, attended

**No-show**:
An **Appointment** whose **Patient** did not come, marked by the **Receptionist** after its **Slot** has passed.
_Avoid_: Missed, absent

**Reschedule**:
Moving a **Booked** **Appointment** to a different **Slot**. It stays the same **Appointment**; it is not a cancellation plus a new booking.
_Avoid_: Rebook, move, change

**Confirmation**:
The explicit approval a person gives, by clicking, before an **Appointment** is booked, rescheduled or cancelled.
_Avoid_: Approval, consent, acknowledgement

## Clinical information

**Consultation Note**:
The **Doctor**'s raw, unstructured account of a consultation, which MediAssist turns into a **SOAP Draft**.
_Avoid_: Rough note, dictation, clinical note

**SOAP Draft**:
An AI-written summary of a **Consultation Note** in four parts (Subjective, Objective, Assessment, **Plan**). Nothing is saved from it until the **Doctor** approves it.
_Avoid_: Summary, AI note, generated note

**Visit Note**:
The **Doctor**-approved **SOAP Draft** saved against an **Appointment**, which marks that **Appointment** **Completed**.
_Avoid_: Clinical note, record, report

**Plan**:
The part of a **Visit Note** that tells the **Patient** what happens next. It is the only part of a **Visit Note** a **Patient** sees.
_Avoid_: Advice, instructions, follow-up

**Medicine Information**:
Facts about a medicine as its leaflet states them: uses, common side effects, storage, general precautions and interactions. It never includes advice to a particular person about whether or how much to take.
_Avoid_: Drug advice, prescription info, dosage advice

**Reference Document**:
A trusted document that MediAssist's answers are drawn from and cited against, such as a clinic FAQ, a clinic policy or a medicine leaflet.
_Avoid_: Knowledge base, source file, corpus

**Red Flag**:
A message describing symptoms that need urgent care, such as severe chest pain, heavy bleeding or difficulty breathing. A red flag replaces normal handling with a fixed **Emergency Reply**.
_Avoid_: Emergency, urgent case, alert

**Emergency Reply**:
The fixed, pre-written message sent in response to a **Red Flag**, telling the person to go to emergency care or call 1122, with the **Clinic**'s number.
_Avoid_: Emergency message, warning

## Talking to MediAssist

**Conversation**:
One saved chat thread between a signed-in person and MediAssist. It remembers its earlier turns and is visible only to that person.
_Avoid_: Chat, session, thread

**Compound Request**:
A single message that asks for two things handled by different agents, such as a booking plus a clinic question. MediAssist splits it, handles both parts and replies once. More than two parts are declined.
_Avoid_: Multi-intent message, combined query

**Notification Email**:
An email MediAssist sends a **Patient** about an **Appointment**. It contains no clinical information.
_Avoid_: Alert, reminder mail, message

## Oversight

**Activity Log**:
The permanent record of every action MediAssist's agents take on someone's behalf, including who asked for it.
_Avoid_: Audit trail, history, logs
