"""
database.py — SQLite connection manager.

Responsibilities:
- Resolve the path to attendance.db (project root).
- Open connections with WAL journal mode enabled on every open.
- Initialise the full schema (6 tables) on first run.
- Provide a lightweight migration mechanism via a schema_version table.
"""

import json
import sqlite3
import os
import sys
import threading
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Generator

from utils.logger import log_info, log_error, log_debug, log_warning

# ── Thread-local connection cache ─────────────────────────────────────────────
_local = threading.local()

# ── Database file path ────────────────────────────────────────────────────────
def _get_app_dir() -> Path:
    """
    Return the folder that should contain persistent data files.

    - Frozen (.exe via PyInstaller): directory that contains the .exe file,
      so attendance.db and backups/ survive restarts and updates.
    - Development (plain .py):       project root (two levels above this file).
    """
    if getattr(sys, "frozen", False):
        # sys.executable is the .exe; its parent is the deploy folder.
        return Path(sys.executable).resolve().parent
    # src/models/database.py  →  parent.parent.parent = project root
    return Path(__file__).resolve().parents[2]


_APP_DIR = _get_app_dir()
DB_PATH: str = str(_APP_DIR / "attendance.db")
CLOUD_CONFIG_PATH: Path = _APP_DIR / "cloud_config.json"


# ── Cloud (Turso) configuration ───────────────────────────────────────────────

def load_cloud_config() -> dict[str, Any]:
    """Read ``cloud_config.json`` next to the app, or return disabled defaults."""
    default = {"enabled": False, "turso_url": "", "turso_token": ""}
    if not CLOUD_CONFIG_PATH.is_file():
        return default
    try:
        data = json.loads(CLOUD_CONFIG_PATH.read_text(encoding="utf-8"))
        return {
            "enabled": bool(data.get("enabled", False)),
            "turso_url": str(data.get("turso_url", "") or "").strip(),
            "turso_token": str(data.get("turso_token", "") or "").strip(),
        }
    except Exception as exc:
        log_warning(f"Failed to read {CLOUD_CONFIG_PATH}: {exc}")
        return default


def save_cloud_config(enabled: bool, turso_url: str, turso_token: str) -> None:
    """Persist Turso cloud settings to ``cloud_config.json``."""
    payload = {
        "enabled": bool(enabled),
        "turso_url": turso_url.strip(),
        "turso_token": turso_token.strip(),
    }
    CLOUD_CONFIG_PATH.write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )
    log_info(f"Cloud config saved (enabled={payload['enabled']}).")


def is_cloud_mode() -> bool:
    """Return True if Turso cloud mode is enabled and credentials are configured."""
    cfg = load_cloud_config()
    return bool(cfg["enabled"] and cfg["turso_url"] and cfg["turso_token"])


def upload_local_db_to_turso(
    local_db_path: str, url: str, token: str
) -> tuple[bool, str]:
    """Upload a local SQLite database file into the configured Turso database."""
    from models.turso_client import upload_sqlite_to_turso
    return upload_sqlite_to_turso(local_db_path, url, token, _ALL_DDL)

# ── Current schema version ────────────────────────────────────────────────────
_SCHEMA_VERSION = 4

# ── DDL statements ─────────────────────────────────────────────────────────────
_DDL_SCHEMA_VERSION = """
CREATE TABLE IF NOT EXISTS schema_version (
    version  INTEGER PRIMARY KEY
);
"""

_DDL_STUDENTS = """
CREATE TABLE IF NOT EXISTS students (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name      TEXT NOT NULL,
    last_name       TEXT NOT NULL,
    card_id         TEXT UNIQUE,
    created_at      TEXT NOT NULL,
    is_inactive     INTEGER NOT NULL DEFAULT 0,
    is_board_member INTEGER NOT NULL DEFAULT 0
);
"""

_DDL_SECTIONS = """
CREATE TABLE IF NOT EXISTS sections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL,
    level       TEXT NOT NULL,
    day         TEXT NOT NULL,
    time        TEXT NOT NULL
);
"""

_DDL_STUDENT_SECTIONS = """
CREATE TABLE IF NOT EXISTS student_sections (
    student_id  INTEGER NOT NULL REFERENCES students(id),
    section_id  INTEGER NOT NULL REFERENCES sections(id),
    PRIMARY KEY (student_id, section_id)
);
"""

_DDL_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id  INTEGER NOT NULL REFERENCES sections(id),
    date        TEXT NOT NULL,
    start_time  TEXT NOT NULL,
    end_time    TEXT,
    status      TEXT NOT NULL DEFAULT 'active'
);
"""

_DDL_ATTENDANCE = """
CREATE TABLE IF NOT EXISTS attendance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id),
    student_id  INTEGER NOT NULL REFERENCES students(id),
    status      TEXT NOT NULL,
    method      TEXT NOT NULL,
    timestamp   TEXT NOT NULL,
    UNIQUE (session_id, student_id)
);
"""

_DDL_SETTINGS = """
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""

_ALL_DDL = [
    _DDL_SCHEMA_VERSION,
    _DDL_STUDENTS,
    _DDL_SECTIONS,
    _DDL_STUDENT_SECTIONS,
    _DDL_SESSIONS,
    _DDL_ATTENDANCE,
    _DDL_SETTINGS,
]

# ── Default settings rows ─────────────────────────────────────────────────────
_DEFAULT_SETTINGS: list[tuple[str, str]] = [
    ("absence_threshold", "3"),
    ("admin_pin", ""),           # Empty means not yet configured; PIN dialog will prompt
    ("language", "en"),
    ("google_credentials_path", ""),
    ("google_credentials_json", ""),
    ("inactive_threshold", "3"),  # Consecutive absences before a student is marked inactive
]


def _get_raw_connection() -> Any:
    """
    Open a fresh database connection:
    - Turso (libSQL over HTTPS) when ``cloud_config.json`` has cloud mode enabled.
    - Local SQLite with WAL + foreign_keys otherwise.
    """
    cfg = load_cloud_config()
    if cfg["enabled"] and cfg["turso_url"] and cfg["turso_token"]:
        from models.turso_client import TursoConnection
        return TursoConnection(cfg["turso_url"], cfg["turso_token"])

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _get_cached_connection() -> Any:
    """Return the thread-local cached connection, creating it on first call.

    The connection is reused for the lifetime of the thread, eliminating the
    open/close overhead on every model call.  CustomTkinter runs on a single
    main thread so this effectively gives one long-lived connection.
    """
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = _get_raw_connection()
        _local.conn = conn
    return conn


def close_connection() -> None:
    """Close the thread-local connection.  Call once at application shutdown."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
        log_info("Thread-local DB connection closed.")


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    """Context manager that yields the thread-local SQLite connection.

    Commits on clean exit, rolls back on ``sqlite3.Error``.
    The connection is *not* closed on exit — it is kept alive for the thread.

    Usage::

        with get_connection() as conn:
            conn.execute("INSERT INTO ...")
    """
    conn = _get_cached_connection()
    try:
        yield conn
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        log_error(f"DB error — rolling back transaction: {exc}")
        raise
    # Note: no conn.close() — connection persists for thread lifetime


# Alias used by controllers that want explicit transaction semantics.
transaction = get_connection


def initialise_database() -> None:
    """
    Create all tables if they do not exist and seed default settings.
    Runs the schema migration if the stored version is older than current.
    Safe to call on every startup.
    """
    mode = "Turso Cloud" if is_cloud_mode() else f"local SQLite ({DB_PATH})"
    log_info(f"Initialising database: {mode}")
    conn = _get_cached_connection()
    try:
        # Fast path for Turso: batch DDL + default settings into 1 HTTP call
        if hasattr(conn, "execute_batch"):
            batch: list[tuple[str, tuple]] = [(ddl, ()) for ddl in _ALL_DDL]
            for key, value in _DEFAULT_SETTINGS:
                batch.append((
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?);",
                    (key, value),
                ))
            conn.execute_batch(batch)
            cursor = conn.cursor()
        else:
            cursor = conn.cursor()
            # Create all tables
            for ddl in _ALL_DDL:
                cursor.execute(ddl)

            # Seed default settings (INSERT OR IGNORE to avoid overwriting user data)
            for key, value in _DEFAULT_SETTINGS:
                cursor.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?);",
                    (key, value),
                )

        # Seed the version row only on a completely fresh database (no rows yet).
        # Always start at version 1 so _run_migrations can upgrade incrementally.
        # Using _SCHEMA_VERSION here caused duplicate rows when an older DB
        # already had version=1: the insert would add a second row (version=2),
        # and the subsequent UPDATE in _run_migrations would then violate the
        # UNIQUE constraint.
        if cursor.execute("SELECT COUNT(*) FROM schema_version;").fetchone()[0] == 0:
            cursor.execute("INSERT INTO schema_version (version) VALUES (1);")

        # Guard: if a previous bad startup left duplicate rows, collapse them to
        # the highest version so _run_migrations can work safely.
        row_count = cursor.execute("SELECT COUNT(*) FROM schema_version;").fetchone()[0]
        if row_count > 1:
            max_ver = cursor.execute("SELECT MAX(version) FROM schema_version;").fetchone()[0]
            cursor.execute("DELETE FROM schema_version;")
            cursor.execute("INSERT INTO schema_version (version) VALUES (?);", (max_ver,))
            log_info(f"Cleaned up {row_count} duplicate schema_version rows → kept v{max_ver}.")

        conn.commit()
        stored_ver = cursor.execute("SELECT version FROM schema_version;").fetchone()[0]
        log_debug(f"Schema initialised at version {stored_ver}.")

        # Run any pending migrations
        _run_migrations(cursor, conn)

    except sqlite3.Error as exc:
        conn.rollback()
        log_error(f"Schema initialisation failed: {exc}")
        raise


def _run_migrations(cursor: sqlite3.Cursor, conn: sqlite3.Connection) -> None:
    """
    Apply incremental schema migrations.
    """
    row = cursor.execute("SELECT version FROM schema_version;").fetchone()
    stored_version: int = row["version"] if row else 0

    if stored_version < 2:
        # v2: add is_inactive column to students table
        try:
            cursor.execute(
                "ALTER TABLE students ADD COLUMN is_inactive INTEGER NOT NULL DEFAULT 0;"
            )
            log_info("Migration v1→v2: added students.is_inactive column.")
        except Exception:
            pass  # Column already exists (e.g. fresh install ran the new DDL)

    if stored_version < 3:
        # v3: remove phantom duplicate sessions and consolidate attendance
        _migrate_v3_deduplicate_sessions(cursor, conn)

    if stored_version < 4:
        # v4: add is_board_member column to students table
        try:
            cursor.execute(
                "ALTER TABLE students ADD COLUMN is_board_member INTEGER NOT NULL DEFAULT 0;"
            )
            log_info("Migration v3→v4: added students.is_board_member column.")
        except Exception:
            pass  # Column already exists (e.g. fresh install ran the new DDL)

    if stored_version < _SCHEMA_VERSION:
        cursor.execute(
            "UPDATE schema_version SET version = ?;", (_SCHEMA_VERSION,)
        )
        conn.commit()
        log_info(f"Migrated schema from v{stored_version} → v{_SCHEMA_VERSION}.")


def _migrate_v3_deduplicate_sessions(
    cursor: sqlite3.Cursor, conn: sqlite3.Connection
) -> None:
    """
    Migration v2→v3: Remove phantom duplicate sessions.

    The old create_session() always stored today's date instead of the
    requested date, so get_or_create_session() kept creating new session
    rows for the same (section_id, date).  This migration:

    1. For every (section_id, date) group with >1 session, picks the
       OLDEST session id as the canonical one.
    2. Moves attendance records from duplicate sessions to the canonical
       session.  If both the canonical and a duplicate have a record for
       the same student, the most-recent one (by timestamp) wins and the
       other is deleted.
    3. Deletes the now-empty duplicate session rows.
    """
    try:
        # Find all (section_id, date) groups that have more than one session
        dup_groups = cursor.execute(
            """
            SELECT section_id, date, MIN(id) AS keep_id
            FROM   sessions
            GROUP  BY section_id, date
            HAVING COUNT(*) > 1;
            """
        ).fetchall()

        if not dup_groups:
            log_info("Migration v2→v3: no duplicate sessions found — nothing to do.")
            return

        total_sessions_removed = 0
        total_attendance_moved = 0
        total_attendance_deleted = 0

        for grp in dup_groups:
            sec_id   = grp["section_id"]
            date_str = grp["date"]
            keep_id  = grp["keep_id"]

            # Get all duplicate session ids (everything except the keeper)
            dup_rows = cursor.execute(
                """
                SELECT id FROM sessions
                WHERE  section_id = ? AND date = ? AND id != ?
                ORDER  BY id;
                """,
                (sec_id, date_str, keep_id),
            ).fetchall()
            dup_ids = [r["id"] for r in dup_rows]

            for dup_id in dup_ids:
                # For each attendance record on the duplicate session,
                # either move it to the keeper or delete it if the keeper
                # already has a record for that student.
                att_rows = cursor.execute(
                    "SELECT id, student_id, status, method, timestamp "
                    "FROM attendance WHERE session_id = ?;",
                    (dup_id,),
                ).fetchall()

                for att in att_rows:
                    # Does the keeper session already have a record for this student?
                    existing = cursor.execute(
                        "SELECT id, timestamp FROM attendance "
                        "WHERE session_id = ? AND student_id = ?;",
                        (keep_id, att["student_id"]),
                    ).fetchone()

                    if existing is None:
                        # No collision — move the record to the keeper session
                        cursor.execute(
                            "UPDATE attendance SET session_id = ? WHERE id = ?;",
                            (keep_id, att["id"]),
                        )
                        total_attendance_moved += 1
                    else:
                        # Collision — keep whichever has the latest timestamp
                        if att["timestamp"] > existing["timestamp"]:
                            # Duplicate's record is newer: delete keeper's, move dup's
                            cursor.execute(
                                "DELETE FROM attendance WHERE id = ?;",
                                (existing["id"],),
                            )
                            cursor.execute(
                                "UPDATE attendance SET session_id = ? WHERE id = ?;",
                                (keep_id, att["id"]),
                            )
                            total_attendance_moved += 1
                        else:
                            # Keeper's record is newer (or equal): delete dup's
                            cursor.execute(
                                "DELETE FROM attendance WHERE id = ?;",
                                (att["id"],),
                            )
                        total_attendance_deleted += 1

                # Delete the now-empty duplicate session row
                cursor.execute("DELETE FROM sessions WHERE id = ?;", (dup_id,))
                total_sessions_removed += 1

        conn.commit()
        log_info(
            f"Migration v2→v3: deduplicated {len(dup_groups)} session groups — "
            f"removed {total_sessions_removed} phantom sessions, "
            f"moved {total_attendance_moved} attendance records, "
            f"deleted {total_attendance_deleted} conflicting duplicates."
        )
    except sqlite3.Error as exc:
        conn.rollback()
        log_error(f"Migration v2→v3 FAILED (rolled back): {exc}")
        raise
