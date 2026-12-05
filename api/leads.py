"""Lead validation, normalisation and SQLite storage.

Validation rules mirror the n8n workflow's "Validate & Normalize Lead"
node (``lead-capture-crm-ai-followup.json``):

- ``name``: required, trimmed, non-empty.
- ``email``: required, trimmed, lowercased, must match
  ``^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$``.
- ``interest`` (n8n): required in the workflow. In this API the lead's
  context comes from ``company`` and/or ``interest``; both are optional
  here so an agent can send a bare lead, but at least one of them makes
  the follow-up draft meaningfully personal.
- ``phone``: optional, trimmed.

The API accepts the fields an agent sends for a lead: ``name``,
``email``, ``company``, ``source`` (plus ``phone`` / ``interest`` for
compatibility with the n8n payload). Unknown fields are ignored.

Storage is a local SQLite file (``data/leads.db`` by default) — the v1
equivalent of the workflow's Google Sheets fallback (the workflow logs
to Sheets when HubSpot is not configured; here nothing external is
configured yet, so the lead and its draft are stored locally and
returned in the response). No email is sent in v1.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import datetime, timezone

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class ValidationError(Exception):
    """A lead failed validation; ``message`` is safe to return to the caller."""


def _str_field(payload: dict, name: str) -> str:
    value = payload.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"Field must be a string: {name}")
    return value.strip()


def validate_lead(payload: dict) -> dict:
    """Validate and normalise an incoming lead payload."""
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be a JSON object")

    name = _str_field(payload, "name")
    if not name:
        raise ValidationError("Missing required field: name")

    email = _str_field(payload, "email").lower()
    if not email:
        raise ValidationError("Missing required field: email")
    if not EMAIL_RE.match(email):
        raise ValidationError("Invalid email format")

    lead = {
        "name": name,
        "email": email,
        "company": _str_field(payload, "company") or None,
        "source": _str_field(payload, "source") or None,
        "phone": _str_field(payload, "phone") or None,
        "interest": _str_field(payload, "interest") or None,
    }
    return lead


def new_lead_id() -> str:
    return "lead_" + secrets.token_hex(8)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LeadStore:
    """SQLite-backed lead + error log."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS leads (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    company TEXT,
                    source TEXT,
                    phone TEXT,
                    interest TEXT,
                    follow_up_draft TEXT NOT NULL,
                    draft_source TEXT NOT NULL,
                    zc_request_id TEXT,
                    zc_agent_id TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stage TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def save_lead(self, *, lead_id: str, lead: dict, draft: str,
                  draft_source: str, zc_request_id: str | None,
                  zc_agent_id: str | None) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO leads
                (id, name, email, company, source, phone, interest,
                 follow_up_draft, draft_source, zc_request_id, zc_agent_id,
                 status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'captured', ?)
                """,
                (
                    lead_id,
                    lead["name"],
                    lead["email"],
                    lead["company"],
                    lead["source"],
                    lead["phone"],
                    lead["interest"],
                    draft,
                    draft_source,
                    zc_request_id,
                    zc_agent_id,
                    _now_iso(),
                ),
            )

    def get_lead(self, lead_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM leads WHERE id = ?", (lead_id,)
            ).fetchone()
        return dict(row) if row else None

    def log_error(self, stage: str, message: str) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO errors (stage, message, created_at) "
                    "VALUES (?, ?, ?)",
                    (stage, message[:1000], _now_iso()),
                )
        except sqlite3.Error:
            pass  # error logging must never break the request path
