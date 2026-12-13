# Firebase for sign-in only; roles and all clinic data in SQLite

MediAssist uses real logins through Firebase Authentication (free Spark plan, email + password and Google sign-in). Firebase only proves *who* someone is. The backend verifies the Firebase ID token on every request, then looks up that person's **Role** and identity in our own SQLite database. Every agent tool enforces access from that lookup, never from what the model says. All clinic data stays in SQLite, so the MCP servers own one database. That covers patients, staff, schedules, appointments, visit notes and the activity log. Every self-sign-up becomes a Patient. Staff accounts are created by an Admin, and the first Admin by a setup script.

## Considered Options

- **Persona switcher with no real login**: simpler, but rejected because the user wanted real accounts and patient self-sign-up.
- **Firebase custom claims for roles**: rejected because it needs the Admin SDK to set claims and splits role data from the rest of the clinic data.
- **Firestore for clinic data**: rejected because two databases would double the work and the proposal's MCP servers are built on SQLite.

## Consequences

The app needs internet access to sign in, even though everything else is local. Phone/SMS sign-in and email verification are left out because they cost money or slow down demos.
