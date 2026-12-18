# FastAPI + React instead of Streamlit

The proposal named Streamlit as the interface. We build a FastAPI backend and a React frontend (Vite, TypeScript, Tailwind, shadcn/ui) instead. MediAssist needs more than one chat box. It needs:
- streamed replies that show which agent is working
- citation cards
- confirm/cancel buttons before an appointment changes
- separate pages for appointments, patient records and admin set-up.

Streamlit's rerun-on-every-interaction model and fixed layouts make these awkward. The trade-off is more frontend work before the deadline (23 Dec when this was decided, moved to 19 Dec on 2026-12-14).
