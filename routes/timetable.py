"""Timetable Management Blueprint: 7-Period Weekly Grid, Dept/Faculty/Student Views & Conflict Detection."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import get_current_user, log_activity, login_required, roles_required, safe_int

timetable_bp = Blueprint("timetable", __name__, url_prefix="/timetable")

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
PERIOD_SLOTS = [
    (1, "09:30", "10:20"),
    (2, "10:20", "11:10"),
    (3, "11:20", "12:10"),
    (4, "12:10", "13:00"),
    (5, "13:45", "14:35"),
    (6, "14:35", "15:25"),
    (7, "15:25", "16:15"),
]


@timetable_bp.route("")
@login_required
def index():
    user = get_current_user()
    view_mode = request.args.get("view", "department")
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    semesters = query_all("SELECT * FROM semesters ORDER BY number")
    faculty_list = query_all("SELECT id, full_name, department_id FROM faculty WHERE is_active = 1 ORDER BY full_name")
    subjects = query_all("SELECT id, code, name, department_id FROM subjects WHERE is_active = 1 ORDER BY code")

    dept_id = safe_int(request.args.get("department_id")) or (user["department_id"] or (departments[0]["id"] if departments else 1))
    sem_id = safe_int(request.args.get("semester_id")) or 3
    section = request.args.get("section", "A").strip().upper()[:2] or "A"
    fac_id = safe_int(request.args.get("faculty_id"))

    if user["role_name"] == "student":
        st = query_one("SELECT department_id, semester_id, section FROM students WHERE user_id = ?", (user["id"],))
        if st:
            dept_id, sem_id, section = st["department_id"], st["semester_id"], st["section"]
            view_mode = "student"
    elif user["role_name"] == "faculty" and view_mode == "department" and not request.args.get("department_id"):
        own_fac = query_one("SELECT id FROM faculty WHERE user_id = ?", (user["id"],))
        if own_fac:
            fac_id = own_fac["id"]
            view_mode = "faculty"

    if view_mode == "faculty" and fac_id:
        rows = query_all(
            """SELECT t.*, sub.code AS subject_code, sub.name AS subject_name, f.full_name AS faculty_name, d.code AS dept_code
               FROM timetable t
               JOIN subjects sub ON sub.id = t.subject_id
               LEFT JOIN faculty f ON f.id = t.faculty_id
               JOIN departments d ON d.id = t.department_id
               WHERE t.faculty_id = ?""",
            (fac_id,),
        )
    else:
        rows = query_all(
            """SELECT t.*, sub.code AS subject_code, sub.name AS subject_name, f.full_name AS faculty_name, d.code AS dept_code
               FROM timetable t
               JOIN subjects sub ON sub.id = t.subject_id
               LEFT JOIN faculty f ON f.id = t.faculty_id
               JOIN departments d ON d.id = t.department_id
               WHERE t.department_id = ? AND t.semester_id = ? AND t.section = ?""",
            (dept_id, sem_id, section),
        )

    grid: dict[str, dict[int, dict]] = {d: {} for d in DAYS}
    for r in rows:
        grid.setdefault(r["day_of_week"], {})[int(r["period_no"])] = r

    return render_template(
        "timetable/index.html",
        days=DAYS,
        periods=PERIOD_SLOTS,
        grid=grid,
        departments=departments,
        semesters=semesters,
        faculty_list=faculty_list,
        subjects=subjects,
        view_mode=view_mode,
        dept_id=dept_id,
        sem_id=sem_id,
        section=section,
        fac_id=fac_id,
    )


@timetable_bp.route("/save", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def save_slot():
    user = get_current_user()
    dept_id = safe_int(request.form.get("department_id"))
    sem_id = safe_int(request.form.get("semester_id"))
    section = request.form.get("section", "A").strip().upper()[:2] or "A"
    day_of_week = request.form.get("day_of_week", "Monday")
    period_no = max(1, min(7, safe_int(request.form.get("period_no", 1), 1)))
    subject_id = safe_int(request.form.get("subject_id"))
    faculty_id = safe_int(request.form.get("faculty_id")) or None
    room_no = request.form.get("room_no", "Room 101").strip()
    session_type = request.form.get("session_type", "Lecture").strip()
    ay = query_one("SELECT id FROM academic_years WHERE is_current = 1 LIMIT 1")
    ay_id = ay["id"] if ay else 1

    slot_map = {p: (st, et) for p, st, et in PERIOD_SLOTS}
    start_time, end_time = slot_map.get(period_no, ("09:30", "10:20"))

    # Conflict Check 1: Faculty double-booking across classes
    if faculty_id:
        conflict_fac = query_one(
            """SELECT t.id, d.code AS dept_code, t.section, t.room_no
               FROM timetable t JOIN departments d ON d.id = t.department_id
               WHERE t.faculty_id = ? AND t.day_of_week = ? AND t.period_no = ?
                 AND NOT (t.department_id = ? AND t.semester_id = ? AND t.section = ?)""",
            (faculty_id, day_of_week, period_no, dept_id, sem_id, section),
        )
        if conflict_fac:
            flash(f"Faculty Conflict! This faculty is already assigned to {conflict_fac['dept_code']} Sec-{conflict_fac['section']} ({conflict_fac['room_no']}) on {day_of_week} Period {period_no}.", "error")
            return redirect(url_for("timetable.index", department_id=dept_id, semester_id=sem_id, section=section))

    # Conflict Check 2: Room double-booking across classes
    conflict_room = query_one(
        """SELECT t.id, d.code AS dept_code, t.section
           FROM timetable t JOIN departments d ON d.id = t.department_id
           WHERE LOWER(t.room_no) = LOWER(?) AND t.day_of_week = ? AND t.period_no = ?
             AND NOT (t.department_id = ? AND t.semester_id = ? AND t.section = ?)""",
        (room_no, day_of_week, period_no, dept_id, sem_id, section),
    )
    if conflict_room:
        flash(f"Room Conflict! {room_no} is already booked by {conflict_room['dept_code']} Sec-{conflict_room['section']} on {day_of_week} Period {period_no}.", "error")
        return redirect(url_for("timetable.index", department_id=dept_id, semester_id=sem_id, section=section))

    existing = query_one(
        "SELECT id FROM timetable WHERE department_id=? AND semester_id=? AND section=? AND day_of_week=? AND period_no=?",
        (dept_id, sem_id, section, day_of_week, period_no),
    )
    if existing:
        execute_db(
            """UPDATE timetable SET subject_id=?, faculty_id=?, room_no=?, session_type=?, start_time=?, end_time=? WHERE id=?""",
            (subject_id, faculty_id, room_no, session_type, start_time, end_time, existing["id"]),
        )
    else:
        execute_db(
            """INSERT INTO timetable (department_id, semester_id, section, academic_year_id, day_of_week, period_no, start_time, end_time, subject_id, faculty_id, room_no, session_type)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (dept_id, sem_id, section, ay_id, day_of_week, period_no, start_time, end_time, subject_id, faculty_id, room_no, session_type),
        )
    log_activity("TIMETABLE_SAVED", "Timetable", f"{day_of_week} P{period_no} room={room_no}", user)
    flash(f"Timetable updated: {day_of_week} Period {period_no} ({room_no}) — No conflicts detected.", "success")
    return redirect(url_for("timetable.index", department_id=dept_id, semester_id=sem_id, section=section))


@timetable_bp.route("/delete/<int:slot_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def delete_slot(slot_id: int):
    execute_db("DELETE FROM timetable WHERE id = ?", (slot_id,))
    flash("Timetable slot cleared.", "info")
    return redirect(request.referrer or url_for("timetable.index"))
