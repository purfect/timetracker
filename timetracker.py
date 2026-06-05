#!/usr/bin/env python3
"""
SQLite-Zeittracker mit grafischer Oberflaeche.
"""

from __future__ import annotations

import csv
import calendar
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path


DB_PATH = Path(__file__).with_suffix(".sqlite3")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
MIN_BLOCK_MINUTES = 15
WEEKDAY_NAMES = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


@dataclass(frozen=True)
class Topic:
    id: int
    name: str
    konto: str


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            konto TEXT NOT NULL,
            kontierung_id INTEGER,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS kontierungen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic_id INTEGER NOT NULL REFERENCES topics(id),
            topic_name TEXT,
            konto_name TEXT,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            actual_minutes INTEGER,
            billed_minutes INTEGER,
            paused_at TEXT,
            paused_minutes INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((ended_at IS NULL AND actual_minutes IS NULL AND billed_minutes IS NULL)
                OR (ended_at IS NOT NULL AND actual_minutes IS NOT NULL AND billed_minutes IS NOT NULL))
        );

        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            remind_at TEXT NOT NULL,
            note TEXT NOT NULL,
            repeat_weekday INTEGER,
            triggered_at TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_entries_started_at ON entries(started_at);
        CREATE INDEX IF NOT EXISTS idx_entries_topic_id ON entries(topic_id);
        CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(triggered_at, remind_at);
        """
    )
    migrate_db(conn)
    conn.commit()


def migrate_db(conn: sqlite3.Connection) -> None:
    topic_columns = {row["name"] for row in conn.execute("PRAGMA table_info(topics)").fetchall()}
    if "kontierung_id" not in topic_columns:
        conn.execute("ALTER TABLE topics ADD COLUMN kontierung_id INTEGER")
    entry_columns = {row["name"] for row in conn.execute("PRAGMA table_info(entries)").fetchall()}
    if "topic_name" not in entry_columns:
        conn.execute("ALTER TABLE entries ADD COLUMN topic_name TEXT")
    if "konto_name" not in entry_columns:
        conn.execute("ALTER TABLE entries ADD COLUMN konto_name TEXT")
    if "paused_at" not in entry_columns:
        conn.execute("ALTER TABLE entries ADD COLUMN paused_at TEXT")
    if "paused_minutes" not in entry_columns:
        conn.execute("ALTER TABLE entries ADD COLUMN paused_minutes INTEGER NOT NULL DEFAULT 0")
    reminder_columns = {row["name"] for row in conn.execute("PRAGMA table_info(reminders)").fetchall()}
    if "repeat_weekday" not in reminder_columns:
        conn.execute("ALTER TABLE reminders ADD COLUMN repeat_weekday INTEGER")

    created_at = format_dt(now())
    conn.execute(
        """
        INSERT OR IGNORE INTO kontierungen (name, active, created_at)
        SELECT DISTINCT konto, 1, ?
        FROM topics
        WHERE konto IS NOT NULL AND konto <> ''
        """,
        (created_at,),
    )
    conn.execute(
        """
        UPDATE topics
        SET kontierung_id = (
            SELECT k.id
            FROM kontierungen k
            WHERE k.name = topics.konto
        )
        WHERE kontierung_id IS NULL
          AND konto IS NOT NULL
          AND konto <> ''
        """
    )
    conn.execute(
        """
        UPDATE entries
        SET topic_name = (
                SELECT t.name
                FROM topics t
                WHERE t.id = entries.topic_id
            ),
            konto_name = (
                SELECT COALESCE(k.name, t.konto)
                FROM topics t
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE t.id = entries.topic_id
            )
        WHERE topic_name IS NULL
           OR topic_name = ''
           OR konto_name IS NULL
           OR konto_name = ''
        """
    )


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


def format_dt(value: datetime) -> str:
    return value.strftime(TIME_FORMAT)


def parse_db_dt(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT)


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Datum muss YYYY-MM-DD sein") from exc


def parse_time(value: str) -> time:
    try:
        return time.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Uhrzeit muss HH:MM oder HH:MM:SS sein") from exc


def parse_datetime_arg(value: str, default_day: date | None = None) -> datetime:
    if " " in value or "T" in value:
        normalized = value.replace("T", " ")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError("Datum/Zeit muss YYYY-MM-DD HH:MM sein") from exc

    if default_day is None:
        default_day = date.today()
    return datetime.combine(default_day, parse_time(value))


def rounded_minutes(started_at: datetime, ended_at: datetime) -> tuple[int, int]:
    if ended_at <= started_at:
        raise ValueError("Ende muss nach Start liegen")

    seconds = int((ended_at - started_at).total_seconds())
    actual = max(1, (seconds + 59) // 60)
    billed = max(MIN_BLOCK_MINUTES, ((actual + MIN_BLOCK_MINUTES - 1) // MIN_BLOCK_MINUTES) * MIN_BLOCK_MINUTES)
    return actual, billed


def rounded_active_minutes(started_at: datetime, ended_at: datetime, paused_minutes: int = 0) -> tuple[int, int]:
    actual, _billed = rounded_minutes(started_at, ended_at)
    active = max(1, actual - max(0, paused_minutes))
    billed = max(MIN_BLOCK_MINUTES, ((active + MIN_BLOCK_MINUTES - 1) // MIN_BLOCK_MINUTES) * MIN_BLOCK_MINUTES)
    return active, billed


def week_bounds(day: date) -> tuple[date, date]:
    start_day = day - timedelta(days=day.weekday())
    return start_day, start_day + timedelta(days=6)


def next_weekday_datetime(start_day: date, reminder_time: time, weekday: int) -> datetime:
    days_until = (weekday - start_day.weekday()) % 7
    return datetime.combine(start_day + timedelta(days=days_until), reminder_time).replace(microsecond=0)


def next_recurring_reminder_after(previous: datetime, weekday: int, after: datetime) -> datetime:
    candidate_day = max(previous.date() + timedelta(days=1), after.date())
    candidate = next_weekday_datetime(candidate_day, previous.time(), weekday)
    if candidate <= after:
        candidate = next_weekday_datetime(candidate.date() + timedelta(days=1), previous.time(), weekday)
    return candidate


def initial_display_day(db_path: Path = DB_PATH) -> date:
    try:
        with connect(db_path) as conn:
            row = conn.execute(
                """
                SELECT date(started_at) AS work_day
                FROM entries
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
    except sqlite3.Error:
        return date.today()

    if row is None or row["work_day"] is None:
        return date.today()
    return parse_date(row["work_day"])


def get_running_entry(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT e.*,
               COALESCE(e.topic_name, t.name) AS display_topic_name,
               COALESCE(e.konto_name, k.name, t.konto) AS konto
        FROM entries e
        JOIN topics t ON t.id = e.topic_id
        LEFT JOIN kontierungen k ON k.id = t.kontierung_id
        WHERE e.ended_at IS NULL
        ORDER BY e.started_at DESC
        LIMIT 1
        """
    ).fetchone()


def require_no_running_entry(conn: sqlite3.Connection) -> None:
    running = get_running_entry(conn)
    if running is not None:
        raise SystemExit(
            "Es laeuft bereits ein Eintrag: "
            f"{running['display_topic_name']} seit {running['started_at']}. Erst 'stop' ausfuehren."
        )


def minutes_as_hours(minutes: int) -> str:
    return f"{minutes / 60:.2f} h"


class TimeTrackerApp:
    def __init__(self, root, db_path: Path) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.root = root
        self.db_path = db_path
        self.topics_by_label: dict[str, Topic] = {}
        self.kontierungen: list[str] = []

        root.title("Zeittracker")
        root.geometry("1020x700")
        root.minsize(880, 580)

        display_day = initial_display_day(self.db_path)
        current_week_start, current_week_end = week_bounds(display_day)

        self.status_var = tk.StringVar(value="Bereit")
        self.running_var = tk.StringVar(value="Kein laufender Eintrag.")
        self.topic_var = tk.StringVar()
        self.note_var = tk.StringVar()
        self.new_topic_var = tk.StringVar()
        self.new_kontierung_var = tk.StringVar()
        self.log_topic_var = tk.StringVar()
        self.log_date_var = tk.StringVar(value=date.today().isoformat())
        self.log_start_var = tk.StringVar()
        self.log_end_var = tk.StringVar()
        self.log_minutes_var = tk.StringVar()
        self.log_note_var = tk.StringVar()
        self.from_var = tk.StringVar(value=current_week_start.isoformat())
        self.to_var = tk.StringVar(value=current_week_end.isoformat())
        self.week_date_var = tk.StringVar(value=display_day.isoformat())
        self.report_period_var = tk.StringVar()
        self.search_query_var = tk.StringVar()

        self.build_ui()
        self.build_menu()
        self.refresh_all()
        self.tick()

    def build_menu(self) -> None:
        menu_bar = self.tk.Menu(self.root)

        file_menu = self.tk.Menu(menu_bar, tearoff=False)
        file_menu.add_command(label="Backup erstellen", command=self.backup_database)
        file_menu.add_separator()
        file_menu.add_command(label="Beenden", command=self.root.destroy)

        kontierung_menu = self.tk.Menu(menu_bar, tearoff=False)
        kontierung_menu.add_command(
            label="Neuer Kontierungspunkt",
            command=self.open_kontierung_dialog,
        )
        kontierung_menu.add_command(
            label="Neues Thema",
            command=self.open_topic_dialog,
        )
        kontierung_menu.add_command(
            label="Themen verwalten",
            command=self.open_topic_management_dialog,
        )
        kontierung_menu.add_separator()
        kontierung_menu.add_command(label="Aktualisieren", command=self.refresh_all)

        menu_bar.add_cascade(label="Datei", menu=file_menu)
        menu_bar.add_cascade(label="Kontierung", menu=kontierung_menu)
        menu_bar.add_command(label="Erinnerungen", command=self.open_reminders_dialog)
        self.root.config(menu=menu_bar)

    def toggle_reports(self) -> None:
        """Toggle visibility of reports section."""
        if self.reports_paned.winfo_viewable():
            # Reports sind sichtbar, verstecken
            self.reports_paned.grid_remove()
            self.toggle_button.configure(text="► Reports anzeigen")
            self.outer.rowconfigure(3, weight=0)  # Platz freigeben
            self.root.minsize(880, 280)  # Kleinere minimale Höhe ohne Reports
        else:
            # Reports sind versteckt, zeigen
            self.reports_paned.grid()
            self.toggle_button.configure(text="▼ Reports ausblenden")
            self.outer.rowconfigure(3, weight=1)  # Platz für Reports reservieren
            self.root.minsize(880, 580)  # Ursprüngliche minimale Größe mit Reports
        
        # Fenster auf minimale erforderliche Größe anpassen
        self.root.update_idletasks()
        self.root.geometry("")  # Reset geometry, lässt Tk die Größe neu berechnen

    def build_ui(self) -> None:
        ttk = self.ttk

        outer = ttk.Frame(self.root, padding=12)
        self.outer = outer  # Speichern für später
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=0)  # Keine Gewichtung beim Start (Reports sind eingeklappt)

        status_frame = ttk.LabelFrame(outer, text="Aktuell", padding=10)
        status_frame.grid(row=0, column=0, sticky="ew")
        status_frame.columnconfigure(1, weight=1)

        self.running_indicator = self.tk.Canvas(status_frame, width=16, height=16, highlightthickness=0)
        self.running_indicator.grid(row=0, column=0, sticky="w", pady=(0, 8))
        self.running_indicator_dot = self.running_indicator.create_oval(
            3, 3, 13, 13, fill="#8a8a8a", outline="#666666"
        )
        ttk.Label(status_frame, textvariable=self.running_var, font=("", 11, "bold")).grid(
            row=0, column=1, columnspan=5, sticky="w", padx=(6, 0), pady=(0, 8)
        )
        ttk.Label(status_frame, text="Thema").grid(row=1, column=0, sticky="w")
        self.topic_combo = ttk.Combobox(status_frame, textvariable=self.topic_var, state="readonly", width=34)
        self.topic_combo.grid(row=1, column=1, sticky="ew", padx=(6, 12))
        ttk.Label(status_frame, text="Notiz").grid(row=1, column=2, sticky="w")
        ttk.Entry(status_frame, textvariable=self.note_var).grid(row=1, column=3, sticky="ew", padx=(6, 12))
        status_frame.columnconfigure(3, weight=1)
        ttk.Button(status_frame, text="Start", command=self.start_entry).grid(row=1, column=4, padx=(0, 6))
        self.pause_button = ttk.Button(status_frame, text="Pause", command=self.toggle_pause_entry)
        self.pause_button.grid(row=1, column=5, padx=(0, 6))
        self.stop_button = self.tk.Button(
            status_frame,
            text="Stop",
            command=self.stop_entry,
            padx=10,
            pady=2,
            relief="raised",
            borderwidth=1,
        )
        self.stop_button.grid(row=1, column=6)

        topic_frame = ttk.LabelFrame(outer, text="Thema anlegen", padding=10)
        topic_frame.grid(row=1, column=0, sticky="ew", pady=(10, 10))
        topic_frame.columnconfigure(1, weight=1)
        topic_frame.columnconfigure(3, weight=1)
        ttk.Label(topic_frame, text="Thema").grid(row=0, column=0, sticky="w")
        ttk.Entry(topic_frame, textvariable=self.new_topic_var).grid(row=0, column=1, sticky="ew", padx=(6, 12))
        ttk.Label(topic_frame, text="Kontierung").grid(row=0, column=2, sticky="w")
        self.new_kontierung_combo = ttk.Combobox(
            topic_frame, textvariable=self.new_kontierung_var, state="readonly"
        )
        self.new_kontierung_combo.grid(row=0, column=3, sticky="ew", padx=(6, 12))
        ttk.Button(topic_frame, text="Speichern", command=self.add_topic).grid(row=0, column=4)

        # Toggle button frame
        toggle_frame = ttk.Frame(outer)
        toggle_frame.grid(row=2, column=0, sticky="ew", pady=(10, 8))
        self.toggle_button = ttk.Button(toggle_frame, text="► Reports anzeigen", command=self.toggle_reports)
        self.toggle_button.pack(side="left")
        
        # Notebook with Reports
        self.reports_paned = ttk.Frame(outer)
        self.reports_paned.grid(row=3, column=0, sticky="nsew")
        
        notebook = ttk.Notebook(self.reports_paned)
        notebook.pack(fill="both", expand=True)

        self.entries_tab = ttk.Frame(notebook, padding=10)
        self.report_tab = ttk.Frame(notebook, padding=10)
        self.week_tab = ttk.Frame(notebook, padding=10)
        self.manual_tab = ttk.Frame(notebook, padding=10)
        self.search_tab = ttk.Frame(notebook, padding=10)
        notebook.add(self.entries_tab, text="Eintraege")
        notebook.add(self.report_tab, text="Report")
        notebook.add(self.week_tab, text="Woche")
        notebook.add(self.manual_tab, text="Manuell buchen")
        notebook.add(self.search_tab, text="Suche")

        self.build_entries_tab()
        self.build_report_tab()
        self.build_week_tab()
        self.build_manual_tab()
        self.build_search_tab()

        footer = ttk.Frame(outer)
        footer.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        ttk.Button(footer, text="Aktualisieren", command=self.refresh_all).grid(row=0, column=1, padx=(0, 6))
        ttk.Button(footer, text="CSV Export", command=self.export_csv).grid(row=0, column=2)
        
        # Reports standardmäßig eingeklappt
        self.reports_paned.grid_remove()
        self.outer.rowconfigure(3, weight=0)  # Kein extra Platz für versteckte Reports
        self.root.minsize(880, 280)
        
        # Fenster neu berechnen nach Verstecken der Reports
        self.root.after(100, lambda: (self.root.update_idletasks(), self.root.geometry("")))

    def build_entries_tab(self) -> None:
        ttk = self.ttk
        self.entries_tab.rowconfigure(1, weight=1)
        self.entries_tab.columnconfigure(0, weight=1)

        filters = ttk.Frame(self.entries_tab)
        filters.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(filters, text="Von").pack(side="left")
        self.date_input(filters, self.from_var).pack(side="left", padx=(6, 12))
        ttk.Label(filters, text="Bis").pack(side="left")
        self.date_input(filters, self.to_var).pack(side="left", padx=(6, 12))
        ttk.Button(filters, text="Zeitraum laden", command=self.refresh_entries_and_report).pack(side="left")
        ttk.Button(filters, text="Eintrag loeschen", command=self.delete_selected_entry).pack(side="right")
        ttk.Button(filters, text="Eintrag bearbeiten", command=self.edit_selected_entry).pack(side="right", padx=(0, 8))

        columns = ("id", "start", "end", "topic", "konto", "actual", "billed", "note")
        self.entries_tree = ttk.Treeview(self.entries_tab, columns=columns, show="headings")
        labels = {
            "id": "ID",
            "start": "Start",
            "end": "Ende",
            "topic": "Thema",
            "konto": "Kontierung",
            "actual": "Dauer",
            "billed": "Kontiert",
            "note": "Notiz",
        }
        widths = {"id": 50, "start": 145, "end": 145, "topic": 180, "konto": 90, "actual": 70, "billed": 80, "note": 220}
        for column in columns:
            self.entries_tree.heading(column, text=labels[column])
            self.entries_tree.column(column, width=widths[column], anchor="w")
        self.entries_tree.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self.entries_tab, orient="vertical", command=self.entries_tree.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.entries_tree.configure(yscrollcommand=scrollbar.set)

    def build_report_tab(self) -> None:
        ttk = self.ttk
        self.report_tab.rowconfigure(2, weight=1)
        self.report_tab.rowconfigure(5, weight=1)
        self.report_tab.columnconfigure(0, weight=1)

        filters = ttk.Frame(self.report_tab)
        filters.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(filters, text="Woche").pack(side="left")
        ttk.Button(filters, text="<-", command=lambda: self.shift_report_week(-1)).pack(side="left", padx=(8, 4))
        ttk.Button(filters, text="aktuell", command=self.set_current_report_week).pack(side="left", padx=(0, 4))
        ttk.Button(filters, text="->", command=lambda: self.shift_report_week(1)).pack(side="left")
        ttk.Label(filters, textvariable=self.report_period_var).pack(side="left", padx=(12, 0))

        ttk.Label(self.report_tab, text="Nach Thema", font=("", 10, "bold")).grid(
            row=1, column=0, sticky="w", pady=(0, 4)
        )
        columns = ("date", "weekday", "topic", "konto", "entries", "actual", "billed", "hours")
        self.report_tree = ttk.Treeview(self.report_tab, columns=columns, show="headings")
        labels = {
            "date": "Datum",
            "weekday": "Wochentag",
            "topic": "Thema",
            "konto": "Kontierung",
            "entries": "Eintraege",
            "actual": "Dauer",
            "billed": "Kontiert",
            "hours": "Kontiert h",
        }
        widths = {
            "date": 100,
            "weekday": 130,
            "topic": 190,
            "konto": 120,
            "entries": 80,
            "actual": 90,
            "billed": 100,
            "hours": 100,
        }
        for column in columns:
            self.report_tree.heading(column, text=labels[column])
            self.report_tree.column(column, width=widths[column], anchor="w")
        self.report_tree.grid(row=2, column=0, sticky="nsew")
        report_scrollbar = ttk.Scrollbar(self.report_tab, orient="vertical", command=self.report_tree.yview)
        report_scrollbar.grid(row=2, column=1, sticky="ns")
        self.report_tree.configure(yscrollcommand=report_scrollbar.set)
        self.summary_var = self.tk.StringVar()
        ttk.Label(self.report_tab, textvariable=self.summary_var, font=("", 10, "bold")).grid(
            row=3, column=0, sticky="w", pady=(8, 10)
        )

        ttk.Label(self.report_tab, text="Zusammenfassung nach Kontierung", font=("", 10, "bold")).grid(
            row=4, column=0, sticky="w", pady=(0, 4)
        )
        self.konto_summary_notebook = ttk.Notebook(self.report_tab)
        self.konto_summary_notebook.grid(row=5, column=0, columnspan=2, sticky="nsew")

        self.konto_summary_trees = {}
        konto_columns = ("date", "konto", "entries", "actual", "billed", "hours")
        konto_labels = {
            "date": "Datum",
            "konto": "Kontierung",
            "entries": "Eintraege",
            "actual": "Dauer",
            "billed": "Kontiert",
            "hours": "Kontiert h",
        }
        konto_widths = {
            "date": 100,
            "konto": 220,
            "entries": 80,
            "actual": 90,
            "billed": 100,
            "hours": 100,
        }
        for weekday in WEEKDAY_NAMES:
            weekday_frame = ttk.Frame(self.konto_summary_notebook)
            weekday_frame.rowconfigure(0, weight=1)
            weekday_frame.columnconfigure(0, weight=1)
            tree = ttk.Treeview(weekday_frame, columns=konto_columns, show="headings", height=7)
            for column in konto_columns:
                tree.heading(column, text=konto_labels[column])
                tree.column(column, width=konto_widths[column], anchor="w")
            tree.grid(row=0, column=0, sticky="nsew")
            scrollbar = ttk.Scrollbar(weekday_frame, orient="vertical", command=tree.yview)
            scrollbar.grid(row=0, column=1, sticky="ns")
            tree.configure(yscrollcommand=scrollbar.set)
            self.konto_summary_trees[weekday] = tree
            self.konto_summary_notebook.add(weekday_frame, text=weekday)

        self.konto_summary_var = self.tk.StringVar()
        ttk.Label(self.report_tab, textvariable=self.konto_summary_var, font=("", 10, "bold")).grid(
            row=6, column=0, sticky="w", pady=(8, 0)
        )

    def build_week_tab(self) -> None:
        ttk = self.ttk
        self.week_tab.rowconfigure(1, weight=1)
        self.week_tab.rowconfigure(4, weight=1)
        self.week_tab.columnconfigure(0, weight=1)

        filters = ttk.Frame(self.week_tab)
        filters.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(filters, text="Datum in der Woche").pack(side="left")
        self.date_input(filters, self.week_date_var).pack(side="left", padx=(6, 12))
        ttk.Button(filters, text="Woche laden", command=self.refresh_week).pack(side="left")
        ttk.Button(filters, text="Aktuelle Woche", command=self.set_current_week).pack(side="left", padx=(8, 0))

        columns = ("weekday", "date", "topic", "konto", "entries", "actual", "billed", "hours")
        self.week_tree = ttk.Treeview(self.week_tab, columns=columns, show="headings")
        labels = {
            "weekday": "Wochentag",
            "date": "Datum",
            "topic": "Thema",
            "konto": "Kontierung",
            "entries": "Eintraege",
            "actual": "Dauer",
            "billed": "Kontiert",
            "hours": "Kontiert h",
        }
        widths = {
            "weekday": 110,
            "date": 100,
            "topic": 210,
            "konto": 110,
            "entries": 80,
            "actual": 90,
            "billed": 100,
            "hours": 100,
        }
        for column in columns:
            self.week_tree.heading(column, text=labels[column])
            self.week_tree.column(column, width=widths[column], anchor="w")
        self.week_tree.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self.week_tab, orient="vertical", command=self.week_tree.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.week_tree.configure(yscrollcommand=scrollbar.set)

        self.week_summary_var = self.tk.StringVar()
        ttk.Label(self.week_tab, textvariable=self.week_summary_var, font=("", 10, "bold")).grid(
            row=2, column=0, sticky="w", pady=(8, 0)
        )

        ttk.Label(self.week_tab, text="Zusammenfassung nach Kontierung", font=("", 10, "bold")).grid(
            row=3, column=0, sticky="w", pady=(8, 4)
        )
        konto_columns = ("konto", "entries", "actual", "billed", "hours")
        self.week_konto_tree = ttk.Treeview(self.week_tab, columns=konto_columns, show="headings")
        konto_labels = {
            "konto": "Kontierung",
            "entries": "Eintraege",
            "actual": "Dauer",
            "billed": "Kontiert",
            "hours": "Kontiert h",
        }
        konto_widths = {
            "konto": 220,
            "entries": 80,
            "actual": 90,
            "billed": 100,
            "hours": 100,
        }
        for column in konto_columns:
            self.week_konto_tree.heading(column, text=konto_labels[column])
            self.week_konto_tree.column(column, width=konto_widths[column], anchor="w")
        self.week_konto_tree.grid(row=4, column=0, sticky="nsew")
        konto_scrollbar = ttk.Scrollbar(self.week_tab, orient="vertical", command=self.week_konto_tree.yview)
        konto_scrollbar.grid(row=4, column=1, sticky="ns")
        self.week_konto_tree.configure(yscrollcommand=konto_scrollbar.set)

    def build_manual_tab(self) -> None:
        ttk = self.ttk
        form = ttk.Frame(self.manual_tab)
        form.grid(row=0, column=0, sticky="nw")

        ttk.Label(form, text="Thema").grid(row=0, column=0, sticky="w", pady=4)
        self.log_topic_combo = ttk.Combobox(form, textvariable=self.log_topic_var, state="readonly", width=34)
        self.log_topic_combo.grid(row=0, column=1, sticky="ew", pady=4, padx=(8, 0))
        ttk.Label(form, text="Datum").grid(row=1, column=0, sticky="w", pady=4)
        self.date_input(form, self.log_date_var).grid(row=1, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Label(form, text="Start").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.log_start_var, width=14).grid(row=2, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Label(form, text="Ende").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.log_end_var, width=14).grid(row=3, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Label(form, text="oder nur Minuten").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.log_minutes_var, width=14).grid(row=4, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Label(form, text="Notiz").grid(row=5, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.log_note_var, width=48).grid(row=5, column=1, sticky="ew", pady=4, padx=(8, 0))
        ttk.Button(form, text="Buchen", command=self.add_manual_entry).grid(row=6, column=1, sticky="w", pady=(10, 0), padx=(8, 0))

    def build_search_tab(self) -> None:
        ttk = self.ttk
        self.search_tab.rowconfigure(1, weight=1)
        self.search_tab.columnconfigure(0, weight=1)

        filters = ttk.Frame(self.search_tab)
        filters.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(filters, text="Suchen nach").pack(side="left")
        self.search_entry = ttk.Entry(filters, textvariable=self.search_query_var, width=50)
        self.search_entry.pack(side="left", padx=(6, 12))
        self.search_entry.bind("<Return>", lambda _event: self.refresh_search())
        ttk.Button(filters, text="Suchen", command=self.refresh_search).pack(side="left")

        columns = ("id", "start", "end", "topic", "konto", "actual", "billed", "note")
        self.search_tree = ttk.Treeview(self.search_tab, columns=columns, show="headings")
        labels = {
            "id": "ID",
            "start": "Start",
            "end": "Ende",
            "topic": "Thema",
            "konto": "Kontierung",
            "actual": "Dauer",
            "billed": "Kontiert",
            "note": "Notiz",
        }
        widths = {"id": 50, "start": 145, "end": 145, "topic": 180, "konto": 90, "actual": 70, "billed": 80, "note": 220}
        for column in columns:
            self.search_tree.heading(column, text=labels[column])
            self.search_tree.column(column, width=widths[column], anchor="w")
        self.search_tree.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self.search_tab, orient="vertical", command=self.search_tree.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.search_tree.configure(yscrollcommand=scrollbar.set)
        self.search_tree.bind("<Double-1>", lambda _event: self.edit_search_entry())

    def refresh_search(self) -> None:
        for item in self.search_tree.get_children():
            self.search_tree.delete(item)

        query = self.search_query_var.get().strip()
        if not query:
            return

        try:
            with connect(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT e.id,
                           COALESCE(e.topic_name, t.name) AS name,
                           COALESCE(e.konto_name, k.name, t.konto) AS konto,
                           e.started_at, e.ended_at,
                           e.actual_minutes, e.billed_minutes, e.note
                    FROM entries e
                    JOIN topics t ON t.id = e.topic_id
                    LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                    WHERE e.note LIKE ?
                       OR t.name LIKE ?
                       OR k.name LIKE ?
                       OR t.konto LIKE ?
                    ORDER BY e.started_at DESC, e.id DESC
                    """,
                    (f"%{query}%", f"%{query}%", f"%{query}%", f"%{query}%"),
                ).fetchall()

            for row in rows:
                self.search_tree.insert(
                    "",
                    "end",
                    values=(
                        row["id"],
                        row["started_at"],
                        row["ended_at"] or "laeuft",
                        row["name"],
                        row["konto"],
                        row["actual_minutes"] or "",
                        row["billed_minutes"] or "",
                        row["note"],
                    ),
                )
        except sqlite3.Error as exc:
            self.show_error(exc)

    def edit_search_entry(self) -> None:
        selected = self.search_tree.selection()
        if not selected:
            self.show_error("Bitte einen Eintrag auswaehlen.")
            return
        entry_id = int(self.search_tree.item(selected[0], "values")[0])
        self.edit_entry_by_id(entry_id)

    def date_input(self, parent, variable) -> object:
        frame = self.ttk.Frame(parent)
        self.ttk.Entry(frame, textvariable=variable, width=12).pack(side="left")
        self.ttk.Button(frame, text="...", width=3, command=lambda: self.open_date_picker(variable)).pack(
            side="left", padx=(4, 0)
        )
        return frame

    def open_date_picker(self, variable) -> None:
        try:
            selected_day = parse_date(variable.get())
        except ValueError:
            selected_day = date.today()

        picker = self.tk.Toplevel(self.root)
        picker.title("Datum auswaehlen")
        picker.resizable(False, False)
        picker.transient(self.root)
        picker.grab_set()

        month_var = self.tk.IntVar(value=selected_day.month)
        year_var = self.tk.IntVar(value=selected_day.year)
        body = self.ttk.Frame(picker, padding=10)
        body.grid(row=0, column=0, sticky="nsew")

        header = self.ttk.Frame(body)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        title_var = self.tk.StringVar()

        days_frame = self.ttk.Frame(body)
        days_frame.grid(row=1, column=0)

        def shift_month(delta: int) -> None:
            month = month_var.get() + delta
            year = year_var.get()
            if month < 1:
                month = 12
                year -= 1
            elif month > 12:
                month = 1
                year += 1
            month_var.set(month)
            year_var.set(year)
            render_days()

        self.ttk.Button(header, text="<", width=3, command=lambda: shift_month(-1)).pack(side="left")
        self.ttk.Label(header, textvariable=title_var, width=18, anchor="center").pack(side="left", padx=8)
        self.ttk.Button(header, text=">", width=3, command=lambda: shift_month(1)).pack(side="left")

        def choose(day_number: int) -> None:
            variable.set(date(year_var.get(), month_var.get(), day_number).isoformat())
            picker.destroy()

        def render_days() -> None:
            for child in days_frame.winfo_children():
                child.destroy()
            title_var.set(f"{calendar.month_name[month_var.get()]} {year_var.get()}")
            for column, weekday in enumerate(("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")):
                self.ttk.Label(days_frame, text=weekday, width=4, anchor="center").grid(row=0, column=column, pady=(0, 4))
            for row_index, week in enumerate(calendar.monthcalendar(year_var.get(), month_var.get()), start=1):
                for column, day_number in enumerate(week):
                    if day_number == 0:
                        self.ttk.Label(days_frame, text="", width=4).grid(row=row_index, column=column)
                        continue
                    self.ttk.Button(
                        days_frame,
                        text=str(day_number),
                        width=4,
                        command=lambda value=day_number: choose(value),
                    ).grid(row=row_index, column=column, padx=1, pady=1)

        render_days()
        picker.bind("<Escape>", lambda _event: picker.destroy())
        self.root.wait_window(picker)

    def refresh_all(self) -> None:
        self.refresh_kontierungen()
        self.refresh_topics()
        self.refresh_running()
        self.refresh_entries_and_report()
        self.refresh_week()

    def refresh_kontierungen(self) -> None:
        with connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT name FROM kontierungen WHERE active = 1 ORDER BY name"
            ).fetchall()

        self.kontierungen = [row["name"] for row in rows]
        self.new_kontierung_combo.configure(values=self.kontierungen)
        if self.kontierungen and self.new_kontierung_var.get() not in self.kontierungen:
            self.new_kontierung_var.set(self.kontierungen[0])

    def refresh_topics(self) -> None:
        with connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.name, COALESCE(k.name, t.konto) AS konto
                FROM topics t
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE t.active = 1
                ORDER BY t.name
                """
            ).fetchall()

        self.topics_by_label = {
            f"{row['name']} ({row['konto']})": Topic(row["id"], row["name"], row["konto"])
            for row in rows
        }
        labels = list(self.topics_by_label)
        self.topic_combo.configure(values=labels)
        self.log_topic_combo.configure(values=labels)
        if labels and self.topic_var.get() not in labels:
            self.topic_var.set(labels[0])
        if labels and self.log_topic_var.get() not in labels:
            self.log_topic_var.set(labels[0])

    def refresh_running(self) -> None:
        with connect(self.db_path) as conn:
            running = get_running_entry(conn)

        if running is None:
            self.set_running_indicator(False)
            self.pause_button.configure(text="Pause")
            self.running_var.set("Kein laufender Eintrag.")
            return

        self.set_running_indicator(True)
        started_at = parse_db_dt(running["started_at"])
        current_time = now()
        paused_minutes = running["paused_minutes"] or 0
        paused_at = running["paused_at"]
        if paused_at:
            paused_since = parse_db_dt(paused_at)
            pause_duration = max(0, int((current_time - paused_since).total_seconds() // 60))
            actual, billed = rounded_active_minutes(started_at, paused_since, paused_minutes)
            self.pause_button.configure(text="Weiter")
            self.running_var.set(
                f"Pausiert: {running['display_topic_name']} ({running['konto']}) seit {paused_at} | "
                f"aktiv {actual} min | Pause {pause_duration} min | kontiert {billed} min"
            )
            return

        self.pause_button.configure(text="Pause")
        if current_time <= started_at:
            self.running_var.set(
                f"Laeuft: {running['display_topic_name']} ({running['konto']}) ab {running['started_at']} | "
                "Start liegt in der Zukunft"
            )
            return

        actual, billed = rounded_active_minutes(started_at, current_time, paused_minutes)
        self.running_var.set(
            f"Laeuft: {running['display_topic_name']} ({running['konto']}) seit {running['started_at']} | "
            f"aktuell {actual} min | kontiert {billed} min"
        )

    def set_running_indicator(self, running: bool) -> None:
        fill = "#28a745" if running else "#8a8a8a"
        outline = "#1f7a35" if running else "#666666"
        self.running_indicator.itemconfigure(self.running_indicator_dot, fill=fill, outline=outline)
        if running:
            self.stop_button.configure(
                background="#c0392b",
                foreground="white",
                activebackground="#a93226",
                activeforeground="white",
                font=("", 9, "bold"),
            )
        else:
            self.stop_button.configure(
                background="SystemButtonFace",
                foreground="SystemButtonText",
                activebackground="SystemButtonFace",
                activeforeground="SystemButtonText",
                font=("", 9, "normal"),
            )

    def refresh_entries_and_report(self) -> None:
        try:
            start_day = parse_date(self.from_var.get())
            end_day = parse_date(self.to_var.get())
            if end_day < start_day:
                raise ValueError("Bis-Datum darf nicht vor Von-Datum liegen.")
        except ValueError as exc:
            self.show_error(exc)
            return

        self.report_period_var.set(f"{start_day.isoformat()} bis {end_day.isoformat()}")
        self.refresh_entries(start_day, end_day)
        self.refresh_report(start_day, end_day)
        self.refresh_konto_summary(start_day, end_day)

    def set_report_week(self, day: date) -> None:
        start_day, end_day = week_bounds(day)
        self.from_var.set(start_day.isoformat())
        self.to_var.set(end_day.isoformat())
        self.week_date_var.set(day.isoformat())
        self.refresh_entries_and_report()
        self.refresh_week()

    def shift_report_week(self, direction: int) -> None:
        try:
            current_start = parse_date(self.from_var.get())
        except ValueError:
            current_start = date.today()
        start_day, _end_day = week_bounds(current_start)
        self.set_report_week(start_day + timedelta(days=7 * direction))

    def set_current_report_week(self) -> None:
        self.set_report_week(date.today())

    def set_current_week(self) -> None:
        self.week_date_var.set(date.today().isoformat())
        self.refresh_week()

    def refresh_entries(self, start_day: date, end_day: date) -> None:
        for item in self.entries_tree.get_children():
            self.entries_tree.delete(item)

        with connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT e.id,
                       COALESCE(e.topic_name, t.name) AS name,
                       COALESCE(e.konto_name, k.name, t.konto) AS konto,
                       e.started_at, e.ended_at,
                       e.actual_minutes, e.billed_minutes, e.note
                FROM entries e
                JOIN topics t ON t.id = e.topic_id
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE date(e.started_at) BETWEEN ? AND ?
                ORDER BY e.started_at DESC, e.id DESC
                """,
                (start_day.isoformat(), end_day.isoformat()),
            ).fetchall()

        for row in rows:
            self.entries_tree.insert(
                "",
                "end",
                values=(
                    row["id"],
                    row["started_at"],
                    row["ended_at"] or "laeuft",
                    row["name"],
                    row["konto"],
                    row["actual_minutes"] or "",
                    row["billed_minutes"] or "",
                    row["note"],
                ),
            )

    def refresh_report(self, start_day: date, end_day: date) -> None:
        for item in self.report_tree.get_children():
            self.report_tree.delete(item)

        with connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT date(e.started_at) AS work_day,
                       COALESCE(e.topic_name, t.name) AS name,
                       COALESCE(e.konto_name, k.name, t.konto) AS konto,
                       SUM(e.actual_minutes) AS actual_minutes,
                       SUM(e.billed_minutes) AS billed_minutes,
                       COUNT(*) AS entries
                FROM entries e
                JOIN topics t ON t.id = e.topic_id
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE e.ended_at IS NOT NULL
                  AND date(e.started_at) BETWEEN ? AND ?
                GROUP BY date(e.started_at),
                         COALESCE(e.topic_name, t.name),
                         COALESCE(e.konto_name, k.name, t.konto)
                ORDER BY date(e.started_at),
                         COALESCE(e.konto_name, k.name, t.konto),
                         COALESCE(e.topic_name, t.name)
                """,
                (start_day.isoformat(), end_day.isoformat()),
            ).fetchall()

        rows_by_day: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            rows_by_day.setdefault(row["work_day"], []).append(row)

        total_actual = 0
        total_billed = 0
        current_day = start_day
        while current_day <= end_day:
            day_rows = rows_by_day.get(current_day.isoformat(), [])
            if day_rows:
                day_actual = 0
                day_billed = 0
                for row in day_rows:
                    total_actual += row["actual_minutes"]
                    total_billed += row["billed_minutes"]
                    day_actual += row["actual_minutes"]
                    day_billed += row["billed_minutes"]
                    self.report_tree.insert(
                        "",
                        "end",
                        values=(
                            current_day.isoformat(),
                            WEEKDAY_NAMES[current_day.weekday()],
                            row["name"],
                            row["konto"],
                            row["entries"],
                            f"{row['actual_minutes']} min",
                            f"{row['billed_minutes']} min",
                            minutes_as_hours(row["billed_minutes"]),
                        ),
                    )

                self.report_tree.insert(
                    "",
                    "end",
                    values=(
                        current_day.isoformat(),
                        f"{WEEKDAY_NAMES[current_day.weekday()]} Summe",
                        "",
                        "",
                        "",
                        f"{day_actual} min",
                        f"{day_billed} min",
                        minutes_as_hours(day_billed),
                    ),
                )
            current_day += timedelta(days=1)

        self.summary_var.set(
            f"Summe Dauer: {total_actual} min | Summe kontiert: {total_billed} min ({minutes_as_hours(total_billed)})"
        )

    def refresh_konto_summary(self, start_day: date, end_day: date) -> None:
        for tree in self.konto_summary_trees.values():
            for item in tree.get_children():
                tree.delete(item)

        with connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT date(e.started_at) AS work_day,
                       COALESCE(e.konto_name, k.name, t.konto) AS konto,
                       SUM(e.actual_minutes) AS actual_minutes,
                       SUM(e.billed_minutes) AS billed_minutes,
                       COUNT(*) AS entries
                FROM entries e
                JOIN topics t ON t.id = e.topic_id
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE e.ended_at IS NOT NULL
                  AND date(e.started_at) BETWEEN ? AND ?
                GROUP BY date(e.started_at), COALESCE(e.konto_name, k.name, t.konto)
                ORDER BY date(e.started_at), COALESCE(e.konto_name, k.name, t.konto)
                """,
                (start_day.isoformat(), end_day.isoformat()),
            ).fetchall()

        total_actual = 0
        total_billed = 0
        for row in rows:
            work_day = parse_date(row["work_day"])
            weekday = WEEKDAY_NAMES[work_day.weekday()]
            total_actual += row["actual_minutes"]
            total_billed += row["billed_minutes"]
            self.konto_summary_trees[weekday].insert(
                "",
                "end",
                values=(
                    row["work_day"],
                    row["konto"],
                    row["entries"],
                    f"{row['actual_minutes']} min",
                    f"{row['billed_minutes']} min",
                    minutes_as_hours(row["billed_minutes"]),
                ),
            )

        self.konto_summary_var.set(
            f"Summe Dauer: {total_actual} min | Summe kontiert: {total_billed} min ({minutes_as_hours(total_billed)})"
        )

    def refresh_week(self) -> None:
        try:
            selected_day = parse_date(self.week_date_var.get())
        except ValueError as exc:
            self.show_error(exc)
            return

        start_day, end_day = week_bounds(selected_day)
        for item in self.week_tree.get_children():
            self.week_tree.delete(item)
        for item in self.week_konto_tree.get_children():
            self.week_konto_tree.delete(item)

        with connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT date(e.started_at) AS work_day,
                       COALESCE(e.topic_name, t.name) AS name,
                       COALESCE(e.konto_name, k.name, t.konto) AS konto,
                       SUM(e.actual_minutes) AS actual_minutes,
                       SUM(e.billed_minutes) AS billed_minutes,
                       COUNT(*) AS entries
                FROM entries e
                JOIN topics t ON t.id = e.topic_id
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE e.ended_at IS NOT NULL
                  AND date(e.started_at) BETWEEN ? AND ?
                GROUP BY date(e.started_at),
                         COALESCE(e.topic_name, t.name),
                         COALESCE(e.konto_name, k.name, t.konto)
                ORDER BY date(e.started_at),
                         COALESCE(e.konto_name, k.name, t.konto),
                         COALESCE(e.topic_name, t.name)
                """,
                (start_day.isoformat(), end_day.isoformat()),
            ).fetchall()

            konto_rows = conn.execute(
                """
                SELECT COALESCE(e.konto_name, k.name, t.konto) AS konto,
                       SUM(e.actual_minutes) AS actual_minutes,
                       SUM(e.billed_minutes) AS billed_minutes,
                       COUNT(*) AS entries
                FROM entries e
                JOIN topics t ON t.id = e.topic_id
                LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                WHERE e.ended_at IS NOT NULL
                  AND date(e.started_at) BETWEEN ? AND ?
                GROUP BY COALESCE(e.konto_name, k.name, t.konto)
                ORDER BY COALESCE(e.konto_name, k.name, t.konto)
                """,
                (start_day.isoformat(), end_day.isoformat()),
            ).fetchall()

        rows_by_day: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            rows_by_day.setdefault(row["work_day"], []).append(row)

        total_actual = 0
        total_billed = 0
        for offset in range(7):
            current_day = start_day + timedelta(days=offset)
            day_rows = rows_by_day.get(current_day.isoformat(), [])
            if not day_rows:
                self.week_tree.insert(
                    "",
                    "end",
                    values=(WEEKDAY_NAMES[offset], current_day.isoformat(), "", "", "", "", "", ""),
                )
                continue

            day_actual = 0
            day_billed = 0
            for row in day_rows:
                total_actual += row["actual_minutes"]
                total_billed += row["billed_minutes"]
                day_actual += row["actual_minutes"]
                day_billed += row["billed_minutes"]
                self.week_tree.insert(
                    "",
                    "end",
                    values=(
                        WEEKDAY_NAMES[offset],
                        current_day.isoformat(),
                        row["name"],
                        row["konto"],
                        row["entries"],
                        f"{row['actual_minutes']} min",
                        f"{row['billed_minutes']} min",
                        minutes_as_hours(row["billed_minutes"]),
                    ),
                )

            self.week_tree.insert(
                "",
                "end",
                values=(
                    f"{WEEKDAY_NAMES[offset]} Summe",
                    current_day.isoformat(),
                    "",
                    "",
                    "",
                    f"{day_actual} min",
                    f"{day_billed} min",
                    minutes_as_hours(day_billed),
                ),
            )

        # Populate konto summary
        for row in konto_rows:
            self.week_konto_tree.insert(
                "",
                "end",
                values=(
                    row["konto"],
                    row["entries"],
                    f"{row['actual_minutes']} min",
                    f"{row['billed_minutes']} min",
                    minutes_as_hours(row["billed_minutes"]),
                ),
            )

        self.week_summary_var.set(
            f"Woche {start_day.isoformat()} bis {end_day.isoformat()} | "
            f"Summe Dauer: {total_actual} min | Summe kontiert: {total_billed} min ({minutes_as_hours(total_billed)})"
        )

    def selected_topic(self, label: str) -> Topic:
        topic = self.topics_by_label.get(label)
        if topic is None:
            raise ValueError("Bitte zuerst ein Thema auswaehlen oder anlegen.")
        return topic

    def open_kontierung_dialog(self) -> None:
        dialog = self.tk.Toplevel(self.root)
        dialog.title("Neuer Kontierungspunkt")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        kontierung_var = self.tk.StringVar()

        frame = self.ttk.Frame(dialog, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)

        self.ttk.Label(frame, text="Kontierung").grid(row=0, column=0, sticky="w", pady=(0, 12))
        kontierung_entry = self.ttk.Entry(frame, textvariable=kontierung_var, width=36)
        kontierung_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=(0, 12))

        buttons = self.ttk.Frame(frame)
        buttons.grid(row=1, column=0, columnspan=2, sticky="e")

        def save() -> None:
            kontierung = kontierung_var.get().strip()
            if not kontierung:
                self.show_error("Kontierung ist ein Pflichtfeld.")
                return
            if self.save_kontierung(kontierung):
                dialog.destroy()

        self.ttk.Button(buttons, text="Abbrechen", command=dialog.destroy).pack(side="right", padx=(8, 0))
        self.ttk.Button(buttons, text="Anlegen", command=save).pack(side="right")

        dialog.bind("<Return>", lambda _event: save())
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        kontierung_entry.focus_set()
        self.root.wait_window(dialog)

    def open_topic_dialog(self) -> None:
        self.refresh_kontierungen()
        if not self.kontierungen:
            self.show_error("Bitte zuerst einen Kontierungspunkt anlegen.")
            return

        dialog = self.tk.Toplevel(self.root)
        dialog.title("Neues Thema")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        name_var = self.tk.StringVar()
        kontierung_var = self.tk.StringVar(value=self.kontierungen[0])

        frame = self.ttk.Frame(dialog, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)

        self.ttk.Label(frame, text="Thema").grid(row=0, column=0, sticky="w", pady=(0, 8))
        name_entry = self.ttk.Entry(frame, textvariable=name_var, width=36)
        name_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=(0, 8))
        self.ttk.Label(frame, text="Kontierung").grid(row=1, column=0, sticky="w", pady=(0, 12))
        combo = self.ttk.Combobox(frame, textvariable=kontierung_var, values=self.kontierungen, state="readonly", width=34)
        combo.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(0, 12))

        buttons = self.ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e")

        def save() -> None:
            name = name_var.get().strip()
            kontierung = kontierung_var.get().strip()
            if not name or not kontierung:
                self.show_error("Thema und Kontierung sind Pflichtfelder.")
                return
            if self.save_topic(name, kontierung):
                dialog.destroy()

        self.ttk.Button(buttons, text="Abbrechen", command=dialog.destroy).pack(side="right", padx=(8, 0))
        self.ttk.Button(buttons, text="Anlegen", command=save).pack(side="right")

        dialog.bind("<Return>", lambda _event: save())
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        name_entry.focus_set()
        self.root.wait_window(dialog)

    def open_topic_management_dialog(self) -> None:
        from tkinter import messagebox

        self.refresh_kontierungen()
        if not self.kontierungen:
            self.show_error("Bitte zuerst einen Kontierungspunkt anlegen.")
            return

        dialog = self.tk.Toplevel(self.root)
        dialog.title("Themen verwalten")
        dialog.geometry("720x420")
        dialog.minsize(620, 340)
        dialog.transient(self.root)
        dialog.grab_set()

        name_var = self.tk.StringVar()
        kontierung_var = self.tk.StringVar(value=self.kontierungen[0])
        selected_topic_id: int | None = None

        frame = self.ttk.Frame(dialog, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        dialog.columnconfigure(0, weight=1)

        columns = ("id", "name", "konto", "status")
        topic_tree = self.ttk.Treeview(frame, columns=columns, show="headings", height=10)
        labels = {"id": "ID", "name": "Thema", "konto": "Kontierung", "status": "Status"}
        widths = {"id": 60, "name": 260, "konto": 190, "status": 90}
        for column in columns:
            topic_tree.heading(column, text=labels[column])
            topic_tree.column(column, width=widths[column], anchor="w")
        topic_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = self.ttk.Scrollbar(frame, orient="vertical", command=topic_tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        topic_tree.configure(yscrollcommand=scrollbar.set)

        edit_frame = self.ttk.Frame(frame)
        edit_frame.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        edit_frame.columnconfigure(1, weight=1)
        edit_frame.columnconfigure(3, weight=1)
        self.ttk.Label(edit_frame, text="Thema").grid(row=0, column=0, sticky="w")
        name_entry = self.ttk.Entry(edit_frame, textvariable=name_var)
        name_entry.grid(row=0, column=1, sticky="ew", padx=(8, 12))
        self.ttk.Label(edit_frame, text="Kontierung").grid(row=0, column=2, sticky="w")
        konto_combo = self.ttk.Combobox(edit_frame, textvariable=kontierung_var, values=self.kontierungen, state="readonly")
        konto_combo.grid(row=0, column=3, sticky="ew", padx=(8, 0))

        button_frame = self.ttk.Frame(frame)
        button_frame.grid(row=2, column=0, columnspan=2, sticky="e", pady=(12, 0))

        def load_topics() -> None:
            nonlocal selected_topic_id
            selected_topic_id = None
            name_var.set("")
            for item in topic_tree.get_children():
                topic_tree.delete(item)
            with connect(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT t.id, t.name, COALESCE(k.name, t.konto) AS konto, t.active
                    FROM topics t
                    LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                    ORDER BY
                        CASE WHEN t.active = 1 THEN 0 ELSE 1 END,
                        lower(t.name)
                    """
                ).fetchall()
            for row in rows:
                topic_tree.insert(
                    "",
                    "end",
                    values=(
                        row["id"],
                        row["name"],
                        row["konto"],
                        "aktiv" if row["active"] else "inaktiv",
                    ),
                )

        def selected_values(show_message: bool = True) -> tuple[int, str, str, str] | None:
            selected = topic_tree.selection()
            if not selected:
                if show_message:
                    self.show_error("Bitte ein Thema auswaehlen.")
                return None
            values = topic_tree.item(selected[0], "values")
            return int(values[0]), values[1], values[2], values[3]

        def select_topic(_event=None) -> None:
            nonlocal selected_topic_id
            values = selected_values(show_message=False)
            if values is None:
                return
            selected_topic_id, name, konto, _status = values
            name_var.set(name)
            kontierung_var.set(konto)

        def save_changes() -> None:
            if selected_topic_id is None:
                self.show_error("Bitte ein Thema auswaehlen.")
                return
            name = name_var.get().strip()
            kontierung = kontierung_var.get().strip()
            if not name or not kontierung:
                self.show_error("Thema und Kontierung sind Pflichtfelder.")
                return
            try:
                with connect(self.db_path) as conn:
                    row = conn.execute(
                        "SELECT id FROM kontierungen WHERE name = ? AND active = 1",
                        (kontierung,),
                    ).fetchone()
                    if row is None:
                        raise ValueError("Kontierung nicht gefunden.")
                    conn.execute(
                        """
                        UPDATE topics
                        SET name = ?, konto = ?, kontierung_id = ?
                        WHERE id = ?
                        """,
                        (name, kontierung, row["id"], selected_topic_id),
                    )
                    conn.commit()
            except sqlite3.IntegrityError:
                self.show_error("Ein Thema mit diesem Namen existiert bereits.")
                return
            except (sqlite3.Error, ValueError) as exc:
                self.show_error(exc)
                return
            self.status_var.set(f"Thema aktualisiert: {name} ({kontierung})")
            load_topics()
            self.refresh_topics()

        def deactivate_topic() -> None:
            values = selected_values()
            if values is None:
                return
            topic_id, name, _konto, status = values
            if status == "inaktiv":
                return
            if not messagebox.askyesno("Thema deaktivieren", f"Thema '{name}' deaktivieren? Die Historie bleibt sichtbar."):
                return
            try:
                with connect(self.db_path) as conn:
                    conn.execute("UPDATE topics SET active = 0 WHERE id = ?", (topic_id,))
                    conn.commit()
            except sqlite3.Error as exc:
                self.show_error(exc)
                return
            self.status_var.set(f"Thema deaktiviert: {name}")
            load_topics()
            self.refresh_topics()

        def reactivate_topic() -> None:
            values = selected_values()
            if values is None:
                return
            topic_id, name, _konto, status = values
            if status == "aktiv":
                return
            try:
                with connect(self.db_path) as conn:
                    conn.execute("UPDATE topics SET active = 1 WHERE id = ?", (topic_id,))
                    conn.commit()
            except sqlite3.Error as exc:
                self.show_error(exc)
                return
            self.status_var.set(f"Thema reaktiviert: {name}")
            load_topics()
            self.refresh_topics()

        self.ttk.Button(button_frame, text="Speichern", command=save_changes).pack(side="right", padx=(8, 0))
        self.ttk.Button(button_frame, text="Reaktivieren", command=reactivate_topic).pack(side="right", padx=(8, 0))
        self.ttk.Button(button_frame, text="Deaktivieren", command=deactivate_topic).pack(side="right", padx=(8, 0))
        self.ttk.Button(button_frame, text="Schliessen", command=dialog.destroy).pack(side="right")

        topic_tree.bind("<<TreeviewSelect>>", select_topic)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        load_topics()
        self.root.wait_window(dialog)

    def add_topic(self) -> None:
        name = self.new_topic_var.get().strip()
        kontierung = self.new_kontierung_var.get().strip()
        if not name or not kontierung:
            self.show_error("Thema und Kontierung sind Pflichtfelder.")
            return

        if not self.save_topic(name, kontierung):
            return

        self.new_topic_var.set("")
        if self.kontierungen:
            self.new_kontierung_var.set(self.kontierungen[0])

    def save_kontierung(self, name: str) -> bool:
        try:
            with connect(self.db_path) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO kontierungen (name, active, created_at) VALUES (?, 1, ?)",
                    (name, format_dt(now())),
                )
                conn.execute("UPDATE kontierungen SET active = 1 WHERE name = ?", (name,))
                conn.commit()
        except sqlite3.Error as exc:
            self.show_error(exc)
            return False

        self.status_var.set(f"Kontierung gespeichert: {name}")
        self.refresh_kontierungen()
        self.new_kontierung_var.set(name)
        return True

    def save_topic(self, name: str, kontierung: str) -> bool:
        try:
            with connect(self.db_path) as conn:
                row = conn.execute(
                    "SELECT id FROM kontierungen WHERE name = ? AND active = 1",
                    (kontierung,),
                ).fetchone()
                if row is None:
                    raise ValueError("Kontierung nicht gefunden.")
                kontierung_id = row["id"]
                try:
                    conn.execute(
                        "INSERT INTO topics (name, konto, kontierung_id, created_at) VALUES (?, ?, ?, ?)",
                        (name, kontierung, kontierung_id, format_dt(now())),
                    )
                except sqlite3.IntegrityError:
                    conn.execute(
                        "UPDATE topics SET konto = ?, kontierung_id = ?, active = 1 WHERE name = ?",
                        (kontierung, kontierung_id, name),
                    )
                conn.commit()
        except (sqlite3.Error, ValueError) as exc:
            self.show_error(exc)
            return False

        self.status_var.set(f"Thema gespeichert: {name} ({kontierung})")
        self.refresh_topics()
        return True

    def start_entry(self) -> None:
        try:
            topic = self.selected_topic(self.topic_var.get())
            with connect(self.db_path) as conn:
                require_no_running_entry(conn)
                conn.execute(
                    """
                    INSERT INTO entries (topic_id, topic_name, konto_name, started_at, note, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (topic.id, topic.name, topic.konto, format_dt(now()), self.note_var.get().strip(), format_dt(now())),
                )
                conn.commit()
        except (sqlite3.Error, SystemExit, ValueError) as exc:
            self.show_error(exc)
            return

        self.note_var.set("")
        self.status_var.set(f"Gestartet: {topic.name}")
        self.refresh_all()

    def stop_entry(self) -> None:
        try:
            with connect(self.db_path) as conn:
                running = get_running_entry(conn)
                if running is None:
                    raise ValueError("Kein laufender Eintrag vorhanden.")
                ended_at = now()
                started_at = parse_db_dt(running["started_at"])
                paused_minutes = running["paused_minutes"] or 0
                if running["paused_at"]:
                    paused_at = parse_db_dt(running["paused_at"])
                    paused_minutes += max(0, int((ended_at - paused_at).total_seconds() // 60))
                actual, billed = rounded_active_minutes(started_at, ended_at, paused_minutes)
                conn.execute(
                    """
                    UPDATE entries
                    SET ended_at = ?, actual_minutes = ?, billed_minutes = ?,
                        paused_at = NULL, paused_minutes = ?
                    WHERE id = ?
                    """,
                    (format_dt(ended_at), actual, billed, paused_minutes, running["id"]),
                )
                conn.commit()
        except (sqlite3.Error, ValueError) as exc:
            self.show_error(exc)
            return

        self.status_var.set(f"Gestoppt: {running['display_topic_name']} | kontiert {billed} min")
        self.refresh_all()

    def toggle_pause_entry(self) -> None:
        try:
            with connect(self.db_path) as conn:
                running = get_running_entry(conn)
                if running is None:
                    raise ValueError("Kein laufender Eintrag vorhanden.")
                current_time = now()
                if running["paused_at"]:
                    paused_at = parse_db_dt(running["paused_at"])
                    pause_minutes = max(0, int((current_time - paused_at).total_seconds() // 60))
                    conn.execute(
                        """
                        UPDATE entries
                        SET paused_at = NULL,
                            paused_minutes = COALESCE(paused_minutes, 0) + ?
                        WHERE id = ?
                        """,
                        (pause_minutes, running["id"]),
                    )
                    status = f"Fortgesetzt: {running['display_topic_name']}"
                else:
                    conn.execute(
                        "UPDATE entries SET paused_at = ? WHERE id = ?",
                        (format_dt(current_time), running["id"]),
                    )
                    status = f"Pausiert: {running['display_topic_name']}"
                conn.commit()
        except (sqlite3.Error, ValueError) as exc:
            self.show_error(exc)
            return

        self.status_var.set(status)
        self.refresh_all()

    def add_manual_entry(self) -> None:
        try:
            topic = self.selected_topic(self.log_topic_var.get())
            day = parse_date(self.log_date_var.get())
            start_value = self.log_start_var.get().strip()
            end_value = self.log_end_var.get().strip()
            minutes_value = self.log_minutes_var.get().strip()

            if minutes_value:
                if start_value or end_value:
                    raise ValueError("Bitte entweder Start/Ende oder nur Minuten angeben.")
                duration = int(minutes_value)
                if duration <= 0:
                    raise ValueError("Minuten muessen groesser als 0 sein.")
                started_at = datetime.combine(day, time(0, 0))
                ended_at = started_at + timedelta(minutes=duration)
            else:
                if not start_value or not end_value:
                    raise ValueError("Bitte Start und Ende angeben oder alternativ nur Minuten.")
                started_at = parse_datetime_arg(start_value, day)
                ended_at = parse_datetime_arg(end_value, day)
            actual, billed = rounded_minutes(started_at, ended_at)

            with connect(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO entries (
                        topic_id, topic_name, konto_name, started_at, ended_at,
                        actual_minutes, billed_minutes, note, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        topic.id,
                        topic.name,
                        topic.konto,
                        format_dt(started_at),
                        format_dt(ended_at),
                        actual,
                        billed,
                        self.log_note_var.get().strip(),
                        format_dt(now()),
                    ),
                )
                conn.commit()
        except (sqlite3.Error, ValueError) as exc:
            self.show_error(exc)
            return

        self.log_start_var.set("")
        self.log_end_var.set("")
        self.log_minutes_var.set("")
        self.log_note_var.set("")
        self.status_var.set(f"Gebucht: {topic.name} | kontiert {billed} min")
        week_start, week_end = week_bounds(day)
        self.from_var.set(week_start.isoformat())
        self.to_var.set(week_end.isoformat())
        self.week_date_var.set(day.isoformat())
        self.refresh_entries_and_report()
        self.refresh_week()

    def delete_selected_entry(self) -> None:
        from tkinter import messagebox

        selected = self.entries_tree.selection()
        if not selected:
            self.show_error("Bitte einen Eintrag auswaehlen.")
            return
        values = self.entries_tree.item(selected[0], "values")
        entry_id = int(values[0])
        if not messagebox.askyesno("Loeschen", f"Eintrag {entry_id} wirklich loeschen?"):
            return

        try:
            with connect(self.db_path) as conn:
                conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
                conn.commit()
        except sqlite3.Error as exc:
            self.show_error(exc)
            return

        self.status_var.set(f"Eintrag geloescht: {entry_id}")
        self.refresh_all()

    def edit_selected_entry(self) -> None:
        selected = self.entries_tree.selection()
        if not selected:
            self.show_error("Bitte einen Eintrag auswaehlen.")
            return
        entry_id = int(self.entries_tree.item(selected[0], "values")[0])
        self.edit_entry_by_id(entry_id)

    def edit_entry_by_id(self, entry_id: int) -> None:
        try:
            with connect(self.db_path) as conn:
                row = conn.execute(
                    """
                    SELECT e.*,
                           COALESCE(e.topic_name, t.name) AS display_topic_name,
                           COALESCE(e.konto_name, k.name, t.konto) AS display_konto
                    FROM entries e
                    JOIN topics t ON t.id = e.topic_id
                    LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                    WHERE e.id = ?
                    """,
                    (entry_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            self.show_error(exc)
            return

        if row is None:
            self.show_error("Eintrag nicht gefunden.")
            return
        if row["ended_at"] is None:
            self.show_error("Laufende Eintraege bitte zuerst stoppen, bevor sie bearbeitet werden.")
            return

        self.refresh_topics()
        started_at = parse_db_dt(row["started_at"])
        ended_at = parse_db_dt(row["ended_at"])
        duration_minutes = row["actual_minutes"] or int((ended_at - started_at).total_seconds() // 60)

        topic_label = f"{row['display_topic_name']} ({row['display_konto']})"
        if topic_label not in self.topics_by_label:
            self.topics_by_label[topic_label] = Topic(row["topic_id"], row["display_topic_name"], row["display_konto"])

        dialog = self.tk.Toplevel(self.root)
        dialog.title(f"Eintrag bearbeiten #{entry_id}")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        topic_var = self.tk.StringVar(value=topic_label)
        date_var = self.tk.StringVar(value=started_at.date().isoformat())
        start_var = self.tk.StringVar(value=started_at.time().strftime("%H:%M"))
        end_var = self.tk.StringVar()
        minutes_var = self.tk.StringVar(value=str(duration_minutes))
        note_var = self.tk.StringVar(value=row["note"])

        frame = self.ttk.Frame(dialog, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)

        self.ttk.Label(frame, text="Thema").grid(row=0, column=0, sticky="w", pady=4)
        topic_combo = self.ttk.Combobox(
            frame,
            textvariable=topic_var,
            values=list(self.topics_by_label),
            state="readonly",
            width=38,
        )
        topic_combo.grid(row=0, column=1, sticky="ew", pady=4, padx=(8, 0))
        self.ttk.Label(frame, text="Datum").grid(row=1, column=0, sticky="w", pady=4)
        self.date_input(frame, date_var).grid(row=1, column=1, sticky="w", pady=4, padx=(8, 0))
        self.ttk.Label(frame, text="Start").grid(row=2, column=0, sticky="w", pady=4)
        self.ttk.Entry(frame, textvariable=start_var, width=14).grid(row=2, column=1, sticky="w", pady=4, padx=(8, 0))
        self.ttk.Label(frame, text="Ende").grid(row=3, column=0, sticky="w", pady=4)
        self.ttk.Entry(frame, textvariable=end_var, width=14).grid(row=3, column=1, sticky="w", pady=4, padx=(8, 0))
        self.ttk.Label(frame, text="oder nur Minuten").grid(row=4, column=0, sticky="w", pady=4)
        self.ttk.Entry(frame, textvariable=minutes_var, width=14).grid(row=4, column=1, sticky="w", pady=4, padx=(8, 0))
        self.ttk.Label(frame, text="Notiz").grid(row=5, column=0, sticky="w", pady=4)
        self.ttk.Entry(frame, textvariable=note_var, width=52).grid(row=5, column=1, sticky="ew", pady=4, padx=(8, 0))

        info = "Dauer aendern: Start und Minuten nutzen. Start/Ende verwenden: Minutenfeld leer lassen."
        self.ttk.Label(frame, text=info).grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))

        buttons = self.ttk.Frame(frame)
        buttons.grid(row=7, column=0, columnspan=2, sticky="e", pady=(12, 0))

        def save() -> None:
            try:
                topic = self.selected_topic(topic_var.get())
                day = parse_date(date_var.get())
                start_value = start_var.get().strip()
                end_value = end_var.get().strip()
                minutes_value = minutes_var.get().strip()

                if minutes_value and not end_value:
                    duration = int(minutes_value)
                    if duration <= 0:
                        raise ValueError("Minuten muessen groesser als 0 sein.")
                    if start_value:
                        new_started_at = parse_datetime_arg(start_value, day)
                    else:
                        new_started_at = datetime.combine(day, time(0, 0))
                    new_ended_at = new_started_at + timedelta(minutes=duration)
                else:
                    if minutes_value and (start_value or end_value):
                        raise ValueError("Bitte entweder Start/Minuten oder Start/Ende angeben.")
                    if not start_value or not end_value:
                        raise ValueError("Bitte Start und Ende angeben oder alternativ nur Minuten.")
                    new_started_at = parse_datetime_arg(start_value, day)
                    new_ended_at = parse_datetime_arg(end_value, day)

                actual, billed = rounded_minutes(new_started_at, new_ended_at)
                with connect(self.db_path) as conn:
                    conn.execute(
                        """
                        UPDATE entries
                        SET topic_id = ?,
                            topic_name = ?,
                            konto_name = ?,
                            started_at = ?,
                            ended_at = ?,
                            actual_minutes = ?,
                            billed_minutes = ?,
                            note = ?
                        WHERE id = ?
                        """,
                        (
                            topic.id,
                            topic.name,
                            topic.konto,
                            format_dt(new_started_at),
                            format_dt(new_ended_at),
                            actual,
                            billed,
                            note_var.get().strip(),
                            entry_id,
                        ),
                    )
                    conn.commit()
            except (sqlite3.Error, ValueError) as exc:
                self.show_error(exc)
                return

            self.status_var.set(f"Eintrag aktualisiert: {entry_id} | kontiert {billed} min")
            week_start, week_end = week_bounds(day)
            self.from_var.set(week_start.isoformat())
            self.to_var.set(week_end.isoformat())
            self.week_date_var.set(day.isoformat())
            self.refresh_entries_and_report()
            self.refresh_week()
            dialog.destroy()

        self.ttk.Button(buttons, text="Abbrechen", command=dialog.destroy).pack(side="right", padx=(8, 0))
        self.ttk.Button(buttons, text="Speichern", command=save).pack(side="right")
        dialog.bind("<Return>", lambda _event: save())
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        topic_combo.focus_set()
        self.root.wait_window(dialog)

    def open_reminders_dialog(self) -> None:
        dialog = self.tk.Toplevel(self.root)
        dialog.title("Erinnerungen")
        dialog.geometry("640x390")
        dialog.minsize(560, 320)
        dialog.transient(self.root)
        dialog.grab_set()

        date_var = self.tk.StringVar(value=date.today().isoformat())
        time_var = self.tk.StringVar(value=now().strftime("%H:%M"))
        repeat_var = self.tk.StringVar(value="Einmalig")
        note_var = self.tk.StringVar()

        frame = self.ttk.Frame(dialog, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.rowconfigure(2, weight=1)
        frame.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        dialog.columnconfigure(0, weight=1)

        form = self.ttk.Frame(frame)
        form.grid(row=0, column=0, sticky="ew")
        form.columnconfigure(7, weight=1)
        self.ttk.Label(form, text="Datum").grid(row=0, column=0, sticky="w")
        self.date_input(form, date_var).grid(row=0, column=1, sticky="w", padx=(6, 12))
        self.ttk.Label(form, text="Uhrzeit").grid(row=0, column=2, sticky="w")
        self.ttk.Entry(form, textvariable=time_var, width=8).grid(row=0, column=3, sticky="w", padx=(6, 12))
        self.ttk.Label(form, text="Wiederholung").grid(row=0, column=4, sticky="w")
        repeat_combo = self.ttk.Combobox(
            form,
            textvariable=repeat_var,
            values=("Einmalig", *WEEKDAY_NAMES),
            state="readonly",
            width=12,
        )
        repeat_combo.grid(row=0, column=5, sticky="w", padx=(6, 12))
        self.ttk.Label(form, text="Notiz").grid(row=0, column=6, sticky="w")
        self.ttk.Entry(form, textvariable=note_var).grid(row=0, column=7, sticky="ew", padx=(6, 12))

        buttons = self.ttk.Frame(frame)
        buttons.grid(row=1, column=0, sticky="ew", pady=(10, 8))

        columns = ("id", "remind_at", "repeat", "note")
        reminders_tree = self.ttk.Treeview(frame, columns=columns, show="headings")
        labels = {"id": "ID", "remind_at": "Naechster Termin", "repeat": "Wiederholung", "note": "Notiz"}
        widths = {"id": 55, "remind_at": 150, "repeat": 120, "note": 320}
        for column in columns:
            reminders_tree.heading(column, text=labels[column])
            reminders_tree.column(column, width=widths[column], anchor="w")
        reminders_tree.grid(row=2, column=0, sticky="nsew")
        scrollbar = self.ttk.Scrollbar(frame, orient="vertical", command=reminders_tree.yview)
        scrollbar.grid(row=2, column=1, sticky="ns")
        reminders_tree.configure(yscrollcommand=scrollbar.set)

        def load_reminders() -> None:
            for item in reminders_tree.get_children():
                reminders_tree.delete(item)
            with connect(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT id, remind_at, repeat_weekday, note
                    FROM reminders
                    WHERE triggered_at IS NULL
                       OR repeat_weekday IS NOT NULL
                    ORDER BY remind_at, id
                    """
                ).fetchall()
            for row in rows:
                repeat_label = "Einmalig"
                if row["repeat_weekday"] is not None:
                    repeat_label = WEEKDAY_NAMES[row["repeat_weekday"]]
                reminders_tree.insert("", "end", values=(row["id"], row["remind_at"], repeat_label, row["note"]))

        def add_reminder() -> None:
            try:
                reminder_date = parse_date(date_var.get().strip())
                reminder_time = parse_time(time_var.get().strip())
                repeat_value = repeat_var.get().strip()
                reminder_note = note_var.get().strip()
                if not reminder_note:
                    raise ValueError("Notiz ist ein Pflichtfeld.")
                repeat_weekday = None
                if repeat_value != "Einmalig":
                    try:
                        repeat_weekday = WEEKDAY_NAMES.index(repeat_value)
                    except ValueError as exc:
                        raise ValueError("Bitte eine gueltige Wiederholung auswaehlen.") from exc
                    remind_at = next_weekday_datetime(reminder_date, reminder_time, repeat_weekday)
                else:
                    remind_at = datetime.combine(reminder_date, reminder_time).replace(microsecond=0)
                if remind_at <= now():
                    if repeat_weekday is None:
                        raise ValueError("Der Erinnerungszeitpunkt muss in der Zukunft liegen.")
                    remind_at = next_recurring_reminder_after(remind_at, repeat_weekday, now())
                with connect(self.db_path) as conn:
                    conn.execute(
                        """
                        INSERT INTO reminders (remind_at, note, repeat_weekday, created_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (format_dt(remind_at), reminder_note, repeat_weekday, format_dt(now())),
                    )
                    conn.commit()
            except (sqlite3.Error, ValueError) as exc:
                self.show_error(exc)
                return
            note_var.set("")
            self.status_var.set(f"Erinnerung gespeichert: {format_dt(remind_at)}")
            load_reminders()

        def delete_reminder() -> None:
            selected = reminders_tree.selection()
            if not selected:
                self.show_error("Bitte eine Erinnerung auswaehlen.")
                return
            reminder_id = int(reminders_tree.item(selected[0], "values")[0])
            try:
                with connect(self.db_path) as conn:
                    conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
                    conn.commit()
            except sqlite3.Error as exc:
                self.show_error(exc)
                return
            self.status_var.set(f"Erinnerung geloescht: {reminder_id}")
            load_reminders()

        self.ttk.Button(form, text="Speichern", command=add_reminder).grid(row=0, column=6)
        self.ttk.Button(buttons, text="Ausgewaehlte Erinnerung loeschen", command=delete_reminder).pack(side="right")
        self.ttk.Button(buttons, text="Aktualisieren", command=load_reminders).pack(side="right", padx=(0, 8))
        self.ttk.Label(buttons, text="Offene Erinnerungen").pack(side="left")

        dialog.bind("<Return>", lambda _event: add_reminder())
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        load_reminders()
        self.root.wait_window(dialog)

    def export_csv(self) -> None:
        from tkinter import filedialog

        try:
            start_day = parse_date(self.from_var.get())
            end_day = parse_date(self.to_var.get())
        except ValueError as exc:
            self.show_error(exc)
            return

        output = filedialog.asksaveasfilename(
            title="CSV exportieren",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("Alle Dateien", "*.*")],
        )
        if not output:
            return

        try:
            with connect(self.db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT e.id,
                           COALESCE(e.topic_name, t.name) AS topic,
                           COALESCE(e.konto_name, k.name, t.konto) AS konto,
                           e.started_at, e.ended_at,
                           e.actual_minutes, e.billed_minutes, e.note
                    FROM entries e
                    JOIN topics t ON t.id = e.topic_id
                    LEFT JOIN kontierungen k ON k.id = t.kontierung_id
                    WHERE date(e.started_at) BETWEEN ? AND ?
                    ORDER BY e.started_at, e.id
                    """,
                    (start_day.isoformat(), end_day.isoformat()),
                ).fetchall()

            with Path(output).open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(
                    ["id", "topic", "kontierung", "started_at", "ended_at", "actual_minutes", "billed_minutes", "note"]
                )
                for row in rows:
                    writer.writerow([row[key] for key in row.keys()])
        except (OSError, sqlite3.Error) as exc:
            self.show_error(exc)
            return

        self.status_var.set(f"Exportiert: {output}")

    def backup_database(self) -> None:
        from tkinter import filedialog

        default_name = f"timetracker_backup_{now().strftime('%Y%m%d_%H%M%S')}.sqlite3"
        output = filedialog.asksaveasfilename(
            title="Backup erstellen",
            initialfile=default_name,
            defaultextension=".sqlite3",
            filetypes=[("SQLite-Datenbank", "*.sqlite3"), ("Alle Dateien", "*.*")],
        )
        if not output:
            return

        target_path = Path(output)
        if target_path.resolve() == self.db_path.resolve():
            self.show_error("Backup-Ziel darf nicht die aktive Datenbank sein.")
            return

        try:
            with connect(self.db_path) as source:
                with sqlite3.connect(target_path) as target:
                    source.backup(target)
        except (OSError, sqlite3.Error) as exc:
            self.show_error(exc)
            return

        self.status_var.set(f"Backup erstellt: {target_path}")

    def tick(self) -> None:
        try:
            self.refresh_running()
            self.check_reminders()
        except (sqlite3.Error, ValueError) as exc:
            self.status_var.set(str(exc))
        finally:
            self.root.after(60_000, self.tick)

    def check_reminders(self) -> None:
        current_dt = now()
        current_time = format_dt(current_dt)
        with connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT id, remind_at, repeat_weekday, note
                FROM reminders
                WHERE (triggered_at IS NULL OR repeat_weekday IS NOT NULL)
                  AND remind_at <= ?
                ORDER BY remind_at, id
                """,
                (current_time,),
            ).fetchall()

        for row in rows:
            snooze_minutes = self.show_reminder_popup(row)
            with connect(self.db_path) as conn:
                if snooze_minutes is not None:
                    snooze_until = now() + timedelta(minutes=snooze_minutes)
                    conn.execute(
                        """
                        UPDATE reminders
                        SET remind_at = ?, triggered_at = NULL
                        WHERE id = ?
                        """,
                        (format_dt(snooze_until), row["id"]),
                    )
                    self.status_var.set(f"Erinnerung verschoben um {snooze_minutes} min: {row['note']}")
                elif row["repeat_weekday"] is None:
                    conn.execute(
                        "UPDATE reminders SET triggered_at = ? WHERE id = ?",
                        (format_dt(now()), row["id"]),
                    )
                    self.status_var.set(f"Erinnerung erledigt: {row['note']}")
                else:
                    next_remind_at = next_recurring_reminder_after(
                        parse_db_dt(row["remind_at"]),
                        row["repeat_weekday"],
                        now(),
                    )
                    conn.execute(
                        """
                        UPDATE reminders
                        SET remind_at = ?, triggered_at = ?
                        WHERE id = ?
                        """,
                        (format_dt(next_remind_at), format_dt(now()), row["id"]),
                    )
                    self.status_var.set(f"Erinnerung angezeigt: {row['note']}")
                conn.commit()

    def show_reminder_popup(self, reminder: sqlite3.Row) -> int | None:
        result: dict[str, int | None] = {"snooze": None}

        dialog = self.tk.Toplevel(self.root)
        dialog.title("Erinnerung")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        frame = self.ttk.Frame(dialog, padding=16)
        frame.grid(row=0, column=0, sticky="nsew")
        self.ttk.Label(frame, text=reminder["remind_at"], font=("", 10, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )
        self.ttk.Label(frame, text=reminder["note"], wraplength=420).grid(row=1, column=0, sticky="w")

        buttons = self.ttk.Frame(frame)
        buttons.grid(row=2, column=0, sticky="e", pady=(16, 0))

        def finish(snooze_minutes: int | None) -> None:
            result["snooze"] = snooze_minutes
            dialog.destroy()

        self.ttk.Button(buttons, text="30 min spaeter", command=lambda: finish(30)).pack(side="right", padx=(8, 0))
        self.ttk.Button(buttons, text="10 min spaeter", command=lambda: finish(10)).pack(side="right", padx=(8, 0))
        self.ttk.Button(buttons, text="5 min spaeter", command=lambda: finish(5)).pack(side="right", padx=(8, 0))
        self.ttk.Button(buttons, text="Erledigt", command=lambda: finish(None)).pack(side="right")

        dialog.bind("<Escape>", lambda _event: finish(5))
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(5))
        dialog.focus_set()
        self.root.wait_window(dialog)
        return result["snooze"]

    def show_error(self, error: object) -> None:
        from tkinter import messagebox

        message = str(error)
        if isinstance(error, SystemExit):
            message = str(error.code)
        messagebox.showerror("Zeittracker", message)
        self.status_var.set(message)


def launch_gui(db_path: Path = DB_PATH) -> int:
    try:
        import tkinter as tk
    except ImportError:
        print("Tkinter ist nicht installiert. Bitte Python mit Tkinter-Unterstuetzung nutzen.", file=sys.stderr)
        return 1

    root = tk.Tk()
    TimeTrackerApp(root, db_path)
    root.mainloop()
    return 0


def main() -> int:
    return launch_gui(DB_PATH)


if __name__ == "__main__":
    raise SystemExit(main())
