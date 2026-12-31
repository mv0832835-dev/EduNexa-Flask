"""Normalized relational database layer for EduNexa.

Uses SQLite for local development and supports PostgreSQL when DATABASE_URL is set
with a postgresql:// URI (requires psycopg installed).
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import random
from typing import Any, Iterable

from werkzeug.security import generate_password_hash

from config import Config

try:
    import psycopg  # type: ignore
    from psycopg.rows import dict_row  # type: ignore
except ImportError:
    psycopg = None
    dict_row = None


def is_postgres() -> bool:
    return bool(Config.DATABASE_URL and Config.DATABASE_URL.startswith(("postgres://", "postgresql://")))


def _adapt_sql(sql: str) -> str:
    if is_postgres():
        return sql.replace("?", "%s")
    return sql


class DictRow(dict):
    """Dictionary with attribute access fallback for templates/helpers."""

    def __getattr__(self, key: str) -> Any:
        try:
            return self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc


def _row_to_dict(row: Any) -> DictRow | None:
    if row is None:
        return None
    if isinstance(row, DictRow):
        return row
    if isinstance(row, dict):
        return DictRow(row)
    return DictRow(dict(row))


@contextmanager
def get_db():
    Config.ensure_dirs()
    if is_postgres():
        if psycopg is None:
            raise RuntimeError("DATABASE_URL is PostgreSQL, but psycopg is not installed.")
        conn = psycopg.connect(Config.DATABASE_URL, row_factory=dict_row)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        conn = sqlite3.connect(str(Config.SQLITE_PATH), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


@contextmanager
def atomic_db():
    """Serialized write transaction for payment verification & duplicate prevention."""
    Config.ensure_dirs()
    if is_postgres():
        if psycopg is None:
            raise RuntimeError("DATABASE_URL is PostgreSQL, but psycopg is not installed.")
        conn = psycopg.connect(Config.DATABASE_URL, row_factory=dict_row)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        conn = sqlite3.connect(str(Config.SQLITE_PATH), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def query_all(sql: str, params: Iterable[Any] = ()) -> list[DictRow]:
    with get_db() as conn:
        cur = conn.execute(_adapt_sql(sql), tuple(params))
        return [_row_to_dict(r) for r in cur.fetchall()]  # type: ignore[misc]


def query_one(sql: str, params: Iterable[Any] = ()) -> DictRow | None:
    with get_db() as conn:
        cur = conn.execute(_adapt_sql(sql), tuple(params))
        return _row_to_dict(cur.fetchone())


def execute_db(sql: str, params: Iterable[Any] = ()) -> int:
    with get_db() as conn:
        cur = conn.execute(_adapt_sql(sql), tuple(params))
        return int(getattr(cur, "lastrowid", 0) or 0)


SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    label TEXT NOT NULL,
    description TEXT DEFAULT '',
    permissions_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS academic_years (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    label TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    is_current INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    short_name TEXT NOT NULL,
    hod_name TEXT DEFAULT '',
    email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS semesters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    name TEXT NOT NULL,
    academic_year_id INTEGER NOT NULL,
    is_active INTEGER DEFAULT 1,
    UNIQUE(number, academic_year_id),
    FOREIGN KEY (academic_year_id) REFERENCES academic_years(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    email TEXT UNIQUE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    role_id INTEGER NOT NULL,
    department_id INTEGER,
    phone TEXT DEFAULT '',
    avatar_initials TEXT DEFAULT 'EN',
    is_active INTEGER DEFAULT 1,
    failed_logins INTEGER DEFAULT 0,
    locked_until TEXT,
    last_login TEXT,
    reset_token_hash TEXT,
    reset_expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (role_id) REFERENCES roles(id),
    FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER UNIQUE,
    student_uid TEXT UNIQUE NOT NULL,
    roll_no TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    gender TEXT DEFAULT 'Not Specified',
    dob TEXT DEFAULT '',
    photo_path TEXT DEFAULT '',
    department_id INTEGER NOT NULL,
    branch TEXT NOT NULL,
    semester_id INTEGER NOT NULL,
    section TEXT DEFAULT 'A',
    academic_year_id INTEGER NOT NULL,
    phone TEXT DEFAULT '',
    email TEXT DEFAULT '',
    parent_name TEXT DEFAULT '',
    parent_phone TEXT DEFAULT '',
    address TEXT DEFAULT '',
    admission_no TEXT DEFAULT '',
    admission_date TEXT DEFAULT '',
    admission_category TEXT DEFAULT 'POLYCET',
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (department_id) REFERENCES departments(id),
    FOREIGN KEY (semester_id) REFERENCES semesters(id),
    FOREIGN KEY (academic_year_id) REFERENCES academic_years(id)
);

CREATE TABLE IF NOT EXISTS faculty (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER UNIQUE,
    faculty_uid TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    department_id INTEGER NOT NULL,
    designation TEXT NOT NULL,
    qualification TEXT DEFAULT '',
    specialization TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    email TEXT DEFAULT '',
    max_weekly_periods INTEGER DEFAULT 24,
    joining_date TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (department_id) REFERENCES departments(id)
);

CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    department_id INTEGER NOT NULL,
    semester_id INTEGER NOT NULL,
    faculty_id INTEGER,
    subject_type TEXT DEFAULT 'Theory',
    credits REAL DEFAULT 3.0,
    weekly_periods INTEGER DEFAULT 4,
    max_internal REAL DEFAULT 20.0,
    max_assignment REAL DEFAULT 10.0,
    max_practical REAL DEFAULT 10.0,
    max_external REAL DEFAULT 60.0,
    is_active INTEGER DEFAULT 1,
    FOREIGN KEY (department_id) REFERENCES departments(id),
    FOREIGN KEY (semester_id) REFERENCES semesters(id),
    FOREIGN KEY (faculty_id) REFERENCES faculty(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    subject_id INTEGER NOT NULL,
    faculty_id INTEGER,
    class_date TEXT NOT NULL,
    period_no INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK(status IN ('Present', 'Absent', 'Late', 'Excused')),
    source TEXT NOT NULL DEFAULT 'Manual',
    confidence_score REAL,
    verification_status TEXT DEFAULT 'Verified',
    remarks TEXT DEFAULT '',
    marked_by_user_id INTEGER,
    client_sync_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(student_id, class_date, period_no, subject_id),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
    FOREIGN KEY (faculty_id) REFERENCES faculty(id) ON DELETE SET NULL,
    FOREIGN KEY (marked_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS attendance_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attendance_id INTEGER,
    student_id INTEGER NOT NULL,
    subject_id INTEGER,
    class_date TEXT NOT NULL,
    period_no INTEGER NOT NULL,
    old_status TEXT,
    new_status TEXT NOT NULL,
    reason TEXT DEFAULT '',
    changed_by_user_id INTEGER,
    changed_by_name TEXT DEFAULT '',
    changed_at TEXT NOT NULL,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (changed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS face_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    template_hash TEXT NOT NULL,
    encrypted_sample_path TEXT NOT NULL,
    sample_count INTEGER DEFAULT 1,
    model_label INTEGER NOT NULL,
    algorithm TEXT DEFAULT 'Haar+LBPH-v1',
    consent_given INTEGER NOT NULL DEFAULT 0,
    consent_by TEXT DEFAULT '',
    consent_date TEXT DEFAULT '',
    retention_until TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS examinations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    exam_type TEXT NOT NULL,
    semester_id INTEGER NOT NULL,
    academic_year_id INTEGER NOT NULL,
    start_date TEXT DEFAULT '',
    end_date TEXT DEFAULT '',
    max_marks REAL DEFAULT 100.0,
    is_published INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY (semester_id) REFERENCES semesters(id),
    FOREIGN KEY (academic_year_id) REFERENCES academic_years(id)
);

CREATE TABLE IF NOT EXISTS internal_marks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    subject_id INTEGER NOT NULL,
    examination_id INTEGER NOT NULL,
    internal_score REAL DEFAULT 0,
    assignment_score REAL DEFAULT 0,
    practical_score REAL DEFAULT 0,
    lab_record_score REAL DEFAULT 0,
    external_score REAL DEFAULT 0,
    total_score REAL DEFAULT 0,
    max_total REAL DEFAULT 100,
    percentage REAL DEFAULT 0,
    grade TEXT DEFAULT 'F',
    status TEXT DEFAULT 'Pass',
    entered_by_user_id INTEGER,
    updated_at TEXT NOT NULL,
    UNIQUE(student_id, subject_id, examination_id),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
    FOREIGN KEY (examination_id) REFERENCES examinations(id) ON DELETE CASCADE,
    FOREIGN KEY (entered_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS timetable (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    department_id INTEGER NOT NULL,
    semester_id INTEGER NOT NULL,
    section TEXT NOT NULL DEFAULT 'A',
    academic_year_id INTEGER NOT NULL,
    day_of_week TEXT NOT NULL,
    period_no INTEGER NOT NULL CHECK(period_no BETWEEN 1 AND 7),
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    subject_id INTEGER NOT NULL,
    faculty_id INTEGER,
    room_no TEXT NOT NULL,
    session_type TEXT DEFAULT 'Lecture',
    UNIQUE(department_id, semester_id, section, day_of_week, period_no),
    FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE CASCADE,
    FOREIGN KEY (semester_id) REFERENCES semesters(id) ON DELETE CASCADE,
    FOREIGN KEY (academic_year_id) REFERENCES academic_years(id) ON DELETE CASCADE,
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
    FOREIGN KEY (faculty_id) REFERENCES faculty(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    category TEXT DEFAULT 'Announcement',
    priority TEXT DEFAULT 'Normal',
    audience_role TEXT DEFAULT 'all',
    department_id INTEGER,
    target_semester_id INTEGER,
    is_pinned INTEGER DEFAULT 0,
    valid_until TEXT DEFAULT '',
    author_user_id INTEGER,
    author_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE SET NULL,
    FOREIGN KEY (target_semester_id) REFERENCES semesters(id) ON DELETE SET NULL,
    FOREIGN KEY (author_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    notif_type TEXT DEFAULT 'info',
    link_url TEXT DEFAULT '',
    is_read INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS grievances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT UNIQUE NOT NULL,
    submitted_by_user_id INTEGER,
    student_id INTEGER,
    department_id INTEGER,
    category TEXT NOT NULL,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    is_anonymous INTEGER DEFAULT 0,
    priority TEXT DEFAULT 'Normal',
    status TEXT DEFAULT 'Open',
    assigned_to_user_id INTEGER,
    resolution_notes TEXT DEFAULT '',
    resolved_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (submitted_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE SET NULL,
    FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE SET NULL,
    FOREIGN KEY (assigned_to_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    username TEXT DEFAULT '',
    role_name TEXT DEFAULT '',
    action TEXT NOT NULL,
    module TEXT NOT NULL,
    details TEXT DEFAULT '',
    ip_address TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    description TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parent_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER UNIQUE NOT NULL,
    student_id INTEGER NOT NULL,
    relation TEXT DEFAULT 'Parent',
    verified INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS fee_heads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('tuition', 'hostel', 'exam', 'misc')),
    title TEXT NOT NULL,
    total_amount REAL NOT NULL DEFAULT 0,
    paid_amount REAL NOT NULL DEFAULT 0,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Paid', 'Partial', 'Overdue', 'Pending')),
    is_exam_fee INTEGER DEFAULT 0,
    created_by_user_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS fee_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fee_id INTEGER NOT NULL,
    student_id INTEGER NOT NULL,
    receipt_no TEXT UNIQUE NOT NULL,
    amount REAL NOT NULL,
    payment_mode TEXT NOT NULL DEFAULT 'UPI',
    reference_no TEXT DEFAULT '',
    paid_at TEXT NOT NULL,
    recorded_by_user_id INTEGER,
    FOREIGN KEY (fee_id) REFERENCES fee_heads(id) ON DELETE CASCADE,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (recorded_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS holidays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    holiday_date TEXT UNIQUE NOT NULL,
    category TEXT DEFAULT 'Festival',
    description TEXT DEFAULT '',
    created_by_user_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS branches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    short_name TEXT NOT NULL,
    department_id INTEGER UNIQUE,
    hod_user_id INTEGER,
    email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    address TEXT DEFAULT '',
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (department_id) REFERENCES departments(id) ON DELETE SET NULL,
    FOREIGN KEY (hod_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payment_ref TEXT UNIQUE NOT NULL,
    branch_id INTEGER NOT NULL,
    fee_head_id INTEGER,
    student_id INTEGER,
    user_id INTEGER,
    payer_name TEXT NOT NULL DEFAULT '',
    payer_email TEXT DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'SUCCESS', 'FAILED')),
    payment_method TEXT NOT NULL DEFAULT 'UPI_QR',
    gateway_provider TEXT NOT NULL DEFAULT 'upi_webhook',
    gateway_order_id TEXT UNIQUE,
    gateway_qr_id TEXT,
    qr_payload TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT UNIQUE,
    paid_at TEXT,
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (branch_id) REFERENCES branches(id),
    FOREIGN KEY (fee_head_id) REFERENCES fee_heads(id) ON DELETE SET NULL,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE SET NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_ref TEXT UNIQUE NOT NULL,
    payment_id INTEGER NOT NULL,
    branch_id INTEGER NOT NULL,
    gateway_provider TEXT NOT NULL DEFAULT 'upi_webhook',
    gateway_order_id TEXT,
    gateway_payment_id TEXT UNIQUE,
    gateway_signature TEXT DEFAULT '',
    utr_number TEXT DEFAULT '',
    upi_app TEXT DEFAULT '',
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING', 'SUCCESS', 'FAILED')),
    verified_via TEXT NOT NULL DEFAULT 'awaiting_gateway',
    failure_reason TEXT DEFAULT '',
    raw_response_json TEXT DEFAULT '{}',
    verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (payment_id) REFERENCES payments(id) ON DELETE CASCADE,
    FOREIGN KEY (branch_id) REFERENCES branches(id)
);

CREATE TABLE IF NOT EXISTS payment_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no TEXT UNIQUE NOT NULL,
    payment_id INTEGER UNIQUE NOT NULL,
    transaction_id INTEGER UNIQUE NOT NULL,
    branch_id INTEGER NOT NULL,
    student_id INTEGER,
    fee_payment_id INTEGER,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    issued_to_name TEXT NOT NULL DEFAULT '',
    issued_at TEXT NOT NULL,
    verification_hash TEXT NOT NULL,
    FOREIGN KEY (payment_id) REFERENCES payments(id) ON DELETE CASCADE,
    FOREIGN KEY (transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
    FOREIGN KEY (branch_id) REFERENCES branches(id),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE SET NULL,
    FOREIGN KEY (fee_payment_id) REFERENCES fee_payments(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    username TEXT DEFAULT '',
    role_name TEXT DEFAULT '',
    branch_id INTEGER,
    action TEXT NOT NULL,
    module TEXT NOT NULL,
    entity_type TEXT DEFAULT '',
    entity_id TEXT DEFAULT '',
    details TEXT DEFAULT '',
    ip_address TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (branch_id) REFERENCES branches(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_students_dept ON students(department_id);
CREATE INDEX IF NOT EXISTS idx_students_sem ON students(semester_id);
CREATE INDEX IF NOT EXISTS idx_students_roll ON students(roll_no);
CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance(class_date);
CREATE INDEX IF NOT EXISTS idx_attendance_student ON attendance(student_id);
CREATE INDEX IF NOT EXISTS idx_attendance_subject ON attendance(subject_id);
CREATE INDEX IF NOT EXISTS idx_attendance_sync ON attendance(client_sync_id);
CREATE INDEX IF NOT EXISTS idx_marks_student ON internal_marks(student_id);
CREATE INDEX IF NOT EXISTS idx_marks_subject ON internal_marks(subject_id);
CREATE INDEX IF NOT EXISTS idx_timetable_faculty ON timetable(faculty_id, day_of_week, period_no);
CREATE INDEX IF NOT EXISTS idx_timetable_room ON timetable(room_no, day_of_week, period_no);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read);
CREATE INDEX IF NOT EXISTS idx_grievances_status ON grievances(status);
CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_face_student ON face_templates(student_id, is_active);
CREATE INDEX IF NOT EXISTS idx_branches_active ON branches(is_active);
CREATE INDEX IF NOT EXISTS idx_payments_branch ON payments(branch_id, status);
CREATE INDEX IF NOT EXISTS idx_payments_ref ON payments(payment_ref);
CREATE INDEX IF NOT EXISTS idx_payments_created ON payments(created_at);
CREATE INDEX IF NOT EXISTS idx_transactions_payment ON transactions(payment_id);
CREATE INDEX IF NOT EXISTS idx_transactions_branch ON transactions(branch_id, status);
CREATE INDEX IF NOT EXISTS idx_receipts_branch ON payment_receipts(branch_id);
CREATE INDEX IF NOT EXISTS idx_audit_branch ON audit_logs(branch_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _initials(name: str) -> str:
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return "EN"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def compute_grade(percentage: float) -> tuple[str, str]:
    if percentage >= 90:
        return "O", "Pass"
    if percentage >= 80:
        return "A+", "Pass"
    if percentage >= 70:
        return "A", "Pass"
    if percentage >= 60:
        return "B+", "Pass"
    if percentage >= 50:
        return "B", "Pass"
    if percentage >= 40:
        return "C", "Pass"
    return "F", "Fail"


def init_db(seed: bool = True) -> None:
    """Create schema and seed realistic AP Polytechnic demo data if empty."""
    Config.ensure_dirs()
    with get_db() as conn:
        if is_postgres():
            pg_schema = SQLITE_SCHEMA.replace(
                "INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"
            )
            for stmt in pg_schema.split(";"):
                stmt = stmt.strip()
                if stmt:
                    conn.execute(stmt)
        else:
            conn.executescript(SQLITE_SCHEMA)

    if seed:
        existing = query_one("SELECT id FROM roles LIMIT 1")
        if not existing:
            seed_demo_data()
        seed_extended_modules()
        seed_multibranch_and_payments()
    else:
        _ensure_branch_columns()


def _ensure_branch_columns() -> None:
    """Idempotently add branch_id columns to legacy tables for existing SQLite/Postgres databases."""
    targets = ("users", "students", "faculty", "fee_heads", "fee_payments")
    with get_db() as conn:
        if is_postgres():
            for tbl in targets:
                conn.execute(
                    f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS branch_id INTEGER REFERENCES branches(id) ON DELETE SET NULL"
                )
        else:
            for tbl in targets:
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "branch_id" not in cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN branch_id INTEGER REFERENCES branches(id) ON DELETE SET NULL")
                conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{tbl}_branch ON {tbl}(branch_id)")


def seed_multibranch_and_payments() -> None:
    """Idempotently sync branches with departments, ensure per-branch HOD logins, backfill branch_id & seed sample payments."""
    import hashlib
    now = _now()
    _ensure_branch_columns()

    # 1. Sync every department into `branches`
    depts = query_all("SELECT * FROM departments ORDER BY id")
    dept_to_branch: dict[int, int] = {}
    for d in depts:
        br = query_one("SELECT id FROM branches WHERE department_id = ? OR code = ?", (d["id"], d["code"]))
        if not br:
            bid = execute_db(
                """INSERT INTO branches (code, name, short_name, department_id, email, phone, address, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (d["code"], d["name"], d["short_name"], d["id"], d.get("email", ""), d.get("phone", ""), "Government Polytechnic Campus, Vijayawada", d.get("is_active", 1), now, now),
            )
            dept_to_branch[d["id"]] = bid
        else:
            dept_to_branch[d["id"]] = br["id"]

    # 2. Backfill branch_id on users, students, faculty, fee_heads, fee_payments
    for dept_id, branch_id in dept_to_branch.items():
        execute_db("UPDATE users SET branch_id = ? WHERE department_id = ? AND branch_id IS NULL", (branch_id, dept_id))
        execute_db("UPDATE students SET branch_id = ? WHERE department_id = ? AND branch_id IS NULL", (branch_id, dept_id))
        execute_db("UPDATE faculty SET branch_id = ? WHERE department_id = ? AND branch_id IS NULL", (branch_id, dept_id))
    execute_db(
        """UPDATE fee_heads SET branch_id = (SELECT s.branch_id FROM students s WHERE s.id = fee_heads.student_id)
           WHERE branch_id IS NULL"""
    )
    execute_db(
        """UPDATE fee_payments SET branch_id = (SELECT s.branch_id FROM students s WHERE s.id = fee_payments.student_id)
           WHERE branch_id IS NULL"""
    )

    # 3. Ensure every active branch has its own dedicated HOD user account
    hod_role = query_one("SELECT id FROM roles WHERE name = 'hod'")
    if hod_role:
        for d in depts:
            bid = dept_to_branch.get(d["id"])
            if not bid:
                continue
            existing_hod = query_one(
                "SELECT id FROM users WHERE role_id = ? AND (branch_id = ? OR department_id = ?) ORDER BY id LIMIT 1",
                (hod_role["id"], bid, d["id"]),
            )
            if not existing_hod:
                uname = f"hod_{d['code'].lower()}"
                email = d.get("email") or f"hod.{d['code'].lower()}@edunexa.edu.in"
                # Ensure unique email
                if query_one("SELECT id FROM users WHERE email = ?", (email,)):
                    email = f"hod.{d['code'].lower()}.branch@edunexa.edu.in"
                full_name = d.get("hod_name") or f"HOD — {d['short_name']}"
                huid = execute_db(
                    """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, branch_id, phone, avatar_initials, is_active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                    (uname, email, generate_password_hash("Hod@123"), full_name, hod_role["id"], d["id"], bid, d.get("phone", ""), _initials(full_name), now, now),
                )
                execute_db("UPDATE branches SET hod_user_id = ? WHERE id = ?", (huid, bid))
            else:
                execute_db("UPDATE users SET branch_id = ? WHERE id = ? AND branch_id IS NULL", (bid, existing_hod["id"]))
                execute_db("UPDATE branches SET hod_user_id = ? WHERE id = ? AND hod_user_id IS NULL", (existing_hod["id"], bid))

    # 4. Ensure rich permissions_json on core roles
    role_perms = {
        "super_admin": {"all": True, "branches": True, "hod_manage": True, "payments_all": True, "settings": True, "audit_all": True, "reports_all": True},
        "college_admin": {"admin": True, "students": True, "faculty": True, "payments_all": True, "reports_all": True},
        "hod": {"branch_only": True, "students_branch": True, "faculty_branch": True, "payments_branch": True, "reports_branch": True, "audit_branch": True},
        "faculty": {"teaching": True, "attendance": True, "marks": True},
        "student": {"self": True, "pay_fees": True},
        "parent": {"ward": True, "pay_fees": True},
    }
    for rname, perms in role_perms.items():
        execute_db(
            "UPDATE roles SET permissions_json = ? WHERE name = ? AND (permissions_json IS NULL OR permissions_json = '{}' OR LENGTH(permissions_json) < 20)",
            (json.dumps(perms), rname),
        )

    # 5. Seed initial multi-branch payment settings if missing
    extra_settings = [
        ("upi_merchant_vpa", "", "Institution merchant UPI ID (e.g. college@sbi) used in dynamic QR codes"),
        ("upi_merchant_name", "EduNexa Polytechnic", "Payee display name encoded in UPI QR codes"),
        ("payment_gateway_mode", "auto", "Payment verification provider mode (auto / razorpay / upi_webhook)"),
    ]
    for k, v, dsc in extra_settings:
        if not query_one("SELECT key FROM settings WHERE key = ?", (k,)):
            execute_db(
                "INSERT INTO settings (key, value, description, updated_at) VALUES (?, ?, ?, ?)",
                (k, v, dsc, now),
            )

    # 6. Mirror existing fee_payments into payments/transactions/payment_receipts + realistic multi-branch sample payments
    if not query_one("SELECT id FROM payments LIMIT 1"):
        today_str = date.today().isoformat()
        today_ts = f"{today_str} 10:15:00"
        existing_fp = query_all(
            """SELECT fp.*, s.full_name AS student_name, s.email AS student_email, s.user_id AS student_user_id,
                      s.branch_id, f.title AS fee_title
               FROM fee_payments fp
               JOIN students s ON s.id = fp.student_id
               JOIN fee_heads f ON f.id = fp.fee_id
               ORDER BY fp.id"""
        )
        for idx, fp in enumerate(existing_fp, start=1):
            bid = fp["branch_id"] or next(iter(dept_to_branch.values()), 1)
            pref = f"PAY-2026-SEED{idx:04d}"
            tref = f"TXN-2026-SEED{idx:04d}"
            gpid = f"gw_seed_{fp['receipt_no'].lower().replace('-', '_')}"
            paid_ts = today_ts if idx <= 2 else fp["paid_at"]
            pid = execute_db(
                """INSERT INTO payments
                   (payment_ref, branch_id, fee_head_id, student_id, user_id, payer_name, payer_email, description,
                    amount, currency, status, payment_method, gateway_provider, gateway_order_id, qr_payload,
                    idempotency_key, paid_at, expires_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'INR', 'SUCCESS', 'UPI_QR', 'seed_ledger', ?, '', ?, ?, ?, ?, ?)""",
                (pref, bid, fp["fee_id"], fp["student_id"], fp["student_user_id"], fp["student_name"], fp["student_email"], fp["fee_title"], fp["amount"], f"order_seed_{idx:04d}", f"seed_idem_{idx:04d}", paid_ts, paid_ts, paid_ts, paid_ts),
            )
            tid = execute_db(
                """INSERT INTO transactions
                   (txn_ref, payment_id, branch_id, gateway_provider, gateway_order_id, gateway_payment_id, gateway_signature,
                    utr_number, upi_app, amount, currency, status, verified_via, raw_response_json, verified_at, created_at, updated_at)
                   VALUES (?, ?, ?, 'seed_ledger', ?, ?, 'historical-import', ?, 'UPI', ?, 'INR', 'SUCCESS', 'historical_seed', '{}', ?, ?, ?)""",
                (tref, pid, bid, f"order_seed_{idx:04d}", gpid, fp["reference_no"] or f"UTRSEED{idx:04d}", fp["amount"], paid_ts, paid_ts, paid_ts),
            )
            vhash = hashlib.sha256(f"{fp['receipt_no']}|{pref}|{gpid}|{fp['amount']:.2f}".encode()).hexdigest()[:24].upper()
            execute_db(
                """INSERT INTO payment_receipts
                   (receipt_no, payment_id, transaction_id, branch_id, student_id, fee_payment_id, amount, currency, issued_to_name, issued_at, verification_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?)""",
                (fp["receipt_no"], pid, tid, bid, fp["student_id"], fp["id"], fp["amount"], fp["student_name"], paid_ts, vhash),
            )

        # Add one sample SUCCESS / PENDING / FAILED per other branch so Super Admin charts & filters look rich
        branch_students = query_all(
            """SELECT s.id, s.full_name, s.email, s.user_id, s.branch_id, b.code AS branch_code
               FROM students s JOIN branches b ON b.id = s.branch_id
               GROUP BY s.branch_id ORDER BY b.code"""
        )
        demo_seq = 1
        for bs in branch_students:
            bcode = bs["branch_code"]
            if bcode == "AI":
                # Add one pending & one failed demo record for AI
                for st_code, amt, desc in [("PENDING", 1250.0, "AP SBTET Semester III Exam Fee"), ("FAILED", 9000.0, "Hostel Mess Fee Attempt")]:
                    pref = f"PAY-2026-DEMO{demo_seq:03d}"
                    tref = f"TXN-2026-DEMO{demo_seq:03d}"
                    demo_seq += 1
                    pid = execute_db(
                        """INSERT INTO payments
                           (payment_ref, branch_id, student_id, user_id, payer_name, payer_email, description,
                            amount, currency, status, payment_method, gateway_provider, gateway_order_id, qr_payload,
                            idempotency_key, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'INR', ?, 'UPI_QR', 'upi_webhook', ?, '', ?, ?, ?)""",
                        (pref, bs["branch_id"], bs["id"], bs["user_id"], bs["full_name"], bs["email"], desc, amt, st_code, f"order_demo_{demo_seq}", f"demo_idem_{demo_seq}", today_ts, today_ts),
                    )
                    execute_db(
                        """INSERT INTO transactions
                           (txn_ref, payment_id, branch_id, gateway_provider, gateway_order_id, amount, currency, status, verified_via, failure_reason, created_at, updated_at)
                           VALUES (?, ?, ?, 'upi_webhook', ?, ?, 'INR', ?, ?, ?, ?, ?)""",
                        (tref, pid, bs["branch_id"], f"order_demo_{demo_seq}", amt, st_code, "webhook" if st_code == "FAILED" else "awaiting_gateway", "UPI PIN timeout / declined by issuer" if st_code == "FAILED" else "", today_ts, today_ts),
                    )
                continue

            # For CME, ECE, EEE, MEC add a SUCCESS today + one PENDING/FAILED for balanced multi-branch analytics
            amt_map = {"CME": 15500.0, "ECE": 12000.0, "EEE": 9500.0, "MEC": 8000.0}
            amt = amt_map.get(bcode, 10000.0)
            pref = f"PAY-2026-DEMO{demo_seq:03d}"
            tref = f"TXN-2026-DEMO{demo_seq:03d}"
            rno = f"RCPT-2026-B{demo_seq:04d}"
            gpid = f"gw_demo_{bcode.lower()}_{demo_seq}"
            demo_seq += 1
            pid = execute_db(
                """INSERT INTO payments
                   (payment_ref, branch_id, student_id, user_id, payer_name, payer_email, description,
                    amount, currency, status, payment_method, gateway_provider, gateway_order_id, qr_payload,
                    idempotency_key, paid_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'INR', 'SUCCESS', 'UPI_QR', 'seed_ledger', ?, '', ?, ?, ?, ?)""",
                (pref, bs["branch_id"], bs["id"], bs["user_id"], bs["full_name"], bs["email"], f"{bcode} Tuition Fee Collection", amt, f"order_demo_s_{demo_seq}", f"demo_idem_s_{demo_seq}", today_ts, today_ts, today_ts),
            )
            tid = execute_db(
                """INSERT INTO transactions
                   (txn_ref, payment_id, branch_id, gateway_provider, gateway_order_id, gateway_payment_id, gateway_signature,
                    utr_number, upi_app, amount, currency, status, verified_via, verified_at, created_at, updated_at)
                   VALUES (?, ?, ?, 'seed_ledger', ?, ?, 'historical-import', ?, ?, ?, 'INR', 'SUCCESS', 'historical_seed', ?, ?, ?)""",
                (tref, pid, bs["branch_id"], f"order_demo_s_{demo_seq}", gpid, f"UTR{bcode}{202600 + demo_seq}", "PhonePe" if demo_seq % 2 == 0 else "Google Pay", amt, today_ts, today_ts, today_ts),
            )
            vhash = hashlib.sha256(f"{rno}|{pref}|{gpid}|{amt:.2f}".encode()).hexdigest()[:24].upper()
            execute_db(
                """INSERT INTO payment_receipts
                   (receipt_no, payment_id, transaction_id, branch_id, student_id, amount, currency, issued_to_name, issued_at, verification_hash)
                   VALUES (?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?)""",
                (rno, pid, tid, bs["branch_id"], bs["id"], amt, bs["full_name"], today_ts, vhash),
            )

        # Seed initial audit_logs entry
        if not query_one("SELECT id FROM audit_logs LIMIT 1"):
            sa = query_one("SELECT id, username FROM users WHERE username = 'superadmin'")
            execute_db(
                """INSERT INTO audit_logs (user_id, username, role_name, branch_id, action, module, entity_type, entity_id, details, ip_address, created_at)
                   VALUES (?, ?, 'super_admin', NULL, 'MULTIBRANCH_INIT', 'Branches', 'system', 'v2', 'Initialized multi-branch ledger, per-branch HOD logins, and UPI QR payment gateway tables', '127.0.0.1', ?)""",
                (sa["id"] if sa else None, sa["username"] if sa else "superadmin", now),
            )


def seed_extended_modules() -> None:
    """Idempotently seed Parent role, Parent demo link, Fee Ledger, and Holidays calendar."""
    now = _now()
    # 1. Ensure 'parent' role exists
    parent_role = query_one("SELECT id FROM roles WHERE name = 'parent'")
    if not parent_role:
        execute_db(
            "INSERT INTO roles (name, label, description, permissions_json) VALUES (?, ?, ?, ?)",
            ("parent", "Parent / Guardian", "View ward attendance, marks, holidays, fee ledger & receipts", json.dumps({"ward": True})),
        )
        parent_role = query_one("SELECT id FROM roles WHERE name = 'parent'")

    # 2. Seed Parent user linked to first student if not present
    if parent_role and not query_one("SELECT id FROM users WHERE username = 'parent'"):
        first_student = query_one("SELECT id, department_id, full_name, parent_name, parent_phone FROM students ORDER BY id LIMIT 1")
        if first_student:
            pname = first_student["parent_name"] or "Suresh Reddy"
            puid = execute_db(
                """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, phone, avatar_initials, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                ("parent", "parent.ai001@edunexa.edu.in", generate_password_hash("Parent@123"), pname, parent_role["id"], first_student["department_id"], first_student["parent_phone"] or "9849020001", _initials(pname), now, now),
            )
            execute_db(
                "INSERT INTO parent_links (user_id, student_id, relation, verified, created_at) VALUES (?, ?, 'Father', 1, ?)",
                (puid, first_student["id"], now),
            )

    # 3. Seed realistic Fee Ledger rows if empty
    if not query_one("SELECT id FROM fee_heads LIMIT 1"):
        students = query_all("SELECT id, roll_no FROM students ORDER BY id LIMIT 6")
        admin = query_one("SELECT id FROM users WHERE username = 'admin'")
        admin_id = admin["id"] if admin else None
        for idx, st in enumerate(students):
            fid1 = execute_db(
                """INSERT INTO fee_heads (student_id, category, title, total_amount, paid_amount, due_date, status, is_exam_fee, created_by_user_id, created_at, updated_at)
                   VALUES (?, 'tuition', 'Semester III Tuition Fee (AY 2026-27)', 15500, ?, '2026-09-15', ?, 0, ?, ?, ?)""",
                (st["id"], 15500 if idx % 2 == 0 else 8000, "Paid" if idx % 2 == 0 else "Partial", admin_id, now, now),
            )
            execute_db(
                """INSERT INTO fee_payments (fee_id, student_id, receipt_no, amount, payment_mode, reference_no, paid_at, recorded_by_user_id)
                   VALUES (?, ?, ?, ?, 'UPI', ?, ?, ?)""",
                (fid1, st["id"], f"RCPT-2026-{1001 + idx}", 15500 if idx % 2 == 0 else 8000, f"UPI{20260900 + idx}", now, admin_id),
            )
            execute_db(
                """INSERT INTO fee_heads (student_id, category, title, total_amount, paid_amount, due_date, status, is_exam_fee, created_by_user_id, created_at, updated_at)
                   VALUES (?, 'exam', 'AP SBTET Semester III Examination Fee', 1250, 0, '2026-12-20', 'Overdue', 1, ?, ?, ?)""",
                (st["id"], admin_id, now, now),
            )
            if idx < 3:
                execute_db(
                    """INSERT INTO fee_heads (student_id, category, title, total_amount, paid_amount, due_date, status, is_exam_fee, created_by_user_id, created_at, updated_at)
                       VALUES (?, 'hostel', 'Campus Hostel Mess & Room Fee', 9000, 0, '2027-01-20', 'Pending', 0, ?, ?, ?)""",
                    (st["id"], admin_id, now, now),
                )
            execute_db(
                """INSERT INTO fee_heads (student_id, category, title, total_amount, paid_amount, due_date, status, is_exam_fee, created_by_user_id, created_at, updated_at)
                   VALUES (?, 'misc', 'Lab Record & Library Deposit', 800, 800, '2026-08-10', 'Paid', 0, ?, ?, ?)""",
                (st["id"], admin_id, now, now),
            )

    # 4. Seed AP Polytechnic Holidays Calendar if empty
    if not query_one("SELECT id FROM holidays LIMIT 1"):
        holidays_seed = [
            ("Bhogi", "2027-01-13", "Festival", "Sankranti harvest festival holiday"),
            ("Makar Sankranti", "2027-01-14", "Festival", "College closed for Sankranti"),
            ("Kanuma", "2027-01-15", "Festival", "Sankranti festival holiday"),
            ("Republic Day", "2027-01-26", "National", "Flag hoisting ceremony at campus ground"),
            ("Maha Shivaratri", "2027-03-06", "Festival", "Public holiday"),
            ("Ugadi (Telugu New Year)", "2027-04-07", "Festival", "State festival holiday"),
            ("Dr. B.R. Ambedkar Jayanti", "2027-04-14", "National", "Public holiday"),
        ]
        for title, hdate, cat, desc in holidays_seed:
            execute_db(
                "INSERT INTO holidays (title, holiday_date, category, description, created_at) VALUES (?, ?, ?, ?, ?)",
                (title, hdate, cat, desc, now),
            )


def seed_demo_data() -> None:
    now = _now()
    with get_db() as conn:
        def exe(sql: str, params: Iterable[Any] = ()):
            return conn.execute(_adapt_sql(sql), tuple(params))

        # 1. Roles
        roles_data = [
            ("super_admin", "Super Admin", "Full platform control, backups, audit logs, and user management", json.dumps({"all": True})),
            ("college_admin", "College Admin", "Institution operations, students, faculty, notices, reports", json.dumps({"admin": True})),
            ("hod", "HOD", "Department academic supervision, attendance, timetable, and approvals", json.dumps({"dept": True})),
            ("faculty", "Faculty", "Attendance marking, AI face scan, internal marks, and grievances", json.dumps({"teaching": True})),
            ("student", "Student", "Personal attendance, marks, timetable, notices, and grievances", json.dumps({"self": True})),
        ]
        role_ids: dict[str, int] = {}
        for rname, label, desc, perms in roles_data:
            cur = exe(
                "INSERT INTO roles (name, label, description, permissions_json) VALUES (?, ?, ?, ?)",
                (rname, label, desc, perms),
            )
            role_ids[rname] = cur.lastrowid

        # 2. Settings
        settings_data = [
            ("institution_name", "Government Polytechnic, Vijayawada", "Full institution name shown on dashboards and reports"),
            ("institution_code", "AP-POLY-001", "Institution identifier for internal and SBTET-aligned records"),
            ("institution_location", "Vijayawada, Andhra Pradesh, India", "Campus city and state"),
            ("affiliation_note", "AP SBTET Record Template (C-23 Scheme Reference — Verify with Official Portal)", "Displayed on compliance reports"),
            ("attendance_threshold", "75", "Minimum required attendance percentage before shortage warning"),
            ("allow_anonymous_grievance", "1", "Allow students to submit anonymous feedback or grievances"),
            ("offline_sync_enabled", "1", "Allow offline attendance buffering and sync"),
            ("biometric_retention_days", "365", "Default biometric template retention window in days"),
        ]
        for k, v, d in settings_data:
            exe(
                "INSERT INTO settings (key, value, description, updated_at) VALUES (?, ?, ?, ?)",
                (k, v, d, now),
            )

        # 3. Academic Years & Semesters
        cur = exe(
            "INSERT INTO academic_years (code, label, start_date, end_date, is_current) VALUES (?, ?, ?, ?, ?)",
            ("2026-27", "Academic Year 2026–27", "2026-06-15", "2027-04-30", 1),
        )
        ay_id = cur.lastrowid
        exe(
            "INSERT INTO academic_years (code, label, start_date, end_date, is_current) VALUES (?, ?, ?, ?, ?)",
            ("2025-26", "Academic Year 2025–26", "2025-06-15", "2026-04-30", 0),
        )

        sem_ids: dict[int, int] = {}
        for s_num in range(1, 7):
            c = exe(
                "INSERT INTO semesters (number, name, academic_year_id, is_active) VALUES (?, ?, ?, ?)",
                (s_num, f"Semester {s_num}", ay_id, 1 if s_num in (1, 3, 5) else 0),
            )
            sem_ids[s_num] = c.lastrowid

        # 4. Departments (AP Polytechnic branches)
        depts = [
            ("AI", "Artificial Intelligence & Machine Learning", "AI & ML", "Dr. K. Padmavathi", "hod.ai@edunexa.edu.in", "9848011221"),
            ("CME", "Computer Engineering", "CME", "Sri P. Srinivasa Rao", "hod.cme@edunexa.edu.in", "9848011222"),
            ("ECE", "Electronics & Communication Engineering", "ECE", "Dr. M. Venkateswarlu", "hod.ece@edunexa.edu.in", "9848011223"),
            ("EEE", "Electrical & Electronics Engineering", "EEE", "Smt. B. Lakshmi Devi", "hod.eee@edunexa.edu.in", "9848011224"),
            ("MEC", "Mechanical Engineering", "MECH", "Sri G. Ramesh Babu", "hod.mec@edunexa.edu.in", "9848011225"),
        ]
        dept_ids: dict[str, int] = {}
        for code, name, short, hod, email, phone in depts:
            c = exe(
                "INSERT INTO departments (code, name, short_name, hod_name, email, phone, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                (code, name, short, hod, email, phone, now),
            )
            dept_ids[code] = c.lastrowid

        # 5. Core Users (5 roles!)
        def create_user(username, email, password, full_name, role_name, dept_code=None, phone=""):
            c = exe(
                """INSERT INTO users
                (username, email, password_hash, full_name, role_id, department_id, phone, avatar_initials, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (
                    username,
                    email,
                    generate_password_hash(password),
                    full_name,
                    role_ids[role_name],
                    dept_ids.get(dept_code) if dept_code else None,
                    phone,
                    _initials(full_name),
                    now,
                    now,
                ),
            )
            return c.lastrowid

        super_admin_uid = create_user("superadmin", "superadmin@edunexa.edu.in", "SuperAdmin@123", "Dr. R. Subba Rao", "super_admin", None, "9848000001")
        admin_uid = create_user("admin", "admin@edunexa.edu.in", "Admin@123", "Smt. K. Sailaja", "college_admin", None, "9848000002")
        hod_ai_uid = create_user("hod_ai", "hod.ai@edunexa.edu.in", "Hod@123", "Dr. K. Padmavathi", "hod", "AI", "9848011221")
        hod_cme_uid = create_user("hod_cme", "hod.cme@edunexa.edu.in", "Hod@123", "Sri P. Srinivasa Rao", "hod", "CME", "9848011222")

        # 6. Faculty
        fac_specs = [
            ("faculty", "FAC-AI-001", "Sri V. Nagendra Babu", "AI", "Senior Lecturer", "M.Tech (AI & DS)", "Machine Learning, Python", "9848123001", "nagendra.ai@edunexa.edu.in", "Faculty@123"),
            ("faculty_anitha", "FAC-AI-002", "Smt. T. Anitha Kumari", "AI", "Lecturer", "M.Tech (CSE)", "Data Structures, DBMS", "9848123002", "anitha.ai@edunexa.edu.in", "Faculty@123"),
            ("faculty_ravi", "FAC-CME-001", "Sri D. Ravi Kumar", "CME", "Senior Lecturer", "M.Tech (CSE)", "Web Technologies, Java", "9848123003", "ravi.cme@edunexa.edu.in", "Faculty@123"),
            ("faculty_sujatha", "FAC-ECE-001", "Smt. N. Sujatha", "ECE", "Lecturer", "M.Tech (VLSI)", "Digital Electronics, IoT", "9848123004", "sujatha.ece@edunexa.edu.in", "Faculty@123"),
            ("faculty_prasad", "FAC-EEE-001", "Sri K. Vara Prasad", "EEE", "Lecturer", "M.Tech (Power Sys)", "Electrical Circuits, Machines", "9848123005", "prasad.eee@edunexa.edu.in", "Faculty@123"),
            ("faculty_mohan", "FAC-MEC-001", "Sri S. Mohan Krishna", "MEC", "Senior Lecturer", "M.Tech (Thermal)", "CAD/CAM, Engineering Mechanics", "9848123006", "mohan.mec@edunexa.edu.in", "Faculty@123"),
        ]
        fac_ids: list[int] = []
        fac_user_ids: list[int] = []
        for uname, fuid, fname, dcode, desig, qual, spec, phone, email, pwd in fac_specs:
            uid = create_user(uname, email, pwd, fname, "faculty", dcode, phone)
            fac_user_ids.append(uid)
            c = exe(
                """INSERT INTO faculty
                (user_id, faculty_uid, full_name, department_id, designation, qualification, specialization, phone, email, max_weekly_periods, joining_date, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 24, '2020-07-01', 1, ?, ?)""",
                (uid, fuid, fname, dept_ids[dcode], desig, qual, spec, phone, email, now, now),
            )
            fac_ids.append(c.lastrowid)

        # 7. Subjects (Sem 3 AI, CME, ECE focus + Sem 1/5 variety)
        subj_specs = [
            ("AI-301", "Python Programming for AI", "AI", 3, fac_ids[0], "Theory", 4.0, 5),
            ("AI-302", "Data Structures & Algorithms", "AI", 3, fac_ids[1], "Theory", 4.0, 5),
            ("AI-303", "Database Management Systems", "AI", 3, fac_ids[1], "Theory", 3.5, 4),
            ("AI-304", "Applied Mathematics III", "AI", 3, fac_ids[0], "Theory", 3.0, 4),
            ("AI-305", "Python & AI Lab", "AI", 3, fac_ids[0], "Lab", 2.0, 6),
            ("AI-306", "DBMS & Web Lab", "AI", 3, fac_ids[1], "Lab", 2.0, 6),
            ("CME-301", "Object Oriented Programming (Java)", "CME", 3, fac_ids[2], "Theory", 4.0, 5),
            ("CME-302", "Web Technologies", "CME", 3, fac_ids[2], "Theory", 3.5, 4),
            ("CME-303", "Computer Networks", "CME", 3, fac_ids[2], "Theory", 3.5, 4),
            ("CME-304", "Web Development Lab", "CME", 3, fac_ids[2], "Lab", 2.0, 6),
            ("ECE-301", "Digital Electronics", "ECE", 3, fac_ids[3], "Theory", 4.0, 5),
            ("ECE-302", "Microcontrollers & IoT", "ECE", 3, fac_ids[3], "Theory", 3.5, 4),
            ("EEE-301", "Electrical Machines I", "EEE", 3, fac_ids[4], "Theory", 4.0, 5),
            ("MEC-301", "Strength of Materials", "MEC", 3, fac_ids[5], "Theory", 4.0, 5),
        ]
        subj_ids: dict[str, int] = {}
        for code, name, dcode, sem_no, fid, stype, credits, wp in subj_specs:
            c = exe(
                """INSERT INTO subjects
                (code, name, department_id, semester_id, faculty_id, subject_type, credits, weekly_periods, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (code, name, dept_ids[dcode], sem_ids[sem_no], fid, stype, credits, wp),
            )
            subj_ids[code] = c.lastrowid

        # 8. Students (18 realistic AP Polytechnic students across departments)
        student_specs = [
            ("student", "25001-AI-001", "Aarav Kumar Reddy", "Male", "2007-04-12", "AI", 3, "A", "9849010001", "aarav.ai001@edunexa.edu.in", "Suresh Reddy", "9849020001", "Benz Circle, Vijayawada", "ADM-2025-101"),
            ("ananya", "25001-AI-002", "Ananya Devi Ch", "Female", "2007-08-21", "AI", 3, "A", "9849010002", "ananya.ai002@edunexa.edu.in", "Raghava Rao Ch", "9849020002", "Patamata, Vijayawada", "ADM-2025-102"),
            ("rahul", "25001-AI-003", "Rahul Naik Banavath", "Male", "2007-01-15", "AI", 3, "A", "9849010003", "rahul.ai003@edunexa.edu.in", "Lakshman Naik", "9849020003", "Guntur Road, Mangalagiri", "ADM-2025-103"),
            ("sravani", "25001-AI-004", "Sravani Lakshmi P", "Female", "2007-11-03", "AI", 3, "A", "9849010004", "sravani.ai004@edunexa.edu.in", "Venkatesh P", "9849020004", "Autonagar, Vijayawada", "ADM-2025-104"),
            ("karthik", "25001-AI-005", "Karthikeya Varma G", "Male", "2007-06-19", "AI", 3, "A", "9849010005", "karthik.ai005@edunexa.edu.in", "Narayana Varma", "9849020005", "Poranki, Vijayawada", "ADM-2025-105"),
            ("meghana", "25001-AI-006", "Meghana Sri K", "Female", "2007-09-28", "AI", 3, "A", "9849010006", "meghana.ai006@edunexa.edu.in", "Prakash Rao K", "9849020006", "Bhavanipuram, Vijayawada", "ADM-2025-106"),
            ("sai", "25001-AI-007", "Sai Charan Teja M", "Male", "2007-02-10", "AI", 3, "A", "9849010007", "sai.ai007@edunexa.edu.in", "Subramanyam M", "9849020007", "Governorpet, Vijayawada", "ADM-2025-107"),
            ("divya", "25001-AI-008", "Divya Jyothi B", "Female", "2007-05-14", "AI", 3, "A", "9849010008", "divya.ai008@edunexa.edu.in", "Satyanarayana B", "9849020008", "Kanuru, Vijayawada", "ADM-2025-108"),
            ("vamsi", "25001-CM-001", "Vamsi Krishna T", "Male", "2007-03-08", "CME", 3, "A", "9849010009", "vamsi.cm001@edunexa.edu.in", "Ramanaiah T", "9849020009", "Suryaraopet, Vijayawada", "ADM-2025-201"),
            ("harika", "25001-CM-002", "Harika Nandini V", "Female", "2007-07-26", "CME", 3, "A", "9849010010", "harika.cm002@edunexa.edu.in", "Srinivas V", "9849020010", "Eluru Road, Vijayawada", "ADM-2025-202"),
            ("nikhil", "25001-CM-003", "Nikhil Sai D", "Male", "2007-12-11", "CME", 3, "A", "9849010011", "nikhil.cm003@edunexa.edu.in", "Hanumanth Rao D", "9849020011", "Nuzvid Town", "ADM-2025-203"),
            ("bhavya", "25001-CM-004", "Bhavya Sree N", "Female", "2007-10-05", "CME", 3, "A", "9849010012", "bhavya.cm004@edunexa.edu.in", "Narasimha Rao N", "9849020012", "Tenali, Guntur", "ADM-2025-204"),
            ("rohit", "25001-EC-001", "Rohit Kumar S", "Male", "2007-04-30", "ECE", 3, "A", "9849010013", "rohit.ec001@edunexa.edu.in", "Mohan Rao S", "9849020013", "Machilipatnam", "ADM-2025-301"),
            ("pooja", "25001-EC-002", "Poojitha Devi R", "Female", "2007-06-12", "ECE", 3, "A", "9849010014", "pooja.ec002@edunexa.edu.in", "Krishna Murthy R", "9849020014", "Gudivada", "ADM-2025-302"),
            ("teja", "25001-EC-003", "Tejeswar Rao K", "Male", "2007-08-09", "ECE", 3, "A", "9849010015", "teja.ec003@edunexa.edu.in", "Appa Rao K", "9849020015", "Ibrahimpatnam", "ADM-2025-303"),
            ("tarun", "25001-EE-001", "Tarun Kumar P", "Male", "2007-03-22", "EEE", 3, "A", "9849010016", "tarun.ee001@edunexa.edu.in", "Samba Siva Rao P", "9849020016", "Kankipadu", "ADM-2025-401"),
            ("sneha", "25001-EE-002", "Sneha Latha M", "Female", "2007-09-17", "EEE", 3, "A", "9849010017", "sneha.ee002@edunexa.edu.in", "Sudhakar M", "9849020017", "Tadepalli", "ADM-2025-402"),
            ("manoj", "25001-ME-001", "Manoj Kumar Y", "Male", "2007-01-29", "MEC", 3, "A", "9849010018", "manoj.me001@edunexa.edu.in", "Yogeswar Y", "9849020018", "Nandigama", "ADM-2025-501"),
        ]
        student_rows: list[tuple[int, int, str]] = []  # (student_id, user_id, dept_code)
        for idx, (uname, roll, fname, gender, dob, dcode, sem_no, sec, phone, email, pname, pphone, addr, adm) in enumerate(student_specs, start=1):
            uid = create_user(uname, email, "Student@123", fname, "student", dcode, phone)
            suid = f"EDU-S-{2025}{idx:04d}"
            c = exe(
                """INSERT INTO students
                (user_id, student_uid, roll_no, full_name, gender, dob, department_id, branch, semester_id, section, academic_year_id,
                 phone, email, parent_name, parent_phone, address, admission_no, admission_date, admission_category, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2025-07-10', 'POLYCET', 1, ?, ?)""",
                (uid, suid, roll, fname, gender, dob, dept_ids[dcode], dcode, sem_ids[sem_no], sec, ay_id, phone, email, pname, pphone, addr, adm, now, now),
            )
            student_rows.append((c.lastrowid, uid, dcode))

        # 9. Examinations
        c1 = exe(
            "INSERT INTO examinations (name, exam_type, semester_id, academic_year_id, start_date, end_date, max_marks, is_published, created_at) VALUES (?, ?, ?, ?, ?, ?, 100, 1, ?)",
            ("Unit Test I (Mid-1)", "Internal", sem_ids[3], ay_id, "2026-08-18", "2026-08-22", now),
        )
        exam1_id = c1.lastrowid
        c2 = exe(
            "INSERT INTO examinations (name, exam_type, semester_id, academic_year_id, start_date, end_date, max_marks, is_published, created_at) VALUES (?, ?, ?, ?, ?, ?, 100, 1, ?)",
            ("Semester End Assessment", "Semester", sem_ids[3], ay_id, "2026-11-12", "2026-11-24", now),
        )
        exam2_id = c2.lastrowid

        # 10. Internal Marks (realistic spread)
        rng = random.Random(42)
        dept_subjects = {
            "AI": ["AI-301", "AI-302", "AI-303", "AI-304", "AI-305"],
            "CME": ["CME-301", "CME-302", "CME-303"],
            "ECE": ["ECE-301", "ECE-302"],
            "EEE": ["EEE-301"],
            "MEC": ["MEC-301"],
        }
        for sid, _, dcode in student_rows:
            for scode in dept_subjects[dcode]:
                for eid in (exam1_id, exam2_id):
                    internal = round(rng.uniform(13, 20), 1)
                    assign = round(rng.uniform(6, 10), 1)
                    practical = round(rng.uniform(6, 10), 1)
                    lab_rec = round(rng.uniform(7, 10), 1)
                    external = round(rng.uniform(32, 50), 1) if eid == exam2_id else 0.0
                    if eid == exam1_id:
                        max_total = 40.0
                        total = round(internal + assign + practical, 1)
                    else:
                        max_total = 100.0
                        total = round(min(100.0, internal + assign + practical + lab_rec + external), 1)
                    pct = round((total / max_total) * 100, 1)
                    grade, status = compute_grade(pct)
                    exe(
                        """INSERT INTO internal_marks
                        (student_id, subject_id, examination_id, internal_score, assignment_score, practical_score, lab_record_score, external_score,
                         total_score, max_total, percentage, grade, status, entered_by_user_id, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (sid, subj_ids[scode], eid, internal, assign, practical, lab_rec if eid == exam2_id else 0.0, external, total, max_total, pct, grade, status, fac_user_ids[0], now),
                    )

        # 11. Attendance (last 18 working days + deliberate <75% shortage students for realistic demo!)
        work_days: list[str] = []
        d = date.today()
        while len(work_days) < 18:
            if d.weekday() < 6:  # Mon-Sat
                work_days.append(d.isoformat())
            d -= timedelta(days=1)
        work_days.reverse()

        low_att_indices = {2, 6, 10, 14}  # Rahul, Sai Charan, Nikhil, Tejeswar (<75%)
        for s_idx, (sid, _, dcode) in enumerate(student_rows):
            subjs = dept_subjects[dcode][:3]
            present_prob = 0.62 if s_idx in low_att_indices else (0.94 if s_idx in (0, 1, 3, 8, 9) else 0.85)
            for day_i, day_str in enumerate(work_days):
                for p_no, scode in enumerate(subjs, start=1):
                    r = rng.random()
                    if r < present_prob:
                        status = "Present"
                    elif r < present_prob + 0.05:
                        status = "Late"
                    else:
                        status = "Absent"
                    source = "AI-Face" if (day_i % 3 == 0 and status == "Present" and dcode == "AI") else "Manual"
                    conf = round(rng.uniform(76.0, 95.0), 1) if source == "AI-Face" else None
                    exe(
                        """INSERT INTO attendance
                        (student_id, subject_id, faculty_id, class_date, period_no, status, source, confidence_score, verification_status,
                         remarks, marked_by_user_id, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Verified', '', ?, ?, ?)""",
                        (
                            sid,
                            subj_ids[scode],
                            fac_ids[0] if dcode == "AI" else fac_ids[2],
                            day_str,
                            p_no,
                            status,
                            source,
                            conf,
                            fac_user_ids[0] if dcode == "AI" else fac_user_ids[2],
                            now,
                            now,
                        ),
                    )

        # Sample attendance audit entry
        first_att = conn.execute(_adapt_sql("SELECT id, student_id, subject_id, class_date, period_no FROM attendance LIMIT 1")).fetchone()
        if first_att:
            att_id = first_att["id"] if isinstance(first_att, dict) else first_att[0]
            st_id = first_att["student_id"] if isinstance(first_att, dict) else first_att[1]
            sb_id = first_att["subject_id"] if isinstance(first_att, dict) else first_att[2]
            cd = first_att["class_date"] if isinstance(first_att, dict) else first_att[3]
            pn = first_att["period_no"] if isinstance(first_att, dict) else first_att[4]
            exe(
                """INSERT INTO attendance_audit
                (attendance_id, student_id, subject_id, class_date, period_no, old_status, new_status, reason, changed_by_user_id, changed_by_name, changed_at)
                VALUES (?, ?, ?, ?, ?, 'Absent', 'Present', 'Verified medical certificate / lab duty', ?, 'Sri V. Nagendra Babu', ?)""",
                (att_id, st_id, sb_id, cd, pn, fac_user_ids[0], now),
            )

        # 12. 7-Period Timetable (Mon-Sat) for AI & CME Sem 3 Section A
        period_times = [
            (1, "09:30", "10:20"),
            (2, "10:20", "11:10"),
            (3, "11:20", "12:10"),
            (4, "12:10", "13:00"),
            (5, "13:45", "14:35"),
            (6, "14:35", "15:25"),
            (7, "15:25", "16:15"),
        ]
        ai_schedule = {
            "Monday":    [("AI-301", fac_ids[0], "Room 201", "Lecture"), ("AI-302", fac_ids[1], "Room 201", "Lecture"), ("AI-303", fac_ids[1], "Room 201", "Lecture"), ("AI-304", fac_ids[0], "Room 201", "Lecture"), ("AI-305", fac_ids[0], "AI Lab 1", "Lab"), ("AI-305", fac_ids[0], "AI Lab 1", "Lab"), ("AI-305", fac_ids[0], "AI Lab 1", "Lab")],
            "Tuesday":   [("AI-302", fac_ids[1], "Room 201", "Lecture"), ("AI-301", fac_ids[0], "Room 201", "Lecture"), ("AI-304", fac_ids[0], "Room 201", "Lecture"), ("AI-303", fac_ids[1], "Room 201", "Lecture"), ("AI-306", fac_ids[1], "DBMS Lab", "Lab"), ("AI-306", fac_ids[1], "DBMS Lab", "Lab"), ("AI-306", fac_ids[1], "DBMS Lab", "Lab")],
            "Wednesday": [("AI-303", fac_ids[1], "Room 201", "Lecture"), ("AI-304", fac_ids[0], "Room 201", "Lecture"), ("AI-301", fac_ids[0], "Room 201", "Lecture"), ("AI-302", fac_ids[1], "Room 201", "Lecture"), ("AI-305", fac_ids[0], "AI Lab 1", "Lab"), ("AI-305", fac_ids[0], "AI Lab 1", "Lab"), ("AI-304", fac_ids[0], "Room 201", "Tutorial")],
            "Thursday":  [("AI-301", fac_ids[0], "Room 201", "Lecture"), ("AI-303", fac_ids[1], "Room 201", "Lecture"), ("AI-302", fac_ids[1], "Room 201", "Lecture"), ("AI-304", fac_ids[0], "Room 201", "Lecture"), ("AI-306", fac_ids[1], "DBMS Lab", "Lab"), ("AI-306", fac_ids[1], "DBMS Lab", "Lab"), ("AI-301", fac_ids[0], "Room 201", "Tutorial")],
            "Friday":    [("AI-304", fac_ids[0], "Room 201", "Lecture"), ("AI-302", fac_ids[1], "Room 201", "Lecture"), ("AI-301", fac_ids[0], "Room 201", "Lecture"), ("AI-303", fac_ids[1], "Room 201", "Lecture"), ("AI-305", fac_ids[0], "AI Lab 1", "Lab"), ("AI-306", fac_ids[1], "DBMS Lab", "Lab"), ("AI-302", fac_ids[1], "Room 201", "Tutorial")],
            "Saturday":  [("AI-301", fac_ids[0], "Room 201", "Lecture"), ("AI-302", fac_ids[1], "Room 201", "Lecture"), ("AI-303", fac_ids[1], "Room 201", "Lecture"), ("AI-304", fac_ids[0], "Room 201", "Tutorial"), ("AI-301", fac_ids[0], "Seminar Hall", "Seminar"), ("AI-302", fac_ids[1], "Room 201", "Tutorial"), ("AI-303", fac_ids[1], "Room 201", "Tutorial")],
        }
        for day_name, periods in ai_schedule.items():
            for (pno, st, et), (scode, fid, room, stype) in zip(period_times, periods):
                exe(
                    """INSERT INTO timetable
                    (department_id, semester_id, section, academic_year_id, day_of_week, period_no, start_time, end_time, subject_id, faculty_id, room_no, session_type)
                    VALUES (?, ?, 'A', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (dept_ids["AI"], sem_ids[3], ay_id, day_name, pno, st, et, subj_ids[scode], fid, room, stype),
                )

        cme_schedule = {
            "Monday":    [("CME-301", fac_ids[2], "Room 302", "Lecture"), ("CME-302", fac_ids[2], "Room 302", "Lecture"), ("CME-303", fac_ids[2], "Room 302", "Lecture"), ("CME-301", fac_ids[2], "Room 302", "Tutorial"), ("CME-304", fac_ids[2], "Web Lab", "Lab"), ("CME-304", fac_ids[2], "Web Lab", "Lab"), ("CME-304", fac_ids[2], "Web Lab", "Lab")],
            "Tuesday":   [("CME-302", fac_ids[2], "Room 302", "Lecture"), ("CME-303", fac_ids[2], "Room 302", "Lecture"), ("CME-301", fac_ids[2], "Room 302", "Lecture"), ("CME-302", fac_ids[2], "Room 302", "Tutorial"), ("CME-304", fac_ids[2], "Web Lab", "Lab"), ("CME-304", fac_ids[2], "Web Lab", "Lab"), ("CME-303", fac_ids[2], "Room 302", "Tutorial")],
        }
        for day_name, periods in cme_schedule.items():
            for (pno, st, et), (scode, fid, room, stype) in zip(period_times, periods):
                exe(
                    """INSERT INTO timetable
                    (department_id, semester_id, section, academic_year_id, day_of_week, period_no, start_time, end_time, subject_id, faculty_id, room_no, session_type)
                    VALUES (?, ?, 'A', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (dept_ids["CME"], sem_ids[3], ay_id, day_name, pno, st, et, subj_ids[scode], fid, room, stype),
                )

        # 13. Notices
        notices_seed = [
            ("Semester III Internal Assessment Schedule Released", "Unit Test II and practical lab record verification will begin from 10th January 2027. Students must maintain minimum 75% attendance to remain eligible without condonation review.", "Examination", "High", "all", None, 1, admin_uid, "Smt. K. Sailaja"),
            ("AI & ML Department Technical Symposium — EduTech 2027", "Paper presentation, mini-project expo, and Python coding challenge registrations are open in AI Lab 1. Submit team names to Sri V. Nagendra Babu by Friday.", "Event", "Normal", "all", dept_ids["AI"], 0, hod_ai_uid, "Dr. K. Padmavathi"),
            ("Biometric Attendance Consent & Manual Option Notice", "AI face recognition attendance is strictly opt-in with signed consent. Students preferring manual roll-call may continue using standard attendance with zero academic penalty.", "Department", "High", "all", dept_ids["AI"], 1, hod_ai_uid, "Dr. K. Padmavathi"),
            ("Sankranti Festival Holidays Notification", "College remains closed from 13th to 16th January 2027 on account of Bhogi, Sankranti, and Kanuma. Regular 7-period classes resume on 17th January 2027.", "Holiday", "Normal", "all", None, 0, admin_uid, "Smt. K. Sailaja"),
            ("Faculty Workload & SBTET Record Verification", "All HODs and faculty are requested to review internal marks and attendance summaries in the AP SBTET Compliance module before monthly archiving.", "Announcement", "High", "faculty", None, 0, super_admin_uid, "Dr. R. Subba Rao"),
        ]
        for title, body, cat, pri, aud, did, pinned, auid, aname in notices_seed:
            exe(
                """INSERT INTO notices
                (title, body, category, priority, audience_role, department_id, is_pinned, valid_until, author_user_id, author_name, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?)""",
                (title, body, cat, pri, aud, did, pinned, auid, aname, now),
            )

        # 14. Notifications
        notifs_seed = [
            (student_rows[0][1], "Welcome to EduNexa", "Your Semester 3 timetable, attendance, and internal marks are live.", "info", "/dashboard", 0),
            (student_rows[2][1], "Attendance Shortage Alert", "Your current attendance is below 75%. Please meet your HOD/faculty advisor.", "warning", "/attendance/history", 0),
            (admin_uid, "Pending Grievances", "There are open student service requests awaiting review.", "warning", "/grievances", 0),
            (hod_ai_uid, "Department Summary Ready", "Monthly AI & ML attendance analytics and shortage list are updated.", "success", "/sbtet", 0),
            (fac_user_ids[0], "AI Attendance Ready", "Face recognition module is configured with manual verification fallback.", "info", "/ai-attendance", 0),
        ]
        for uid, title, msg, ntype, link, read in notifs_seed:
            exe(
                "INSERT INTO notifications (user_id, title, message, notif_type, link_url, is_read, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, title, msg, ntype, link, read, now),
            )

        # 15. Grievances
        grievances_seed = [
            ("GRV-2026-1001", student_rows[0][1], student_rows[0][0], dept_ids["AI"], "Bonafide Certificate", "Bonafide certificate for scholarship renewal", "Requesting a bonafide certificate for Jnanabhumi / ePASS scholarship renewal for AY 2026-27.", 0, "Normal", "Open", admin_uid, ""),
            ("GRV-2026-1002", student_rows[1][1], student_rows[1][0], dept_ids["AI"], "Laboratory Fault", "Projector HDMI port issue in AI Lab 1", "System #04 and overhead projector HDMI splitter in AI Lab 1 intermittently disconnects during lab sessions.", 0, "High", "In Progress", fac_user_ids[0], "Technician notified; replacement cable ordered."),
            ("GRV-2026-1003", student_rows[2][1], student_rows[2][0], dept_ids["AI"], "Academic Grievance", "Review of Unit Test I Python marks", "Requesting re-verification of Question 3(b) evaluation in AI-301 Unit Test I answer script.", 0, "Normal", "Resolved", hod_ai_uid, "Script re-checked; 2 marks updated after moderation."),
            ("GRV-2026-1004", None, None, dept_ids["CME"], "Anonymous Feedback", "Request for extended library hours before exams", "Extending central library reading room till 7:30 PM during semester exam weeks would help hostellers.", 1, "Low", "Open", admin_uid, ""),
        ]
        for tid, suid, sid, did, cat, subj, desc, anon, pri, status, ass, res in grievances_seed:
            exe(
                """INSERT INTO grievances
                (ticket_id, submitted_by_user_id, student_id, department_id, category, subject, description, is_anonymous, priority, status, assigned_to_user_id, resolution_notes, resolved_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (tid, suid, sid, did, cat, subj, desc, anon, pri, status, ass, res, now if status == "Resolved" else None, now, now),
            )

        # 16. Initial Activity Logs
        exe(
            "INSERT INTO activity_logs (user_id, username, role_name, action, module, details, ip_address, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (super_admin_uid, "superadmin", "super_admin", "SYSTEM_INIT", "System", "EduNexa database initialized with AP Polytechnic demo dataset", "127.0.0.1", now),
        )
