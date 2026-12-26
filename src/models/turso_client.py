"""
turso_client.py — Pure-Python Turso (libSQL) Hrana HTTP v2 client.

Provides drop-in replacements for ``sqlite3.Connection``, ``sqlite3.Cursor``,
and ``sqlite3.Row`` using Turso's ``/v2/pipeline`` HTTPS endpoint over
``requests.Session`` (keep-alive connection pooling, zero native binary
dependencies, PyInstaller-safe).

All Turso/network errors are raised as ``sqlite3.IntegrityError`` or
``sqlite3.OperationalError`` (subclasses of ``sqlite3.Error``) so existing
controllers handle them seamlessly.
"""

from __future__ import annotations

import base64
import sqlite3
import time
from typing import Any, Iterable, Optional, Sequence

import requests

from utils.logger import log_debug, log_error, log_info

_DEFAULT_TIMEOUT = 20  # seconds per HTTP request


# ── URL normalisation ─────────────────────────────────────────────────────────

def normalize_turso_url(raw_url: str) -> str:
    """Convert ``libsql://...`` or ``https://...`` to a ``/v2/pipeline`` URL."""
    url = raw_url.strip().rstrip("/")
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    elif url.startswith("wss://"):
        url = "https://" + url[len("wss://"):]
    elif url.startswith("ws://"):
        url = "http://" + url[len("ws://"):]
    if not url.endswith("/v2/pipeline"):
        url = url + "/v2/pipeline"
    return url


# ── Value encoding / decoding (Hrana v2) ──────────────────────────────────────

def _encode_arg(val: Any) -> dict[str, Any]:
    """Encode a Python value into a Hrana v2 tagged arg dict."""
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    if isinstance(val, (bytes, bytearray, memoryview)):
        b64 = base64.b64encode(bytes(val)).decode("ascii")
        return {"type": "blob", "base64": b64}
    return {"type": "text", "value": str(val)}


def _decode_cell(cell: dict[str, Any]) -> Any:
    """Decode a Hrana v2 response cell dict into a Python value."""
    ctype = cell.get("type")
    if ctype == "null" or ctype is None:
        return None
    if ctype == "integer":
        return int(cell["value"])
    if ctype == "float":
        return float(cell["value"])
    if ctype == "text":
        return str(cell["value"])
    if ctype == "blob":
        return base64.b64decode(cell["base64"])
    return cell.get("value")


def _raise_sqlite_error(message: str) -> None:
    """Map a Turso SQL error message to the matching sqlite3 exception."""
    upper = message.upper()
    if (
        "UNIQUE CONSTRAINT" in upper
        or "FOREIGN KEY CONSTRAINT" in upper
        or "CONSTRAINT FAILED" in upper
        or "NOT NULL CONSTRAINT" in upper
    ):
        raise sqlite3.IntegrityError(message)
    raise sqlite3.OperationalError(message)


# ── Drop-in sqlite3.Row ───────────────────────────────────────────────────────

class TursoRow:
    """Drop-in replacement for ``sqlite3.Row`` supporting index, key, and ``dict(row)``."""

    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, cols: list[str], vals: list[Any]) -> None:
        self._cols = cols
        self._vals = vals
        self._map = {c: v for c, v in zip(cols, vals)}

    def __getitem__(self, key: int | str | slice) -> Any:
        if isinstance(key, (int, slice)):
            return self._vals[key]
        return self._map[key]

    def __len__(self) -> int:
        return len(self._vals)

    def __iter__(self):
        return iter(self._vals)

    def __contains__(self, key: object) -> bool:
        return key in self._map

    def keys(self) -> list[str]:
        return list(self._cols)

    def get(self, key: str, default: Any = None) -> Any:
        return self._map.get(key, default)

    def __repr__(self) -> str:
        return f"TursoRow({self._map!r})"


# ── Drop-in sqlite3.Cursor ────────────────────────────────────────────────────

class TursoCursor:
    """Drop-in replacement for ``sqlite3.Cursor`` backed by ``TursoConnection``."""

    def __init__(self, conn: TursoConnection) -> None:
        self._conn = conn
        self._rows: list[TursoRow] = []
        self._pos: int = 0
        self.lastrowid: Optional[int] = None
        self.rowcount: int = -1
        self.description: Optional[list[tuple]] = None

    def execute(
        self, sql: str, params: Sequence[Any] | Iterable[Any] = ()
    ) -> TursoCursor:
        res = self._conn._execute_single(sql, list(params) if params else [])
        cols = [c.get("name") or f"col_{i}" for i, c in enumerate(res.get("cols") or [])]
        raw_rows = res.get("rows") or []
        self._rows = [
            TursoRow(cols, [_decode_cell(cell) for cell in r])
            for r in raw_rows
        ]
        self._pos = 0
        raw_lid = res.get("last_insert_rowid")
        self.lastrowid = int(raw_lid) if raw_lid is not None else None
        self.rowcount = int(res.get("affected_row_count", -1))
        self.description = [(c, None, None, None, None, None, None) for c in cols] if cols else None
        return self

    def fetchone(self) -> Optional[TursoRow]:
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> list[TursoRow]:
        if self._pos >= len(self._rows):
            return []
        rest = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rest

    def close(self) -> None:
        self._rows = []


# ── Drop-in sqlite3.Connection ────────────────────────────────────────────────

class TursoConnection:
    """Drop-in replacement for ``sqlite3.Connection`` talking to Turso over HTTPS."""

    def __init__(self, url: str, token: str, timeout: int = _DEFAULT_TIMEOUT) -> None:
        self._pipeline_url = normalize_turso_url(url)
        self._token = token.strip()
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        })
        self.row_factory: Any = None  # accepted for API compatibility

    def _post_pipeline(self, stmts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Send a batch of Hrana execute statements + close in one HTTP call."""
        payload = {
            "requests": [
                {"type": "execute", "stmt": s} for s in stmts
            ] + [{"type": "close"}],
        }
        try:
            resp = self._session.post(
                self._pipeline_url, json=payload, timeout=self._timeout
            )
        except requests.RequestException as exc:
            log_error(f"Turso network error: {exc}")
            raise sqlite3.OperationalError(
                f"Turso connection error: {exc}"
            ) from exc

        if resp.status_code in (401, 403):
            raise sqlite3.OperationalError(
                f"Turso authentication failed (HTTP {resp.status_code}). "
                "Please check your Auth Token."
            )
        if resp.status_code >= 400:
            raise sqlite3.OperationalError(
                f"Turso HTTP {resp.status_code}: {resp.text[:300]}"
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise sqlite3.OperationalError(
                f"Invalid JSON response from Turso: {exc}"
            ) from exc

        results = data.get("results") or []
        out: list[dict[str, Any]] = []
        for idx in range(len(stmts)):
            if idx >= len(results):
                raise sqlite3.OperationalError("Incomplete pipeline response from Turso.")
            item = results[idx]
            if item.get("type") == "error":
                err = item.get("error") or {}
                msg = err.get("message") or str(err)
                _raise_sqlite_error(msg)
            response = item.get("response") or {}
            out.append(response.get("result") or {})
        return out

    def _execute_single(self, sql: str, params: list[Any]) -> dict[str, Any]:
        stmt: dict[str, Any] = {"sql": sql}
        if params:
            stmt["args"] = [_encode_arg(p) for p in params]
        return self._post_pipeline([stmt])[0]

    def execute_batch(self, statements: list[tuple[str, Sequence[Any]]]) -> None:
        """Execute many (sql, params) statements in batched HTTP pipeline calls."""
        if not statements:
            return
        chunk_size = 150
        for i in range(0, len(statements), chunk_size):
            chunk = statements[i:i + chunk_size]
            hrana_stmts: list[dict[str, Any]] = []
            for sql, params in chunk:
                s: dict[str, Any] = {"sql": sql}
                if params:
                    s["args"] = [_encode_arg(p) for p in params]
                hrana_stmts.append(s)
            self._post_pipeline(hrana_stmts)

    def execute(
        self, sql: str, params: Sequence[Any] | Iterable[Any] = ()
    ) -> TursoCursor:
        cur = TursoCursor(self)
        return cur.execute(sql, params)

    def cursor(self) -> TursoCursor:
        return TursoCursor(self)

    def commit(self) -> None:
        # Each statement in autocommit HTTP mode is committed immediately.
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass


# ── Utility helpers for Settings UI ──────────────────────────────────────────

def test_turso_connection(url: str, token: str) -> tuple[bool, str]:
    """Verify Turso credentials with ``SELECT 1`` and return ``(ok, message)``."""
    if not url.strip():
        return False, "Turso URL cannot be empty."
    if not token.strip():
        return False, "Auth Token cannot be empty."

    conn = TursoConnection(url, token, timeout=12)
    try:
        t0 = time.perf_counter()
        row = conn.execute("SELECT 1 AS ok;").fetchone()
        ms = int((time.perf_counter() - t0) * 1000)
        if row is not None and row[0] == 1:
            return True, f"Connected to Turso ({ms} ms)"
        return False, "Unexpected response from Turso."
    except Exception as exc:
        return False, str(exc)
    finally:
        conn.close()


def upload_sqlite_to_turso(
    local_db_path: str,
    url: str,
    token: str,
    ddl_statements: list[str],
) -> tuple[bool, str]:
    """Copy all tables and rows from a local SQLite ``.db`` file into Turso.

    Replaces existing data in Turso so the cloud DB becomes an exact mirror
    of the selected local database.
    """
    src: Optional[sqlite3.Connection] = None
    dst: Optional[TursoConnection] = None
    try:
        src = sqlite3.connect(local_db_path)
        src.row_factory = sqlite3.Row

        # Verify source looks like an attendance DB
        existing_tables = {
            r[0] for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        required = {"students", "sections", "student_sections", "sessions", "attendance"}
        missing = required - existing_tables
        if missing:
            return False, f"Selected file is missing tables: {', '.join(sorted(missing))}"

        dst = TursoConnection(url, token, timeout=30)

        # 1. Ensure schema exists on Turso
        dst.execute_batch([(ddl, ()) for ddl in ddl_statements])

        # 2. Clear existing rows in reverse FK order
        clear_order = [
            "attendance",
            "sessions",
            "student_sections",
            "students",
            "sections",
            "settings",
            "schema_version",
        ]
        dst.execute_batch(
            [("PRAGMA foreign_keys = OFF;", ())]
            + [(f"DELETE FROM {tbl};", ()) for tbl in clear_order]
            + [("PRAGMA foreign_keys = ON;", ())]
        )

        # 3. Copy rows in FK-safe order, skipping any orphan rows whose
        #    parent ID no longer exists in the local database.
        copy_order = [
            "sections",
            "students",
            "student_sections",
            "sessions",
            "attendance",
            "settings",
            "schema_version",
        ]
        counts: dict[str, int] = {}
        skipped_orphans = 0
        valid_section_ids: set[int] = set()
        valid_student_ids: set[int] = set()
        valid_session_ids: set[int] = set()
        all_inserts: list[tuple[str, Sequence[Any]]] = []

        for tbl in copy_order:
            if tbl not in existing_tables:
                continue
            rows = src.execute(f"SELECT * FROM {tbl};").fetchall()
            if not rows:
                counts[tbl] = 0
                continue
            cols = rows[0].keys()
            col_list = ", ".join(cols)
            placeholders = ", ".join("?" for _ in cols)
            sql = f"INSERT OR REPLACE INTO {tbl} ({col_list}) VALUES ({placeholders});"

            kept = 0
            for r in rows:
                if tbl == "sections":
                    valid_section_ids.add(r["id"])
                elif tbl == "students":
                    valid_student_ids.add(r["id"])
                elif tbl == "student_sections":
                    if (
                        r["student_id"] not in valid_student_ids
                        or r["section_id"] not in valid_section_ids
                    ):
                        skipped_orphans += 1
                        continue
                elif tbl == "sessions":
                    if r["section_id"] not in valid_section_ids:
                        skipped_orphans += 1
                        continue
                    valid_session_ids.add(r["id"])
                elif tbl == "attendance":
                    if (
                        r["session_id"] not in valid_session_ids
                        or r["student_id"] not in valid_student_ids
                    ):
                        skipped_orphans += 1
                        continue

                all_inserts.append((sql, tuple(r[c] for c in cols)))
                kept += 1
            counts[tbl] = kept

        dst.execute_batch(all_inserts)
        log_info(
            f"Uploaded local DB '{local_db_path}' to Turso: {counts} "
            f"(skipped_orphans={skipped_orphans})"
        )
        summary = (
            f"Uploaded {counts.get('students', 0)} students, "
            f"{counts.get('sections', 0)} sections, "
            f"{counts.get('sessions', 0)} sessions, "
            f"{counts.get('attendance', 0)} attendance records to Turso."
        )
        if skipped_orphans:
            summary += f" (Cleaned up {skipped_orphans} orphan record(s).)"
        return True, summary
    except Exception as exc:
        log_error(f"upload_sqlite_to_turso failed: {exc}")
        return False, str(exc)
    finally:
        if src is not None:
            src.close()
        if dst is not None:
            dst.close()
