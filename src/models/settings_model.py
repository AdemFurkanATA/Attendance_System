"""
settings_model.py — Data-access layer for the settings (key-value) table.

Expected keys:
    absence_threshold         — integer as string, e.g. '3'
    admin_pin                 — hashed PIN string (empty = not yet set)
    language                  — 'en' or 'tr'
    google_credentials_path   — absolute file path to service-account JSON
"""

import sqlite3
from typing import Optional

from models.database import get_connection
from utils.logger import log_debug


def get_setting(key: str) -> Optional[str]:
    """
    Return the value for the given settings key, or None if not found.

    Args:
        key: The settings key to look up.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?;", (key,)
        ).fetchone()
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    """
    Insert or replace a key-value pair in the settings table.

    Args:
        key:   The settings key.
        value: The new value (always stored as TEXT).
    """
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?);",
            (key, value),
        )
    log_debug(f"Setting updated: {key!r}")


def get_all_settings() -> dict[str, str]:
    """Return all settings as a plain Python dict."""
    with get_connection() as conn:
        rows = conn.execute("SELECT key, value FROM settings;").fetchall()
    return {row["key"]: row["value"] for row in rows}


def load_google_credentials(scopes: list[str], credentials_path: Optional[str] = None):
    """Build Google ``Credentials`` from DB-stored JSON (preferred) or file path.

    Priority:
      1. Explicit *credentials_path* argument (if provided)
      2. ``google_credentials_json`` stored in the settings table (works on all PCs)
      3. ``google_credentials_path`` file on disk (legacy fallback)

    Returns:
        ``(creds, "")`` on success, or ``(None, error_message)`` on failure.
    """
    import json
    from pathlib import Path
    from google.oauth2.service_account import Credentials  # type: ignore[import]

    if credentials_path:
        if not Path(credentials_path).is_file():
            return None, f"Credentials file not found:\n{credentials_path}"
        return Credentials.from_service_account_file(credentials_path, scopes=scopes), ""

    raw_json = (get_setting("google_credentials_json") or "").strip()
    if raw_json:
        try:
            info = json.loads(raw_json)
            return Credentials.from_service_account_info(info, scopes=scopes), ""
        except Exception as exc:
            return None, f"Stored Google credentials JSON is invalid:\n{exc}"

    creds_path = (get_setting("google_credentials_path") or "").strip()
    if creds_path and Path(creds_path).is_file():
        return Credentials.from_service_account_file(creds_path, scopes=scopes), ""

    return None, (
        "Google credentials are not configured.\n"
        "Upload the service-account JSON in Settings → Google Credentials."
    )
