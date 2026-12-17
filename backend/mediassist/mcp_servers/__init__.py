"""MCP servers: the only way an agent touches clinic data (MA-16, MA-17).

Each server is built for one verified caller. The backend makes the `Caller` from
the signed-in User and passes it in, so the caller's identity and Role never appear
in a tool's schema and the model cannot choose them.
"""

from mediassist.mcp_servers.appointments import appointments_server_for, build_appointments_server
from mediassist.mcp_servers.base import ToolRefusal
from mediassist.mcp_servers.patient_records import build_patient_records_server, patient_records_server_for

__all__ = [
    "ToolRefusal",
    "appointments_server_for",
    "build_appointments_server",
    "build_patient_records_server",
    "patient_records_server_for",
]
