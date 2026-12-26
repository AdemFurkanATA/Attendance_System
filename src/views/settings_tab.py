"""
settings_tab.py — Full Admin Panel (Phase 2, Tasks 2.6 & 2.9).

Sections:
  1. Change Admin PIN
  2. Absence Threshold
  3. Language (placeholder — active in Phase 3)
  4. Google Credentials Path (file picker)
  5. Database Backup
  6. Legacy Google Sheets Import
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, filedialog
from typing import Any, Optional

import customtkinter as ctk

import controllers.attendance_controller as attendance_ctrl
import models.settings_model as settings_model
from utils.localization import t, set_language
from utils.logger import log_info, log_error
from utils.pin_utils import hash_pin, verify_pin


# ── Helpers ───────────────────────────────────────────────────────────────────



def _perform_backup() -> tuple[bool, str]:
    """
    Back up attendance.db to backups/attendance_YYYY-MM-DD_HHMMSS.db
    using the SQLite backup() API (WAL-safe).

    Returns:
        (True, dest_path)  on success.
        (False, error_msg) on failure.
    """
    from utils.backup import create_backup
    from models.database import DB_PATH
    return create_backup(DB_PATH)


# ── Section frame factory ──────────────────────────────────────────────────────

def _section(parent: Any, title: str) -> ctk.CTkFrame:
    """Create a titled card frame."""
    frame = ctk.CTkFrame(parent, fg_color="#0f0f23", corner_radius=10)
    frame.pack(fill="x", padx=24, pady=(0, 12))
    ctk.CTkLabel(
        frame, text=title,
        font=ctk.CTkFont(size=15, weight="bold"), text_color="#e0e0e0",
    ).pack(padx=16, pady=(12, 6), anchor="w")
    return frame


# ── Main tab class ─────────────────────────────────────────────────────────────

class SettingsTab(ctk.CTkFrame):
    """Settings / Admin Panel tab."""

    def __init__(self, parent: Any, root: Any) -> None:
        super().__init__(parent, fg_color="#1a1a2e", corner_radius=0)
        self._app = root
        self._build_ui()

    # ──────────────────────────────────────────────────────────────────────────
    # UI construction
    # ──────────────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        # Outer scrollable container so the panel doesn't clip on small screens
        outer = ctk.CTkScrollableFrame(self, fg_color="#1a1a2e", corner_radius=0)
        outer.pack(fill="both", expand=True)

        ctk.CTkLabel(
            outer, text="Settings",
            font=ctk.CTkFont(size=26, weight="bold"), text_color="#e0e0e0",
        ).pack(padx=24, pady=(18, 14), anchor="w")

        self._build_cloud_db_section(outer)
        self._build_board_members_section(outer)
        self._build_pin_section(outer)
        self._build_threshold_section(outer)
        self._build_section_mode_section(outer)
        self._build_language_section(outer)
        self._build_credentials_section(outer)
        self._build_backup_section(outer)
        self._build_import_section(outer)
        self._build_sheets_summary_section(outer)
        self._build_inactive_section(outer)

    # ── 0. Cloud Database (Turso) ────────────────────────────────────────────

    def _build_cloud_db_section(self, outer: ctk.CTkScrollableFrame) -> None:
        from models.database import load_cloud_config, is_cloud_mode

        frame = _section(outer, "Cloud Database (Turso)")
        cfg = load_cloud_config()

        self._cloud_mode_lbl = ctk.CTkLabel(
            frame,
            text=self._cloud_mode_text(is_cloud_mode()),
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#4ade80" if is_cloud_mode() else "#9ca3af",
        )
        self._cloud_mode_lbl.pack(padx=16, pady=(0, 6), anchor="w")

        ctk.CTkLabel(
            frame,
            text="Connect multiple computers to the same online Turso (SQLite) database.\n"
                 "Credentials are stored locally in cloud_config.json next to the app.",
            font=ctk.CTkFont(size=12), text_color="#6b7280", justify="left",
        ).pack(padx=16, pady=(0, 8), anchor="w")

        url_row = ctk.CTkFrame(frame, fg_color="transparent")
        url_row.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(
            url_row, text="Turso URL:", width=110, anchor="w",
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._turso_url_entry = ctk.CTkEntry(
            url_row, width=480, height=36, font=ctk.CTkFont(size=12),
            placeholder_text="libsql://your-db-name.turso.io",
        )
        self._turso_url_entry.pack(side="left", fill="x", expand=True)
        if cfg["turso_url"]:
            self._turso_url_entry.insert(0, cfg["turso_url"])

        tok_row = ctk.CTkFrame(frame, fg_color="transparent")
        tok_row.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(
            tok_row, text="Auth Token:", width=110, anchor="w",
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._turso_token_entry = ctk.CTkEntry(
            tok_row, show="●", width=410, height=36, font=ctk.CTkFont(size=12),
            placeholder_text="eyJ...",
        )
        self._turso_token_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        if cfg["turso_token"]:
            self._turso_token_entry.insert(0, cfg["turso_token"])

        self._show_token_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            tok_row, text="Show", width=60,
            variable=self._show_token_var,
            font=ctk.CTkFont(size=12),
            command=self._toggle_token_visibility,
        ).pack(side="left")

        self._cloud_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12),
            text_color="#93c5fd", wraplength=640, justify="left",
        )
        self._cloud_status.pack(padx=16, pady=(4, 4), anchor="w")

        btn_row = ctk.CTkFrame(frame, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btn_row, text="Test Connection", width=140, height=38,
            fg_color="#374151", hover_color="#4b5563",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._test_turso,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row, text="☁  Save & Connect", width=155, height=38,
            fg_color="#166534", hover_color="#15803d",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._save_and_connect_turso,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row, text="⬆  Upload .db → Turso", width=175, height=38,
            fg_color="#7c3aed", hover_color="#6d28d9",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._upload_local_db_to_turso,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row, text="Use Local DB", width=120, height=38,
            fg_color="#7f1d1d", hover_color="#991b1b",
            font=ctk.CTkFont(size=12),
            command=self._disable_turso,
        ).pack(side="left")

    @staticmethod
    def _cloud_mode_text(active: bool) -> str:
        return "☁  Active Mode: Turso Cloud (Online Sync)" if active else "💾  Active Mode: Local SQLite (attendance.db)"

    def _refresh_cloud_mode_label(self) -> None:
        from models.database import is_cloud_mode
        active = is_cloud_mode()
        self._cloud_mode_lbl.configure(
            text=self._cloud_mode_text(active),
            text_color="#4ade80" if active else "#9ca3af",
        )
        root_app = getattr(self._app, "_app", self._app)
        if hasattr(root_app, "_refresh_db_badge"):
            root_app._refresh_db_badge()
        if hasattr(self, "_board_summary_lbl"):
            self._board_summary_lbl.configure(text=self._board_summary_text())
        if hasattr(self, "_creds_db_lbl"):
            has_json = bool((settings_model.get_setting("google_credentials_json") or "").strip())
            self._creds_db_lbl.configure(
                text=self._creds_db_badge_text(),
                text_color="#4ade80" if has_json else "#9ca3af",
            )

    def _toggle_token_visibility(self) -> None:
        self._turso_token_entry.configure(
            show="" if self._show_token_var.get() else "●"
        )

    def _run_cloud_task(self, status_msg: str, worker, on_done) -> None:
        import threading
        self._cloud_status.configure(text=status_msg, text_color="#93c5fd")
        holder: list = []

        def _bg() -> None:
            holder.append(worker())

        thread = threading.Thread(target=_bg, daemon=True)
        thread.start()

        def _poll() -> None:
            if thread.is_alive():
                self.after(100, _poll)
                return
            on_done(holder[0] if holder else (False, "Task failed unexpectedly."))

        _poll()

    def _test_turso(self) -> None:
        from models.turso_client import test_turso_connection
        url = self._turso_url_entry.get().strip()
        tok = self._turso_token_entry.get().strip()

        def _done(res: tuple[bool, str]) -> None:
            ok, msg = res
            self._cloud_status.configure(
                text=f"✓ {msg}" if ok else f"❌ {msg}",
                text_color="#4ade80" if ok else "#ff6b6b",
            )

        self._run_cloud_task(
            "Testing connection to Turso…",
            lambda: test_turso_connection(url, tok),
            _done,
        )

    def _save_and_connect_turso(self) -> None:
        from models.turso_client import test_turso_connection
        from models.database import save_cloud_config, close_connection, initialise_database

        url = self._turso_url_entry.get().strip()
        tok = self._turso_token_entry.get().strip()
        if not url or not tok:
            self._cloud_status.configure(
                text="Please enter both Turso URL and Auth Token.", text_color="#ff6b6b"
            )
            return

        def _done(res: tuple[bool, str]) -> None:
            ok, msg = res
            if not ok:
                self._cloud_status.configure(text=f"❌ {msg}", text_color="#ff6b6b")
                messagebox.showerror("Connection Failed", msg, parent=self._app)
                return
            try:
                save_cloud_config(True, url, tok)
                close_connection()
                initialise_database()
                self._refresh_cloud_mode_label()
                self._cloud_status.configure(
                    text=f"✓ Cloud mode enabled ({msg}).", text_color="#4ade80"
                )
                messagebox.showinfo(
                    "Turso Connected",
                    f"Connected to Turso Cloud ({msg}).\n\n"
                    "All attendance data will now sync online.",
                    parent=self._app,
                )
            except Exception as exc:
                log_error(f"_save_and_connect_turso failed: {exc}")
                self._cloud_status.configure(text=f"❌ {exc}", text_color="#ff6b6b")
                messagebox.showerror("Error", str(exc), parent=self._app)

        self._run_cloud_task(
            "Verifying Turso credentials…",
            lambda: test_turso_connection(url, tok),
            _done,
        )

    def _upload_local_db_to_turso(self) -> None:
        from models.database import DB_PATH, upload_local_db_to_turso

        url = self._turso_url_entry.get().strip()
        tok = self._turso_token_entry.get().strip()
        if not url or not tok:
            messagebox.showwarning(
                "Missing Credentials",
                "Please enter Turso URL and Auth Token first.",
                parent=self._app,
            )
            return

        initial_dir = str(Path(DB_PATH).parent)
        chosen = filedialog.askopenfilename(
            title="Select local attendance.db to upload to Turso",
            initialdir=initial_dir,
            filetypes=[("SQLite database", "*.db"), ("All files", "*.*")],
            parent=self._app,
        )
        if not chosen:
            return

        if not messagebox.askyesno(
            "Confirm Upload to Turso",
            f"Upload all data from:\n{chosen}\n\n"
            "This will REPLACE any existing data currently in the Turso cloud database.\n"
            "Proceed?",
            parent=self._app,
        ):
            return

        def _done(res: tuple[bool, str]) -> None:
            ok, msg = res
            if ok:
                self._cloud_status.configure(text=f"✓ {msg}", text_color="#4ade80")
                messagebox.showinfo("Upload Complete", msg, parent=self._app)
            else:
                self._cloud_status.configure(text=f"❌ {msg}", text_color="#ff6b6b")
                messagebox.showerror("Upload Failed", msg, parent=self._app)

        self._run_cloud_task(
            "Uploading local database to Turso…",
            lambda: upload_local_db_to_turso(chosen, url, tok),
            _done,
        )

    def _disable_turso(self) -> None:
        from models.database import save_cloud_config, close_connection, initialise_database

        url = self._turso_url_entry.get().strip()
        tok = self._turso_token_entry.get().strip()
        try:
            save_cloud_config(False, url, tok)
            close_connection()
            initialise_database()
            self._refresh_cloud_mode_label()
            self._cloud_status.configure(
                text="✓ Switched back to Local SQLite (attendance.db).",
                text_color="#4ade80",
            )
        except Exception as exc:
            log_error(f"_disable_turso failed: {exc}")
            messagebox.showerror("Error", str(exc), parent=self._app)

    # ── 0b. Yönetim Kurulu (Board Members) ───────────────────────────────────

    def _build_board_members_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Yönetim Kurulu (Board Members)")

        ctk.CTkLabel(
            frame,
            text="Seçili yönetim kurulu üyeleri normal şekilde kart okutabilir.\n"
                 "Gün kapatılırken (uygulama kapatıldığında) o gün yapılan ve kayıtlı oldukları\n"
                 "derslerde kart okutmamış olsalar bile otomatik 'Var' yazılırlar.",
            font=ctk.CTkFont(size=12), text_color="#6b7280", justify="left",
        ).pack(padx=16, pady=(0, 6), anchor="w")

        self._board_summary_lbl = ctk.CTkLabel(
            frame,
            text=self._board_summary_text(),
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#93c5fd",
            wraplength=640, justify="left",
        )
        self._board_summary_lbl.pack(padx=16, pady=(0, 8), anchor="w")

        ctk.CTkButton(
            frame, text="★  Yönetim Kurulu Seç…", width=210, height=38,
            fg_color="#2563eb", hover_color="#1d4ed8",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._open_board_picker,
        ).pack(padx=16, pady=(0, 14), anchor="w")

    @staticmethod
    def _board_summary_text() -> str:
        import controllers.student_controller as student_ctrl
        members = student_ctrl.get_board_members()
        if not members:
            return "Henüz yönetim kurulu üyesi seçilmedi."
        names = [f"{m['first_name']} {m['last_name']}" for m in members]
        preview = ", ".join(names[:8])
        if len(names) > 8:
            preview += f" (+{len(names) - 8} kişi daha)"
        return f"★ {len(members)} üye seçili: {preview}"

    def _open_board_picker(self) -> None:
        import controllers.student_controller as student_ctrl
        from utils.localization import turkish_lower

        all_students = student_ctrl.get_all_students()
        selected_ids: set[int] = {
            s["id"] for s in all_students if s["is_board_member"]
        }

        dlg = ctk.CTkToplevel(self._app)
        dlg.title("Yönetim Kurulu Seç")
        dlg.geometry("460x580")
        dlg.configure(fg_color="#1a1a2e")
        dlg.transient(self._app)
        dlg.grab_set()
        dlg.resizable(False, True)

        ctk.CTkLabel(
            dlg, text="★  Yönetim Kurulu Üyeleri",
            font=ctk.CTkFont(size=16, weight="bold"), text_color="#e0e0e0",
        ).pack(padx=16, pady=(14, 6), anchor="w")

        search_var = ctk.StringVar()
        search_entry = ctk.CTkEntry(
            dlg, textvariable=search_var,
            placeholder_text="İsim veya soyisim ara…",
            height=36, font=ctk.CTkFont(size=13),
        )
        search_entry.pack(fill="x", padx=16, pady=(0, 6))

        count_lbl = ctk.CTkLabel(
            dlg, text=f"{len(selected_ids)} kişi seçili",
            font=ctk.CTkFont(size=12), text_color="#93c5fd",
        )
        count_lbl.pack(padx=16, pady=(0, 4), anchor="w")

        scroll = ctk.CTkScrollableFrame(dlg, fg_color="#111125", corner_radius=8)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # Sort board members to top, then alphabetically
        sorted_students = sorted(
            all_students,
            key=lambda s: (
                0 if s["id"] in selected_ids else 1,
                turkish_lower(f"{s['first_name']} {s['last_name']}"),
            ),
        )

        def _toggle(sid: int, var: ctk.BooleanVar) -> None:
            if var.get():
                selected_ids.add(sid)
            else:
                selected_ids.discard(sid)
            count_lbl.configure(text=f"{len(selected_ids)} kişi seçili")

        def _render(*_args: object) -> None:
            for w in scroll.winfo_children():
                w.destroy()
            q = turkish_lower(search_var.get().strip())
            matches = [
                s for s in sorted_students
                if not q or q in turkish_lower(f"{s['first_name']} {s['last_name']}")
            ]
            if not matches:
                ctk.CTkLabel(
                    scroll, text="Öğrenci bulunamadı.",
                    font=ctk.CTkFont(size=12), text_color="#6b7280",
                ).pack(pady=20)
                return
            for s in matches:
                sid = s["id"]
                var = ctk.BooleanVar(value=sid in selected_ids)
                ctk.CTkCheckBox(
                    scroll,
                    text=f"{s['first_name']} {s['last_name']}",
                    variable=var,
                    font=ctk.CTkFont(size=13),
                    text_color="#e0e0e0",
                    command=lambda i=sid, v=var: _toggle(i, v),
                ).pack(anchor="w", padx=10, pady=4)

        search_var.trace_add("write", _render)
        _render()

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        def _save() -> None:
            ok, msg = student_ctrl.set_board_members(selected_ids)
            if not ok:
                messagebox.showerror("Error", msg, parent=dlg)
                return
            self._board_summary_lbl.configure(text=self._board_summary_text())
            dlg.destroy()

        ctk.CTkButton(
            btn_row, text="İptal", width=110, height=38,
            fg_color="#374151", hover_color="#4b5563",
            command=dlg.destroy,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row, text="Kaydet", width=140, height=38,
            fg_color="#166534", hover_color="#15803d",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=_save,
        ).pack(side="right")

    # ── 1. PIN change ─────────────────────────────────────────────────────────

    def _build_pin_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Change Admin PIN")

        row1 = ctk.CTkFrame(frame, fg_color="transparent")
        row1.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(
            row1, text="Current PIN:", width=130,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._current_pin = ctk.CTkEntry(
            row1, show="●", width=200, height=38, font=ctk.CTkFont(size=14),
        )
        self._current_pin.pack(side="left")

        row2 = ctk.CTkFrame(frame, fg_color="transparent")
        row2.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(
            row2, text="New PIN:", width=130,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._new_pin = ctk.CTkEntry(
            row2, show="●", width=200, height=38, font=ctk.CTkFont(size=14),
        )
        self._new_pin.pack(side="left")

        row3 = ctk.CTkFrame(frame, fg_color="transparent")
        row3.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(
            row3, text="Confirm New PIN:", width=130,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._confirm_pin = ctk.CTkEntry(
            row3, show="●", width=200, height=38, font=ctk.CTkFont(size=14),
        )
        self._confirm_pin.pack(side="left")

        self._pin_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#ff6b6b",
        )
        self._pin_status.pack(padx=16, pady=(0, 4))

        ctk.CTkButton(
            frame, text="Save PIN", width=140, height=38,
            fg_color="#2563eb", hover_color="#1d4ed8",
            command=self._save_pin,
        ).pack(padx=16, pady=(0, 14), anchor="w")

    # ── 2. Absence threshold ──────────────────────────────────────────────────

    def _build_threshold_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Absence Threshold")

        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 4))
        ctk.CTkLabel(
            row, text="Max absences before alert:", width=220,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._thresh_entry = ctk.CTkEntry(
            row, width=80, height=38, font=ctk.CTkFont(size=14),
        )
        self._thresh_entry.pack(side="left", padx=(0, 8))
        cur = settings_model.get_setting("absence_threshold") or "3"
        self._thresh_entry.insert(0, cur)

        self._thresh_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#ff6b6b",
        )
        self._thresh_status.pack(padx=16, pady=(0, 4))

        ctk.CTkButton(
            frame, text="Save Threshold", width=160, height=38,
            fg_color="#2563eb", hover_color="#1d4ed8",
            command=self._save_threshold,
        ).pack(padx=16, pady=(0, 14), anchor="w")


    # ── 2b. Section Mode ─────────────────────────────────────────────────────

    def _build_section_mode_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Section Mode")

        self._section_mode_var = ctk.BooleanVar(
            value=settings_model.get_setting("section_mode") == "1"
        )

        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=6)

        ctk.CTkSwitch(
            row, text="Enable Section Mode",
            variable=self._section_mode_var,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
            command=self._toggle_section_mode,
        ).pack(side="left")

        ctk.CTkLabel(
            row,
            text="When ON, each RFID scan opens a section picker before marking present.",
            font=ctk.CTkFont(size=11), text_color="#6b7280", wraplength=400,
        ).pack(side="left", padx=(16, 0))

    def _toggle_section_mode(self) -> None:
        val = "1" if self._section_mode_var.get() else "0"
        settings_model.set_setting("section_mode", val)

    # ── 3. Language ───────────────────────────────────────────────────────────

    def _build_language_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, t("lang_section"))

        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 4))
        ctk.CTkLabel(
            row, text=t("lang_label"), width=180,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")

        current_lang = settings_model.get_setting("language") or "en"
        self._lang_var = ctk.StringVar(
            value="English" if current_lang == "en" else "Türkçe"
        )
        lang_menu = ctk.CTkOptionMenu(
            row, values=["English", "Türkçe"],
            variable=self._lang_var,
            width=180, height=38,
            command=self._save_language,
        )
        lang_menu.pack(side="left")

        self._lang_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#4ade80",
        )
        self._lang_status.pack(padx=16, pady=(0, 14), anchor="w")

    # ── 4. Google Credentials ─────────────────────────────────────────────────

    def _build_credentials_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Google Credentials")

        ctk.CTkLabel(
            frame,
            text="Select the service-account JSON key file for Google Sheets access.\n"
                 "Its contents are stored inside the database so all computers share it automatically.",
            font=ctk.CTkFont(size=12), text_color="#6b7280", justify="left",
        ).pack(padx=16, pady=(0, 6), anchor="w")

        self._creds_db_lbl = ctk.CTkLabel(
            frame,
            text=self._creds_db_badge_text(),
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#4ade80" if (settings_model.get_setting("google_credentials_json") or "").strip() else "#9ca3af",
        )
        self._creds_db_lbl.pack(padx=16, pady=(0, 6), anchor="w")

        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 4))

        saved_path = settings_model.get_setting("google_credentials_path") or ""
        self._creds_var = ctk.StringVar(value=saved_path)
        self._creds_entry = ctk.CTkEntry(
            row, textvariable=self._creds_var,
            width=360, height=38, font=ctk.CTkFont(size=12),
            placeholder_text="Select a service-account .json file…",
        )
        self._creds_entry.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            row, text="Browse…", width=100, height=38,
            fg_color="#374151", hover_color="#4b5563",
            font=ctk.CTkFont(size=12),
            command=self._browse_credentials,
        ).pack(side="left")

        ctk.CTkButton(
            row, text="🗑  Delete", width=110, height=38,
            fg_color="#7f1d1d", hover_color="#991b1b",
            font=ctk.CTkFont(size=12),
            command=self._delete_credentials_path,
        ).pack(side="left", padx=(8, 0))

        self._creds_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#ff6b6b",
        )
        self._creds_status.pack(padx=16, pady=(0, 4))

        ctk.CTkButton(
            frame, text="Save to Database", width=160, height=38,
            fg_color="#2563eb", hover_color="#1d4ed8",
            command=self._save_credentials_path,
        ).pack(padx=16, pady=(0, 14), anchor="w")

    @staticmethod
    def _creds_db_badge_text() -> str:
        import json
        raw = (settings_model.get_setting("google_credentials_json") or "").strip()
        if not raw:
            return "Not stored in database yet (local path fallback only)."
        try:
            email = json.loads(raw).get("client_email", "")
            return f"✓ Stored in database ({email})" if email else "✓ Stored in database"
        except Exception:
            return "⚠ Stored JSON is invalid — please re-upload"

    # ── 5. Database backup ────────────────────────────────────────────────────

    def _build_backup_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Database Backup")

        ctk.CTkLabel(
            frame,
            text="Creates a timestamped copy of attendance.db in the backups/ folder.",
            font=ctk.CTkFont(size=12), text_color="#6b7280",
        ).pack(padx=16, pady=(0, 6), anchor="w")

        self._backup_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#ff6b6b",
        )
        self._backup_status.pack(padx=16, pady=(0, 4))

        btn_row = ctk.CTkFrame(frame, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btn_row, text="⬇  Backup Now", width=170, height=42,
            fg_color="#374151", hover_color="#4b5563",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._backup_now,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            btn_row, text="⬆  Restore Backup…", width=190, height=42,
            fg_color="#7c3aed", hover_color="#6d28d9",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._restore_backup,
        ).pack(side="left")

    # ── 6. Legacy import ──────────────────────────────────────────────────────

    def _build_import_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Legacy Google Sheets Import")

        ctk.CTkLabel(
            frame,
            text="Import students from a legacy attendance Google Sheet.\n"
                 "Uses the attendance threshold and credentials path configured above.",
            font=ctk.CTkFont(size=12), text_color="#6b7280",
            justify="left",
        ).pack(padx=16, pady=(0, 6), anchor="w")

        ctk.CTkButton(
            frame, text="Open Import Wizard…", width=200, height=42,
            fg_color="#7c3aed", hover_color="#6d28d9",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._open_import,
        ).pack(padx=16, pady=(0, 14), anchor="w")

    # ──────────────────────────────────────────────────────────────────────────
    # Action handlers
    # ──────────────────────────────────────────────────────────────────────────

    def _save_pin(self) -> None:
        current  = self._current_pin.get().strip()
        new_pin  = self._new_pin.get().strip()
        confirm  = self._confirm_pin.get().strip()

        stored_hash = settings_model.get_setting("admin_pin") or ""

        if stored_hash:
            matched, _upgrade = verify_pin(current, stored_hash)
            if not matched:
                self._pin_status.configure(
                    text="Current PIN is incorrect.", text_color="#ff6b6b"
                )
                return
        if not new_pin:
            self._pin_status.configure(
                text="New PIN cannot be empty.", text_color="#ff6b6b"
            )
            return
        if new_pin != confirm:
            self._pin_status.configure(
                text="New PINs do not match.", text_color="#ff6b6b"
            )
            return

        try:
            settings_model.set_setting("admin_pin", hash_pin(new_pin))
        except Exception as exc:
            log_error(f"settings_tab: failed to save PIN — {exc}")
            messagebox.showerror("Error", f"Could not save PIN:\n{exc}", parent=self._app)
            return

        self._current_pin.delete(0, "end")
        self._new_pin.delete(0, "end")
        self._confirm_pin.delete(0, "end")
        self._pin_status.configure(
            text="✓ PIN updated successfully.", text_color="#4ade80"
        )
        log_info("Admin PIN changed via settings tab.")
        self.after(3000, lambda: self._pin_status.configure(text=""))

    def _save_threshold(self) -> None:
        val = self._thresh_entry.get().strip()
        try:
            iv = int(val)
            if iv < 0:
                raise ValueError
        except ValueError:
            self._thresh_status.configure(
                text="Please enter a positive integer.", text_color="#ff6b6b"
            )
            return
        try:
            settings_model.set_setting("absence_threshold", str(iv))
        except Exception as exc:
            log_error(f"settings_tab: failed to save threshold — {exc}")
            messagebox.showerror("Error", f"Could not save threshold:\n{exc}", parent=self._app)
            return
        self._thresh_status.configure(
            text=f"✓ Threshold set to {iv}.", text_color="#4ade80"
        )
        log_info(f"Absence threshold set to {iv}.")
        self.after(3000, lambda: self._thresh_status.configure(text=""))

    def _save_language(self, value: str) -> None:
        code = "en" if value == "English" else "tr"
        try:
            settings_model.set_setting("language", code)
        except Exception as exc:
            log_error(f"settings_tab: failed to save language — {exc}")
            messagebox.showerror("Error", f"Could not save language setting:\n{exc}", parent=self._app)
            return
        # Apply the language globally and live-update the attendance tab if reachable
        set_language(code)
        # _app is AdminPanel; _app._app is the root App (which owns _attendance_tab)
        root_app = getattr(self._app, "_app", self._app)
        att_tab = getattr(root_app, "_attendance_tab", None)
        if att_tab is not None:
            att_tab._apply_language()
        log_info(f"Language preference set to '{code}'.")
        self._lang_status.configure(text=t("lang_restart_note"))
        self.after(5000, lambda: self._lang_status.configure(text=""))

    def _browse_credentials(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Google Service Account JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            parent=self,
        )
        if path:
            self._creds_var.set(path)

    def _save_credentials_path(self) -> None:
        import json

        path = self._creds_var.get().strip()
        if not path:
            self._creds_status.configure(
                text="Path cannot be empty.", text_color="#ff6b6b"
            )
            return
        if not os.path.isfile(path):
            self._creds_status.configure(
                text="File not found — please check the path.", text_color="#f59e0b"
            )
            return
        try:
            raw_json = Path(path).read_text(encoding="utf-8")
            parsed = json.loads(raw_json)
            if not isinstance(parsed, dict) or "client_email" not in parsed or "private_key" not in parsed:
                self._creds_status.configure(
                    text="Not a valid Google service-account JSON file.", text_color="#ff6b6b"
                )
                return
        except Exception as exc:
            self._creds_status.configure(
                text=f"Could not read JSON file: {exc}", text_color="#ff6b6b"
            )
            return

        try:
            settings_model.set_setting("google_credentials_json", raw_json)
            settings_model.set_setting("google_credentials_path", path)
        except Exception as exc:
            log_error(f"settings_tab: failed to save credentials — {exc}")
            messagebox.showerror("Error", f"Could not save credentials:\n{exc}", parent=self._app)
            return

        self._creds_db_lbl.configure(
            text=self._creds_db_badge_text(), text_color="#4ade80"
        )
        self._creds_status.configure(
            text="✓ Credentials saved into database (synced across all computers).",
            text_color="#4ade80",
        )
        log_info(f"Google credentials JSON saved to DB from: {path}")
        self.after(4000, lambda: self._creds_status.configure(text=""))

    def _delete_credentials_path(self) -> None:
        """Clear the saved Google credentials (JSON + path) from the database."""
        if not messagebox.askyesno(
            "Delete Credentials",
            "Remove the saved Google credentials from the database?\n"
            "You will need to upload a JSON file again before using Google Sheets features.",
            parent=self._app,
        ):
            return
        try:
            settings_model.set_setting("google_credentials_json", "")
            settings_model.set_setting("google_credentials_path", "")
        except Exception as exc:
            log_error(f"settings_tab: failed to delete credentials — {exc}")
            messagebox.showerror("Error", f"Could not remove credentials:\n{exc}", parent=self._app)
            return
        self._creds_var.set("")
        self._creds_db_lbl.configure(
            text=self._creds_db_badge_text(), text_color="#9ca3af"
        )
        self._creds_status.configure(
            text="✓ Credentials removed from database.", text_color="#4ade80"
        )
        log_info("Google credentials cleared by user.")
        self.after(3000, lambda: self._creds_status.configure(text=""))

    def _restore_backup(self) -> None:
        """Pick a backup file, safety-backup the live DB, overwrite it, then close."""
        from models.database import DB_PATH, close_connection
        backup_dir = Path(DB_PATH).parent / "backups"
        backup_dir.mkdir(exist_ok=True)

        chosen = filedialog.askopenfilename(
            title="Select a backup to restore",
            initialdir=str(backup_dir),
            filetypes=[("SQLite database", "*.db"), ("All files", "*.*")],
            parent=self._app,
        )
        if not chosen:
            return

        # Validate that the chosen file is a real SQLite database
        try:
            probe = sqlite3.connect(chosen)
            probe.execute("SELECT count(*) FROM sqlite_master;")
            probe.close()
        except sqlite3.DatabaseError:
            messagebox.showerror(
                "Invalid File",
                "The selected file is not a valid SQLite database.",
                parent=self._app,
            )
            return

        if not messagebox.askyesno(
            "Confirm Restore",
            f"Restore from:\n{chosen}\n\n"
            "A safety backup of the current database will be created first.\n"
            "The application will close after restoring — reopen it to continue.\n\n"
            "Proceed?",
            parent=self._app,
        ):
            return

        # Create a safety backup of the current live database first
        _perform_backup()

        # Close existing DB connections before overwriting
        try:
            close_connection()
        except Exception:
            pass

        try:
            # Use SQLite backup API for safe restore
            src_conn = sqlite3.connect(chosen)
            dst_conn = sqlite3.connect(str(DB_PATH))
            with dst_conn:
                src_conn.backup(dst_conn)
            dst_conn.close()
            src_conn.close()
            log_info(f"Database restored from backup: {chosen}")
        except (OSError, sqlite3.Error) as exc:
            log_error(f"Restore failed: {exc}")
            messagebox.showerror("Restore Failed", str(exc), parent=self._app)
            return

        messagebox.showinfo(
            "Restore Complete",
            "Database restored successfully.\nThe application will now close.",
            parent=self._app,
        )
        # Destroy the root App (not just the AdminPanel) so stale connections are gone
        root_app = getattr(self._app, "_app", self._app)
        root_app.destroy()

    def _backup_now(self) -> None:
        ok, result = _perform_backup()
        if ok:
            self._backup_status.configure(
                text=f"✓ Backup saved to:\n{result}", text_color="#4ade80"
            )
            messagebox.showinfo(
                "Backup Complete",
                f"Database backed up successfully:\n{result}",
                parent=self._app,
            )
        else:
            self._backup_status.configure(
                text=f"❌ Backup failed: {result}", text_color="#ff6b6b"
            )
            messagebox.showerror(
                "Backup Failed", f"Could not create backup:\n{result}", parent=self._app
            )
        self.after(5000, lambda: self._backup_status.configure(text=""))

    def _open_import(self) -> None:
        from views.dialogs.import_preview_dialog import ImportPreviewDialog
        dlg = ImportPreviewDialog(self._app)
        self._app.wait_window(dlg)
        if dlg.imported_count > 0:
            messagebox.showinfo(
                "Import Successful",
                f"{dlg.imported_count} student(s) were imported into the database.",
                parent=self._app,
            )

    def _push_sheets_summary(self) -> None:
        """Save the URL setting, then push the attendance summary to Google Sheets."""
        import threading

        url = self._sheets_summary_url.get().strip()
        if not url:
            self._sheets_summary_status.configure(
                text="Please enter a spreadsheet URL.", text_color="#ff6b6b"
            )
            self.after(4000, lambda: self._sheets_summary_status.configure(text=""))
            return

        # Persist the URL so it survives restarts
        try:
            settings_model.set_setting("sheets_summary_url", url)
        except Exception as exc:
            log_error(f"settings_tab: failed to save sheets_summary_url — {exc}")

        self._sheets_summary_status.configure(
            text="Pushing to Google Sheets…", text_color="#93c5fd"
        )

        self._push_result: tuple = (False, "")

        def _bg_push() -> None:
            self._push_result = attendance_ctrl.push_summary_to_sheets(url)

        thread = threading.Thread(target=_bg_push, daemon=True)
        thread.start()
        self._poll_push_thread(thread)

    def _poll_push_thread(self, thread) -> None:
        import threading
        if thread.is_alive():
            self.after(100, lambda: self._poll_push_thread(thread))
            return
        ok, result = self._push_result
        if ok:
            self._sheets_summary_status.configure(
                text=f"✓ {result}", text_color="#4ade80"
            )
            messagebox.showinfo("Push Complete", result, parent=self._app)
        else:
            self._sheets_summary_status.configure(
                text=f"❌ {result}", text_color="#ff6b6b"
            )
            messagebox.showerror("Push Failed", result, parent=self._app)
        self.after(6000, lambda: self._sheets_summary_status.configure(text=""))

    # ──────────────────────────────────────────────────────────────────────────
    # Public hook
    # ──────────────────────────────────────────────────────────────────────────

    # ── 8. Google Sheets Summary ─────────────────────────────────────────────

    def _build_sheets_summary_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Google Sheets Summary")

        ctk.CTkLabel(
            frame,
            text="Push a per-student attendance summary (attended/total) to a dedicated\n"
                 "'Attendance Summary' worksheet in the given Google Spreadsheet.",
            font=ctk.CTkFont(size=12), text_color="#6b7280",
            justify="left",
        ).pack(padx=16, pady=(0, 6), anchor="w")

        url_row = ctk.CTkFrame(frame, fg_color="transparent")
        url_row.pack(fill="x", padx=16, pady=(0, 4))

        ctk.CTkLabel(
            url_row, text="Spreadsheet URL", width=140,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")

        saved_url = settings_model.get_setting("sheets_summary_url") or ""
        self._sheets_summary_url = ctk.CTkEntry(
            url_row, width=440, height=38, font=ctk.CTkFont(size=12),
            placeholder_text="https://docs.google.com/spreadsheets/d/…",
        )
        self._sheets_summary_url.pack(side="left", fill="x", expand=True)
        if saved_url:
            self._sheets_summary_url.insert(0, saved_url)

        self._sheets_summary_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#4ade80",
            wraplength=600, justify="left",
        )
        self._sheets_summary_status.pack(padx=16, pady=(0, 4), anchor="w")

        ctk.CTkButton(
            frame, text="Push Summary to Sheets", width=220, height=42,
            fg_color="#166534", hover_color="#15803d",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._push_sheets_summary,
        ).pack(padx=16, pady=(0, 14), anchor="w")

    # ── Public hook ───────────────────────────────────────────────────────────

    # ── 9. Inactive Students ───────────────────────────────────────────

    def _build_inactive_section(self, outer: ctk.CTkScrollableFrame) -> None:
        frame = _section(outer, "Inactive Students")

        ctk.CTkLabel(
            frame,
            text="Students are automatically flagged inactive when they have"
                 " N consecutive absences.\n"
                 "An inactive student still scans normally but their banner flashes"
                 " purple as a visual alert.",
            font=ctk.CTkFont(size=12), text_color="#6b7280",
            justify="left", wraplength=580,
        ).pack(padx=16, pady=(0, 6), anchor="w")

        row = ctk.CTkFrame(frame, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 4))
        ctk.CTkLabel(
            row, text="Consecutive absences to mark inactive:", width=280,
            font=ctk.CTkFont(size=13), text_color="#c0c0d0",
        ).pack(side="left")
        self._inactive_thresh_entry = ctk.CTkEntry(
            row, width=80, height=38, font=ctk.CTkFont(size=14),
        )
        self._inactive_thresh_entry.pack(side="left", padx=(0, 8))
        cur_thresh = settings_model.get_setting("inactive_threshold") or "3"
        self._inactive_thresh_entry.insert(0, cur_thresh)

        self._inactive_status = ctk.CTkLabel(
            frame, text="", font=ctk.CTkFont(size=12), text_color="#4ade80",
            wraplength=580, justify="left",
        )
        self._inactive_status.pack(padx=16, pady=(0, 4), anchor="w")

        btn_row = ctk.CTkFrame(frame, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btn_row, text="Save Threshold", width=160, height=38,
            fg_color="#2563eb", hover_color="#1d4ed8",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_inactive_threshold,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            btn_row, text="Refresh Inactive Status Now", width=220, height=38,
            fg_color="#374151", hover_color="#4b5563",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._refresh_inactive_status,
        ).pack(side="left")

    # ── 10. (Removed — Daily Report is now in the Reports tab) ──────

    # ─────────────────────────────────────────────────────────────────────────────
    # Inactive handlers
    # ─────────────────────────────────────────────────────────────────────────────

    def _save_inactive_threshold(self) -> None:
        val = self._inactive_thresh_entry.get().strip()
        try:
            iv = int(val)
            if iv < 1:
                raise ValueError
        except ValueError:
            self._inactive_status.configure(
                text="Please enter a positive integer (minimum 1).",
                text_color="#ff6b6b",
            )
            return
        try:
            settings_model.set_setting("inactive_threshold", str(iv))
        except Exception as exc:
            log_error(f"settings_tab: failed to save inactive_threshold — {exc}")
            messagebox.showerror("Error", f"Could not save setting:\n{exc}", parent=self._app)
            return
        self._inactive_status.configure(
            text=f"✓ Inactive threshold set to {iv} consecutive absences.",
            text_color="#4ade80",
        )
        log_info(f"Inactive threshold set to {iv}.")
        self.after(3000, lambda: self._inactive_status.configure(text=""))

    def _refresh_inactive_status(self) -> None:
        """Recompute inactive flags for all students and report how many changed."""
        try:
            became_inactive, became_active = attendance_ctrl.refresh_inactive_status_all()
            msg = (
                f"✓ Done — {became_inactive} student(s) newly inactive, "
                f"{became_active} re-activated."
            )
            self._inactive_status.configure(text=msg, text_color="#4ade80")
            messagebox.showinfo("Inactive Status Refreshed", msg, parent=self._app)
        except Exception as exc:
            log_error(f"_refresh_inactive_status: {exc}")
            messagebox.showerror("Error", str(exc), parent=self._app)
        self.after(5000, lambda: self._inactive_status.configure(text=""))

    def on_tab_selected(self) -> None:
        pass
