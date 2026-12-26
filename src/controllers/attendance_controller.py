"""
attendance_controller.py — Business logic for processing RFID card taps.

The controller is the only consumer of attendance_model and student_model
for tap-processing.  Views call process_card_tap() and act on the returned
TapResult.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum, auto
from pathlib import Path
from typing import Optional

import models.attendance_model as attendance_model
import models.student_model as student_model
import models.section_model as section_model
import models.session_model as session_model
from utils.logger import log_info, log_error, log_warning

# ── Locale-independent weekday helper ─────────────────────────────────────────
_ENGLISH_DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday',
                 'Friday', 'Saturday', 'Sunday']
_ENGLISH_MONTHS = ['January', 'February', 'March', 'April', 'May', 'June',
                   'July', 'August', 'September', 'October', 'November', 'December']


def _english_weekday(dt: datetime) -> str:
    """Return English weekday name regardless of OS locale."""
    return _ENGLISH_DAYS[dt.weekday()]


def _english_month(dt: datetime) -> str:
    """Return English month name regardless of OS locale."""
    return _ENGLISH_MONTHS[dt.month - 1]


class TapResultType(Enum):
    """Describes the outcome of a card tap so the view can display the right feedback."""
    KNOWN_PRESENT   = auto()   # Known student → marked Present (Green flash)
    UNKNOWN_CARD    = auto()   # Card not in DB → registration required (Red flash)
    DUPLICATE_TAP   = auto()   # Student already marked in this session (Yellow flash)
    NO_SESSION      = auto()   # No active session — tap ignored
    NO_SECTIONS     = auto()   # Known student but zero sections enrolled → assign dialog
    ERROR           = auto()   # Unexpected error (show dialog)


@dataclass
class TapResult:
    """Return value from process_card_tap(); carries all info the view needs."""
    result_type: TapResultType
    card_id: str
    student_id: Optional[int] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    message: str = ""
    error: Optional[Exception] = None


def process_card_tap(card_id: str, session_id: Optional[int]) -> TapResult:
    """
    Core tap-processing pipeline:

    1. Reject if no active session.
    2. Look up card in students table.
    3. If unknown  → return UNKNOWN_CARD (view opens registration dialog).
    4. If duplicate → return DUPLICATE_TAP (view shows yellow flash).
    5. If known    → mark Present via RFID, return KNOWN_PRESENT.

    Args:
        card_id:    The raw card identifier string from the RFID reader.
        session_id: The currently active session id, or None.

    Returns:
        A TapResult describing what happened.
    """
    card_id = card_id.strip()

    if not card_id:
        return TapResult(
            result_type=TapResultType.ERROR,
            card_id=card_id,
            message="Empty card ID received.",
        )

    if session_id is None:
        return TapResult(
            result_type=TapResultType.NO_SESSION,
            card_id=card_id,
            message="No active session. Start a session first.",
        )

    try:
        student = student_model.get_student_by_card_id(card_id)

        if student is None:
            log_info(f"Unknown card tap: '{card_id}'")
            return TapResult(
                result_type=TapResultType.UNKNOWN_CARD,
                card_id=card_id,
                message="Unregistered card — please complete registration.",
            )

        student_id: int = student["id"]
        first_name: str = student["first_name"]
        last_name: str  = student["last_name"]

        if attendance_model.is_duplicate_tap(session_id, student_id):
            log_warning(
                f"Duplicate tap: student_id={student_id} session_id={session_id}"
            )
            return TapResult(
                result_type=TapResultType.DUPLICATE_TAP,
                card_id=card_id,
                student_id=student_id,
                first_name=first_name,
                last_name=last_name,
                message=f"{first_name} {last_name} is already marked present.",
            )

        attendance_model.mark_present(session_id, student_id, method="RFID")
        log_info(
            f"Card tap OK: card='{card_id}' student_id={student_id} "
            f"name='{first_name} {last_name}' session={session_id}"
        )
        return TapResult(
            result_type=TapResultType.KNOWN_PRESENT,
            card_id=card_id,
            student_id=student_id,
            first_name=first_name,
            last_name=last_name,
            message=f"{first_name} {last_name} marked present.",
        )

    except sqlite3.Error as exc:
        log_error(f"DB error in process_card_tap: {exc}")
        return TapResult(
            result_type=TapResultType.ERROR,
            card_id=card_id,
            message="A database error occurred. Please check the logs.",
            error=exc,
        )


def record_attendance_after_registration(
    session_id: int, student_id: int
) -> bool:
    """
    Called after successful registration from the registration dialog to mark
    the newly created student as present in the current session.

    Returns:
        True on success, False on failure.
    """
    try:
        attendance_model.mark_present(session_id, student_id, method="RFID")
        log_info(
            f"Post-registration attendance: session={session_id} student={student_id}"
        )
        return True
    except sqlite3.Error as exc:
        log_error(f"DB error in record_attendance_after_registration: {exc}")
        return False


def mark_present_manual(session_id: int, student_id: int) -> tuple[bool, str]:
    """
    Mark a student as Present with method='Manual' (RFID fallback path).

    If the student already has a Present record, this is a no-op and returns
    True.  If they are Absent, their record is toggled to Present.  If no
    record exists at all, a new Present record is inserted.

    Args:
        session_id: The active session id.
        student_id: The student to mark present.

    Returns:
        (True, "")            on success or already-present.
        (False, error_msg)    on failure.
    """
    try:
        existing = attendance_model.get_attendance_record(session_id, student_id)
        if existing is None:
            # No record yet — insert as Present/Manual
            attendance_model.mark_present(session_id, student_id, method="Manual")
            log_info(
                f"Manual mark-present: session={session_id} student={student_id} (new record)"
            )
        elif existing["status"] == "Absent":
            attendance_model.toggle_status(session_id, student_id)
            log_info(
                f"Manual mark-present (toggle): session={session_id} student={student_id}"
            )
        # else already Present — nothing to do
        return True, ""
    except sqlite3.Error as exc:
        log_error(f"DB error in mark_present_manual: {exc}")
        return False, f"Database error: {exc}"


def toggle_attendance(session_id: int, student_id: int) -> Optional[str]:
    """
    Toggle a student's attendance status (Manual override).

    Returns:
        The new status string ('Present' or 'Absent'), or None on error.
    """
    try:
        new_status = attendance_model.toggle_status(session_id, student_id)
        log_info(
            f"Manual toggle: session={session_id} student={student_id} → {new_status}"
        )
        return new_status
    except (sqlite3.Error, ValueError) as exc:
        log_error(f"Error toggling attendance: {exc}")
        return None


@dataclass
class PassiveTapResult:
    """Result from process_rfid_passive(); carries all info the Attendance view needs."""
    result_type: TapResultType
    card_id: str
    student_id: Optional[int] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    sections_marked: list = field(default_factory=list)    # names of newly-marked sections
    sections_duplicate: list = field(default_factory=list) # names of already-marked sections
    message: str = ""
    is_inactive: bool = False    # True if student is currently flagged inactive
    attended: int = 0            # Total 'Present' records across all enrolled sessions
    total_sessions: int = 0      # Total sessions across all enrolled sections


def process_rfid_passive(card_id: str) -> PassiveTapResult:
    """
    Passive (always-on) RFID tap processing used in the new attendance flow.

    Steps:
      1. Look up card_id in the students table.
      2. If unknown → return UNKNOWN_CARD (view opens registration dialog).
      3. If known → find all sections the student is enrolled in whose *day*
         matches today’s weekday name.
      4. For each matching section auto-create (or reuse) a daily session.
      5. Mark the student Present in every section not yet marked today.
      6. Return a PassiveTapResult with a human-readable summary.

    Note: If a student has no section scheduled today a KNOWN_PRESENT result
    is still returned (sections_marked will be empty) so the view can show an
    informational message rather than an error.
    """
    card_id = card_id.strip()
    if not card_id:
        return PassiveTapResult(
            result_type=TapResultType.ERROR,
            card_id=card_id,
            message="Empty card ID received.",
        )

    try:
        student = student_model.get_student_by_card_id(card_id)
        if student is None:
            log_info(f"Passive tap — unknown card: '{card_id}'")
            return PassiveTapResult(
                result_type=TapResultType.UNKNOWN_CARD,
                card_id=card_id,
                message="Unregistered card — please register the student.",
            )

        student_id: int  = student["id"]
        first_name: str  = student["first_name"]
        last_name: str   = student["last_name"]
        is_inactive: bool = bool(student["is_inactive"])

        # ── Check if student has ANY sections enrolled at all ─────────────────────
        all_enrolled = student_model.get_sections_for_student(student_id)
        if not all_enrolled:
            attended, total_sessions = attendance_model.get_student_attendance_summary(student_id)
            log_info(
                f"Passive tap — no sections: student_id={student_id} "
                f"({first_name} {last_name})"
            )
            return PassiveTapResult(
                result_type=TapResultType.NO_SECTIONS,
                card_id=card_id,
                student_id=student_id,
                first_name=first_name,
                last_name=last_name,
                is_inactive=is_inactive,
                attended=attended,
                total_sessions=total_sessions,
                message=(
                    f"{first_name} {last_name} has no sections assigned. "
                    "Please select their sections."
                ),
            )

        today_date: str = date.today().isoformat()           # 'YYYY-MM-DD'
        today_day: str  = _english_weekday(datetime.now())   # 'Monday' … 'Sunday'

        # Attendance is taken on ANY day the program is used (no weekday
        # restriction): every enrolled section gets a session for today's date.
        sections_today = all_enrolled

        if not sections_today:
            attended, total_sessions = attendance_model.get_student_attendance_summary(student_id)
            log_info(
                f"Passive tap: student_id={student_id} ({first_name} {last_name}) — "
                f"no sections scheduled on {today_day}."
            )
            return PassiveTapResult(
                result_type=TapResultType.KNOWN_PRESENT,
                card_id=card_id,
                student_id=student_id,
                first_name=first_name,
                last_name=last_name,
                sections_marked=[],
                is_inactive=is_inactive,
                attended=attended,
                total_sessions=total_sessions,
                message=f"{first_name} {last_name} — no sections today ({today_day}).",
            )

        newly_marked: list[str] = []
        already_marked: list[str] = []

        for sec in sections_today:
            session_id = session_model.get_or_create_session(sec["id"], today_date)
            existing = attendance_model.get_attendance_record(session_id, student_id)
            if existing is None:
                attendance_model.mark_present(session_id, student_id, method="RFID")
                newly_marked.append(sec["name"])
            elif existing["status"] == "Absent":
                # Override manual Absent → Present on RFID scan
                attendance_model.toggle_status(session_id, student_id)
                newly_marked.append(sec["name"])
            else:
                already_marked.append(sec["name"])

        # Build per-section display: "Technical (1/2) / Intermediate (2/2)"
        today_sec_ids = [sec["id"] for sec in sections_today]
        per_section = attendance_model.get_per_section_attendance_summary(
            student_id, today_sec_ids
        )
        section_display = " / ".join(
            f"{r['section_name']} ({r['attended']}/{r['total']})"
            for r in per_section
        ) or "—"

        if newly_marked:
            log_info(
                f"Passive tap OK: student_id={student_id} "
                f"sections_marked={newly_marked}"
            )
            result_type = TapResultType.KNOWN_PRESENT
            # Re-fetch summary AFTER marking so the count reflects this tap
            attended_now, total_now = attendance_model.get_student_attendance_summary(student_id)
            message = section_display
            # Student just attended — re-evaluate inactive status (may become active again)
            _refresh_inactive_status_for(student_id)
            _refreshed = student_model.get_student_by_id(student_id)
            is_inactive = bool(_refreshed["is_inactive"]) if _refreshed is not None else False
        else:
            log_info(
                f"Passive tap duplicate: student_id={student_id} "
                f"all sections already marked={already_marked}"
            )
            result_type = TapResultType.DUPLICATE_TAP
            attended_now, total_now = attendance_model.get_student_attendance_summary(student_id)
            message = section_display

        return PassiveTapResult(
            result_type=result_type,
            card_id=card_id,
            student_id=student_id,
            first_name=first_name,
            last_name=last_name,
            sections_marked=newly_marked,
            sections_duplicate=already_marked,
            is_inactive=is_inactive,
            attended=attended_now,
            total_sessions=total_now,
            message=message,
        )

    except sqlite3.Error as exc:
        log_error(f"DB error in process_rfid_passive: {exc}")
        return PassiveTapResult(
            result_type=TapResultType.ERROR,
            card_id=card_id,
            message="A database error occurred. Please check the logs.",
        )


def mark_present_for_enrolled_sections(
    student_id: int,
    section_ids: list[int],
) -> list[str]:
    """
    Called right after new-student registration to mark the student Present
    in every section they just enrolled in (for today's date).

    A session is auto-created for each section if one does not yet exist.
    Sections where the student is already marked are silently skipped.

    Args:
        student_id:  The newly created student id.
        section_ids: The section ids the student was enrolled in.

    Returns:
        List of section ids (as strings) that were successfully marked Present.
    """
    today = date.today().isoformat()
    marked: list[str] = []
    for sec_id in section_ids:
        try:
            session_id = session_model.get_or_create_session(sec_id, today)
            existing = attendance_model.get_attendance_record(session_id, student_id)
            if existing is None:
                attendance_model.mark_present(session_id, student_id, method="RFID")
                marked.append(str(sec_id))
            elif existing["status"] == "Absent":
                attendance_model.toggle_status(session_id, student_id)
                marked.append(str(sec_id))
            # else: already Present — skip
            log_info(
                f"Post-registration mark-present: student={student_id} "
                f"section={sec_id} session={session_id}"
            )
        except sqlite3.Error as exc:
            log_error(
                f"DB error marking post-registration attendance: "
                f"student={student_id} section={sec_id} — {exc}"
            )
    return marked


# ── Inactive-student helpers ──────────────────────────────────────────────────

def _refresh_inactive_status_for(student_id: int) -> None:
    """
    Re-evaluate a single student's inactive flag based on their consecutive
    absences versus the ``inactive_threshold`` setting.
    Call this after any attendance change that could affect the student.
    """
    import models.settings_model as _sm
    threshold = int(_sm.get_setting("inactive_threshold") or 3)
    consec = attendance_model.get_consecutive_recent_absences(student_id)
    should_be_inactive = consec >= threshold
    current = student_model.get_student_by_id(student_id)
    if current is not None and bool(current["is_inactive"]) != should_be_inactive:
        student_model.set_inactive_status(student_id, should_be_inactive)
        log_info(
            f"Student id={student_id} marked "
            f"{'inactive' if should_be_inactive else 'active'} "
            f"(consecutive absences: {consec}, threshold: {threshold})"
        )


def refresh_inactive_status_all() -> tuple[int, int]:
    """
    Recompute the inactive flag for every student and persist any changes.

    Returns:
        (newly_inactive_count, newly_active_count) — number of status changes made.
    """
    import models.settings_model as _sm
    threshold = int(_sm.get_setting("inactive_threshold") or 3)
    students = student_model.get_all_students()
    became_inactive = 0
    became_active = 0
    for stu in students:
        sid = stu["id"]
        consec = attendance_model.get_consecutive_recent_absences(sid)
        should = consec >= threshold
        currently = bool(stu["is_inactive"])
        if currently != should:
            student_model.set_inactive_status(sid, should)
            if should:
                became_inactive += 1
            else:
                became_active += 1
    log_info(
        f"refresh_inactive_status_all: +{became_inactive} inactive, "
        f"+{became_active} re-activated (threshold={threshold})"
    )
    return became_inactive, became_active


def get_daily_report(date_str: str) -> dict:
    """
    Build a summary dict for the given date.

    Inactive students are excluded from all totals.

    Returns a dict with:
        date          — the date string
        total_active  — distinct active students enrolled in any section today
        present_count — of those, how many were marked Present in at least one section
        absent_count  — total_active - present_count
        sections      — list of dicts {name, present, absent, total}
    """
    from models.database import get_connection as _gc
    try:
        today_day = _english_weekday(datetime.strptime(date_str, "%Y-%m-%d"))
    except ValueError:
        today_day = ""

    with _gc() as conn:
        # Active students enrolled in sections that held a session on this date
        # (attendance can be taken on any weekday, so match on session date).
        enrolled_rows = conn.execute(
            """
            SELECT DISTINCT s.id,
                            sec.id   AS sec_id,
                            sec.name AS sec_name
            FROM   students s
            JOIN   student_sections ss ON ss.student_id  = s.id
            JOIN   sections         sec ON sec.id         = ss.section_id
            WHERE  s.is_inactive = 0
              AND  EXISTS (SELECT 1 FROM sessions x
                           WHERE x.section_id = sec.id AND x.date = ?);
            """,
            (date_str,),
        ).fetchall()

        # Present records today (any section)
        present_rows = conn.execute(
            """
            SELECT DISTINCT a.student_id,
                            sec.id AS sec_id
            FROM   attendance a
            JOIN   sessions sess ON sess.id   = a.session_id
            JOIN   sections sec  ON sec.id    = sess.section_id
            WHERE  sess.date  = ?
              AND  a.status   = 'Present';
            """,
            (date_str,),
        ).fetchall()

    present_set: set[tuple[int, int]] = {
        (r["student_id"], r["sec_id"]) for r in present_rows
    }

    sec_data: dict[int, dict] = {}
    total_active_students: set[int] = set()
    present_students: set[int] = set()

    for row in enrolled_rows:
        sid    = row["id"]
        sec_id = row["sec_id"]
        total_active_students.add(sid)
        if sec_id not in sec_data:
            sec_data[sec_id] = {
                "name": row["sec_name"],
                "present": 0,
                "absent": 0,
                "total": 0,
            }
        sec_data[sec_id]["total"] += 1
        if (sid, sec_id) in present_set:
            present_students.add(sid)
            sec_data[sec_id]["present"] += 1
        else:
            sec_data[sec_id]["absent"] += 1

    total   = len(total_active_students)
    present = len(present_students)
    return {
        "date":          date_str,
        "total_active":  total,
        "present_count": present,
        "absent_count":  total - present,
        "sections":      list(sec_data.values()),
    }


def get_student_attendance_overview(student_id: int, date_str: str) -> list[dict]:
    """
    Return attendance status for a student across all enrolled sections on a date.

    Each item in the returned list is a dict with:
        section_id, section_name, day, time,
        session_id (None if no session exists on date_str),
        status ('Present', 'Absent', or None if no record).
    """
    sections = student_model.get_sections_for_student(student_id)
    result: list[dict] = []
    for sec in sections:
        session = session_model.get_existing_session_for_date(sec["id"], date_str)
        session_id: Optional[int] = session["id"] if session else None
        status: Optional[str] = None
        if session_id is not None:
            record = attendance_model.get_attendance_record(session_id, student_id)
            if record:
                status = record["status"]
        result.append({
            "section_id":   sec["id"],
            "section_name": sec["name"],
            "day":          sec["day"],
            "time":         sec["time"] if sec["time"] else "",
            "session_id":   session_id,
            "status":       status,
        })
    return result


def set_student_attendance(
    student_id: int, section_id: int, date_str: str, target_status: str
) -> tuple[bool, str]:
    """
    Explicitly set a student's attendance to 'Present' or 'Absent' for a given
    section and date. Creates a session automatically if one does not yet exist.

    Returns:
        (True, "") on success.
        (False, error_message) on failure.
    """
    try:
        session_id = session_model.get_or_create_session(section_id, date_str)
        record = attendance_model.get_attendance_record(session_id, student_id)
        if record is None:
            if target_status == "Present":
                attendance_model.mark_present(session_id, student_id, method="Manual")
            else:
                attendance_model.mark_absent(session_id, student_id, method="Manual")
        elif record["status"] != target_status:
            attendance_model.toggle_status(session_id, student_id)
        # else: already correct status — no-op
        log_info(
            f"Manual attendance set: student={student_id} section={section_id} "
            f"date={date_str} status={target_status}"
        )
        return True, ""
    except sqlite3.Error as exc:
        log_error(f"DB error in set_student_attendance: {exc}")
        return False, f"Database error: {exc}"


# ── C1 MVC pass-through ────────────────────────────────────────────────────────

def get_today_log() -> list[dict]:
    """Return today's attendance records with student and section details.

    This is the single authorised entry point for the view layer to fetch
    today's log.  Routing the call through the controller means any future
    caching, filtering, or logging added here is automatically applied to
    all consumers.

    Returns:
        A list of dicts as produced by
        ``attendance_model.get_today_attendance_with_details()``.
    """
    return attendance_model.get_today_attendance_with_details(
        date.today().isoformat()
    )


def mark_board_members_present_for_date(date_str: Optional[str] = None) -> int:
    """Auto-mark board members (Yönetim Kurulu) Present for all sessions held
    on *date_str* (defaults to today) in sections they are enrolled in, if they
    haven't tapped their card yet.

    Board members who already tapped their card keep their 'RFID' record.
    Sections with no session on *date_str* are untouched.

    Returns:
        Number of attendance records newly inserted.
    """
    from models.database import get_connection as _gc

    target_date = date_str or date.today().isoformat()
    try:
        with _gc() as conn:
            missing = conn.execute(
                """
                SELECT sess.id AS session_id,
                       s.id    AS student_id
                FROM   students         s
                JOIN   student_sections ss   ON ss.student_id  = s.id
                JOIN   sessions         sess ON sess.section_id = ss.section_id
                                            AND sess.date       = ?
                LEFT JOIN attendance    a    ON a.session_id    = sess.id
                                            AND a.student_id    = s.id
                WHERE  s.is_board_member = 1
                  AND  a.id IS NULL;
                """,
                (target_date,),
            ).fetchall()
    except sqlite3.Error as exc:
        log_error(f"mark_board_members_present_for_date query failed: {exc}")
        return 0

    marked = 0
    for row in missing:
        try:
            attendance_model.mark_present(
                row["session_id"], row["student_id"], method="Board"
            )
            marked += 1
        except sqlite3.IntegrityError:
            pass  # Already marked concurrently (e.g. by another PC)
        except sqlite3.Error as exc:
            log_error(
                f"Failed to auto-mark board member student={row['student_id']} "
                f"session={row['session_id']}: {exc}"
            )
    if marked:
        log_info(
            f"Auto-marked {marked} board member attendance record(s) for {target_date}."
        )
    return marked




def push_summary_to_sheets(spreadsheet_url: str) -> tuple[bool, str]:
    """
    Push a per-student attendance summary **with per-section breakdown** to a
    Google Spreadsheet.

    Two worksheets are written:

    1. **Attendance Summary** — one row per student with cumulative totals plus
       one column per enrolled section showing ``attended/total`` for that
       section.
    2. (Legacy) Replaced on every call.

    Credentials are read from the ``google_credentials_path`` setting.

    Args:
        spreadsheet_url: Full URL of the Google Spreadsheet.

    Returns:
        (True, info_msg)    on success.
        (False, error_msg)  on failure.
    """
    try:
        import gspread  # type: ignore[import]
    except ImportError as exc:
        return False, f"gspread / google-auth not installed: {exc}"

    import models.settings_model as settings_model

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    try:
        creds, err = settings_model.load_google_credentials(scopes)
        if creds is None:
            return False, err
        gc = gspread.authorize(creds)
        sh = gc.open_by_url(spreadsheet_url)
    except Exception as exc:
        log_error(f"push_summary_to_sheets: failed to open spreadsheet: {exc}")
        return False, str(exc)

    try:
        try:
            ws = sh.worksheet("Attendance Summary")
        except gspread.exceptions.WorksheetNotFound:
            ws = sh.add_worksheet(title="Attendance Summary", rows=1000, cols=50)

        ws.clear()

        # ── Gather data ──────────────────────────────────────────────────
        cumulative = attendance_model.get_total_attendance_per_student()
        per_section = attendance_model.get_per_section_attendance_per_student()

        # Build an ordered list of unique section names for dynamic columns
        section_names_ordered: list[str] = []
        section_names_set: set[str] = set()
        for row in per_section:
            sname = row["section_name"]
            if sname not in section_names_set:
                section_names_set.add(sname)
                section_names_ordered.append(sname)

        # Index per-section data by student_id → {section_name: summary}
        student_section_map: dict[int, dict[str, str]] = {}
        for row in per_section:
            sid = row["student_id"]
            if sid not in student_section_map:
                student_section_map[sid] = {}
            student_section_map[sid][row["section_name"]] = row["summary"]

        # ── Build header ─────────────────────────────────────────────────
        header = ["First Name", "Last Name", "Card ID", "Total Attendance"]
        for sname in section_names_ordered:
            header.append(sname)

        # ── Build rows ───────────────────────────────────────────────────
        rows_out = [header]
        for student in cumulative:
            row_data = [
                student.get("first_name", ""),
                student.get("last_name", ""),
                student.get("card_id") or "",
                student.get("summary", "0/0"),
            ]
            sid = student.get("id")
            sec_map = student_section_map.get(sid, {})
            for sname in section_names_ordered:
                row_data.append(sec_map.get(sname, "0/0"))
            rows_out.append(row_data)

        # Ensure worksheet has enough columns
        needed_cols = len(header)
        if ws.col_count < needed_cols:
            ws.resize(cols=needed_cols)

        ws.update(rows_out, "A1")
        info = (
            f"Pushed {len(cumulative)} students with "
            f"{len(section_names_ordered)} section columns to Attendance Summary"
        )
        log_info(f"push_summary_to_sheets: {info}")

        # ── Daily per-date grid (per-section blocks) ─────────────────────
        ok_daily, daily_info = _push_daily_attendance_grid(sh, gspread)
        info += f"; {daily_info}" if ok_daily else f"; Daily Attendance failed: {daily_info}"
        return True, info
    except Exception as exc:
        log_error(f"push_summary_to_sheets: {exc}")
        return False, str(exc)


# ── Daily attendance grid (Google Sheets) ─────────────────────────────────────

_TR_DAYS_SHORT = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]

#: Students with this many total absences (after their first attendance) are flagged red.
TOTAL_ABSENCE_LIMIT = 3


def build_daily_attendance_blocks() -> list[dict]:
    """
    Build per-section day-by-day attendance data.

    Absences for a student are only counted *after* their first recorded
    attendance in that section (earlier dates are shown as '—' and ignored).

    Returns a list (one per section that has at least one session) of dicts:
        section_name, section_day, section_time,
        dates: list[str] (ISO, oldest first),
        present_counts: list[int] (students present per date),
        students: list of {
            student_id, first_name, last_name,
            marks: list[bool]  (True = present, aligned with ``dates``),
            first_present_idx: Optional[int] (index of first True in marks, or None),
            absent: int        (missed sessions AFTER first_present_idx; 0 if never attended),
            present: int,
            flagged: bool      (True if absent >= TOTAL_ABSENCE_LIMIT)
        }
    """
    import controllers.report_controller as report_ctrl

    blocks: list[dict] = []
    for sec in section_model.get_all_sections():
        rep = report_ctrl.get_full_section_report(sec["id"])
        dates = sorted(rep["session_dates"])
        if not dates:
            continue
        present_counts = [0] * len(dates)
        students = []
        for stu in rep["students"]:
            marks = [stu["records"].get(d) == "Present" for d in dates]
            for j, m in enumerate(marks):
                if m:
                    present_counts[j] += 1
            first_present_idx: Optional[int] = next(
                (j for j, m in enumerate(marks) if m), None
            )
            present = sum(1 for m in marks if m)
            if first_present_idx is None:
                absent = 0
            else:
                absent = sum(1 for m in marks[first_present_idx:] if not m)
            students.append({
                "student_id": stu["student_id"],
                "first_name": stu["first_name"],
                "last_name": stu["last_name"],
                "marks": marks,
                "first_present_idx": first_present_idx,
                "absent": absent,
                "present": present,
                "flagged": absent >= TOTAL_ABSENCE_LIMIT,
            })
        blocks.append({
            "section_name": sec["name"],
            "section_day": sec["day"],
            "section_time": sec["time"] or "",
            "dates": dates,
            "present_counts": present_counts,
            "students": students,
        })
    return blocks


def get_student_risk_levels() -> dict[int, str]:
    """
    Return {student_id: 'red' | 'yellow' | 'green'} based on the club's
    absence rules (absences start counting after a student's first attendance;
    3+ absences = red, 2 absences = yellow, 0-1 = green):

    * red    — 3+ absences after first attendance, OR never attended (0%)
               across at least TOTAL_ABSENCE_LIMIT sessions.
    * yellow — 2 absences after first attendance (1 away from limit), OR
               never attended (0%) with fewer than TOTAL_ABSENCE_LIMIT sessions.
    * green  — 0 or 1 absence after first attendance.

    Students with no sessions at all are not in the dict (no data).
    The worst level across a student's sections wins.
    """
    order = {"green": 0, "yellow": 1, "red": 2}
    result: dict[int, str] = {}
    for block in build_daily_attendance_blocks():
        num_dates = len(block["dates"])
        for stu in block["students"]:
            if stu["flagged"]:
                level = "red"
            elif stu["first_present_idx"] is None:
                level = "red" if num_dates >= TOTAL_ABSENCE_LIMIT else "yellow"
            elif stu["absent"] >= TOTAL_ABSENCE_LIMIT - 1:
                level = "yellow"
            else:
                level = "green"

            sid = stu["student_id"]
            if sid not in result or order[level] > order[result[sid]]:
                result[sid] = level
    return result


def _push_daily_attendance_grid(sh, gspread) -> tuple[bool, str]:  # type: ignore[no-untyped-def]
    """
    Write the 'Daily Attendance' worksheet: one block per section, separated
    by blank rows. Each block has one column per session date ('—' before the
    student's first attendance, '✓' / '✗' afterwards) and ends with total
    absent / present columns. Students reaching TOTAL_ABSENCE_LIMIT absences
    after their first attendance are highlighted red.
    """
    from gspread.utils import rowcol_to_a1

    try:
        blocks = build_daily_attendance_blocks()
        title = "Daily Attendance"
        try:
            ws = sh.worksheet(title)
            ws.clear()
            # Reset previous formatting
            sh.batch_update({"requests": [{"repeatCell": {
                "range": {"sheetId": ws.id},
                "cell": {"userEnteredFormat": {}},
                "fields": "userEnteredFormat",
            }}]})
        except gspread.exceptions.WorksheetNotFound:
            ws = sh.add_worksheet(title=title, rows=1000, cols=60)

        RED_BG    = {"red": 0.96, "green": 0.36, "blue": 0.36}
        LIGHT_RED = {"red": 0.99, "green": 0.85, "blue": 0.85}
        GREEN_FG  = {"red": 0.09, "green": 0.40, "blue": 0.20}
        HEADER_BG = {"red": 0.06, "green": 0.30, "blue": 0.46}
        TITLE_BG  = {"red": 0.85, "green": 0.90, "blue": 0.98}
        WHITE     = {"red": 1, "green": 1, "blue": 1}
        GREY_BG   = {"red": 0.90, "green": 0.90, "blue": 0.90}

        rows: list[list] = []
        formats: list[dict] = []
        max_cols = 1

        def rng(r1: int, c1: int, r2: int, c2: int) -> str:
            return f"{rowcol_to_a1(r1, c1)}:{rowcol_to_a1(r2, c2)}"

        for block in blocks:
            dates = block["dates"]
            ncols = 2 + len(dates) + 2
            max_cols = max(max_cols, ncols)

            # Title row
            rows.append([
                f"{block['section_name']}  ({block['section_day']} {block['section_time']})"
                f"  —  {len(block['students'])} kayıtlı öğrenci"
            ])
            r = len(rows)
            formats.append({"range": rng(r, 1, r, ncols), "format": {
                "backgroundColor": TITLE_BG,
                "textFormat": {"bold": True, "fontSize": 12},
            }})

            # Header row
            date_labels = []
            for d in dates:
                dt = datetime.strptime(d, "%Y-%m-%d")
                date_labels.append(f"{dt.strftime('%d.%m.%Y')} {_TR_DAYS_SHORT[dt.weekday()]}")
            rows.append(["Ad", "Soyad", *date_labels, "Gelmediği Gün", "Geldiği Gün"])
            r = len(rows)
            formats.append({"range": rng(r, 1, r, ncols), "format": {
                "backgroundColor": HEADER_BG,
                "horizontalAlignment": "CENTER",
                "textFormat": {"bold": True, "foregroundColor": WHITE},
            }})

            # Student rows
            for stu in block["students"]:
                marks = stu["marks"]
                first_idx = stu["first_present_idx"]
                cell_vals = [
                    "—" if (first_idx is None or j < first_idx)
                    else ("✓" if m else "✗")
                    for j, m in enumerate(marks)
                ]
                rows.append([
                    stu["first_name"], stu["last_name"],
                    *cell_vals,
                    stu["absent"], stu["present"],
                ])
                r = len(rows)
                formats.append({"range": rng(r, 3, r, ncols), "format": {
                    "horizontalAlignment": "CENTER",
                }})
                # Pre-first-attendance cells: grey ('—').
                # Post-first-attendance absences: light red ('✗').
                for j, m in enumerate(marks):
                    c = 3 + j
                    if first_idx is None or j < first_idx:
                        formats.append({"range": rng(r, c, r, c), "format": {
                            "backgroundColor": GREY_BG,
                        }})
                    elif not m:
                        formats.append({"range": rng(r, c, r, c), "format": {
                            "backgroundColor": LIGHT_RED,
                        }})
                if stu["flagged"]:
                    formats.append({"range": rng(r, 1, r, 2), "format": {
                        "backgroundColor": RED_BG,
                        "textFormat": {"bold": True, "foregroundColor": WHITE},
                    }})
                    formats.append({"range": rng(r, ncols - 1, r, ncols - 1), "format": {
                        "backgroundColor": RED_BG,
                        "textFormat": {"bold": True, "foregroundColor": WHITE},
                    }})
                else:
                    formats.append({"range": rng(r, ncols, r, ncols), "format": {
                        "textFormat": {"foregroundColor": GREEN_FG},
                    }})

            # Per-date attendance count row
            total_students = len(block["students"])
            rows.append([
                "Gelen Kişi", "",
                *[f"{n}/{total_students}" for n in block["present_counts"]],
            ])
            r = len(rows)
            formats.append({"range": rng(r, 1, r, ncols), "format": {
                "backgroundColor": TITLE_BG,
                "horizontalAlignment": "CENTER",
                "textFormat": {"bold": True},
            }})

            # Blank separator rows between sections
            rows.append([])
            rows.append([])

        if not rows:
            return True, "Daily Attendance: no sessions yet"

        if ws.col_count < max_cols:
            ws.resize(cols=max_cols)
        if ws.row_count < len(rows):
            ws.resize(rows=len(rows) + 10)

        ws.update(rows, "A1")
        if formats:
            ws.batch_format(formats)
        try:
            ws.freeze(cols=2)
        except Exception:
            pass
        info = f"Daily Attendance: {len(blocks)} section block(s)"
        log_info(f"_push_daily_attendance_grid: {info}")
        return True, info
    except Exception as exc:
        log_error(f"_push_daily_attendance_grid: {exc}")
        return False, str(exc)
