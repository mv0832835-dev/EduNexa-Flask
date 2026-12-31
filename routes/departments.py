"""Departments, Semesters, Academic Years & Subjects Management Blueprint."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import get_current_user, get_hod_department_id, log_activity, login_required, now_str, roles_required, safe_float, safe_int

departments_bp = Blueprint("departments", __name__, url_prefix="/departments")


@departments_bp.route("")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def index():
    user = get_current_user()
    if user["role_name"] == "hod":
        did = get_hod_department_id(user) or -1
        depts = query_all(
            """SELECT d.*,
                      (SELECT COUNT(*) FROM students s WHERE s.department_id = d.id AND s.is_active = 1) AS student_count,
                      (SELECT COUNT(*) FROM faculty f WHERE f.department_id = d.id AND f.is_active = 1) AS faculty_count,
                      (SELECT COUNT(*) FROM subjects sub WHERE sub.department_id = d.id AND sub.is_active = 1) AS subject_count
               FROM departments d WHERE d.id = ? ORDER BY d.code""",
            (did,),
        )
        subjects = query_all(
            """SELECT sub.*, d.code AS dept_code, sem.number AS semester_no, f.full_name AS faculty_name
               FROM subjects sub
               JOIN departments d ON d.id = sub.department_id
               JOIN semesters sem ON sem.id = sub.semester_id
               LEFT JOIN faculty f ON f.id = sub.faculty_id
               WHERE sub.is_active = 1 AND sub.department_id = ? ORDER BY d.code, sem.number, sub.code""",
            (did,),
        )
        faculty_list = query_all("SELECT id, full_name, department_id FROM faculty WHERE is_active = 1 AND department_id = ? ORDER BY full_name", (did,))
    else:
        depts = query_all(
            """SELECT d.*,
                      (SELECT COUNT(*) FROM students s WHERE s.department_id = d.id AND s.is_active = 1) AS student_count,
                      (SELECT COUNT(*) FROM faculty f WHERE f.department_id = d.id AND f.is_active = 1) AS faculty_count,
                      (SELECT COUNT(*) FROM subjects sub WHERE sub.department_id = d.id AND sub.is_active = 1) AS subject_count
               FROM departments d ORDER BY d.code"""
        )
        subjects = query_all(
            """SELECT sub.*, d.code AS dept_code, sem.number AS semester_no, f.full_name AS faculty_name
               FROM subjects sub
               JOIN departments d ON d.id = sub.department_id
               JOIN semesters sem ON sem.id = sub.semester_id
               LEFT JOIN faculty f ON f.id = sub.faculty_id
               WHERE sub.is_active = 1 ORDER BY d.code, sem.number, sub.code"""
        )
        faculty_list = query_all("SELECT id, full_name, department_id FROM faculty WHERE is_active = 1 ORDER BY full_name")
    semesters = query_all(
        """SELECT sem.*, ay.code AS ay_code FROM semesters sem
           JOIN academic_years ay ON ay.id = sem.academic_year_id ORDER BY ay.code DESC, sem.number ASC"""
    )
    academic_years = query_all("SELECT * FROM academic_years ORDER BY is_current DESC, code DESC")
    return render_template(
        "departments/index.html",
        departments=depts,
        semesters=semesters,
        subjects=subjects,
        faculty_list=faculty_list,
        academic_years=academic_years,
    )


@departments_bp.route("/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin")
def add_department():
    user = get_current_user()
    code = request.form.get("code", "").strip().upper()
    name = request.form.get("name", "").strip()
    short_name = request.form.get("short_name", code).strip().upper()
    if not code or not name:
        flash("Department code and full name are required.", "error")
        return redirect(url_for("departments.index"))
    try:
        execute_db(
            "INSERT INTO departments (code, name, short_name, hod_name, email, phone, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (code, name, short_name, request.form.get("hod_name", "").strip(), request.form.get("email", "").strip(), request.form.get("phone", "").strip(), now_str()),
        )
        log_activity("DEPT_ADDED", "Departments", f"Added department {code} - {name}", user)
        flash(f"Department {code} created.", "success")
    except Exception as exc:
        flash(f"Could not create department: {exc}", "error")
    return redirect(url_for("departments.index"))


@departments_bp.route("/<int:dept_id>/edit", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin")
def edit_department(dept_id: int):
    user = get_current_user()
    d = query_one("SELECT * FROM departments WHERE id = ?", (dept_id,))
    if not d:
        flash("Department not found.", "error")
        return redirect(url_for("departments.index"))
    execute_db(
        "UPDATE departments SET name=?, short_name=?, hod_name=?, email=?, phone=? WHERE id=?",
        (
            request.form.get("name", d["name"]).strip(),
            request.form.get("short_name", d["short_name"]).strip().upper(),
            request.form.get("hod_name", d["hod_name"]).strip(),
            request.form.get("email", d["email"]).strip(),
            request.form.get("phone", d["phone"]).strip(),
            dept_id,
        ),
    )
    log_activity("DEPT_UPDATED", "Departments", f"Updated department {d['code']}", user)
    flash(f"Department {d['code']} updated.", "success")
    return redirect(url_for("departments.index"))


@departments_bp.route("/subjects/<int:subject_id>/edit", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def edit_subject(subject_id: int):
    user = get_current_user()
    s = query_one("SELECT * FROM subjects WHERE id = ?", (subject_id,))
    if not s:
        flash("Subject not found.", "error")
        return redirect(url_for("departments.index"))
    if user["role_name"] == "hod" and s["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from editing subject_id={subject_id}", user)
        flash("Access denied: subject belongs to another branch.", "error")
        return redirect(url_for("departments.index"))
    execute_db(
        "UPDATE subjects SET name=?, subject_type=?, credits=?, weekly_periods=?, faculty_id=? WHERE id=?",
        (
            request.form.get("name", s["name"]).strip(),
            request.form.get("subject_type", s["subject_type"]).strip(),
            safe_float(request.form.get("credits", s["credits"]), 3.0),
            safe_int(request.form.get("weekly_periods", s["weekly_periods"]), 4),
            safe_int(request.form.get("faculty_id")) or None,
            subject_id,
        ),
    )
    log_activity("SUBJECT_UPDATED", "Academics", f"Updated subject {s['code']}", user)
    flash(f"Subject {s['code']} updated.", "success")
    return redirect(url_for("departments.index"))


@departments_bp.route("/subjects/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def add_subject():
    user = get_current_user()
    code = request.form.get("code", "").strip().upper()
    name = request.form.get("name", "").strip()
    dept_id = get_hod_department_id(user) if user["role_name"] == "hod" else safe_int(request.form.get("department_id"))
    sem_id = safe_int(request.form.get("semester_id"))
    fac_id = safe_int(request.form.get("faculty_id")) or None
    if not code or not name or not dept_id or not sem_id:
        flash("Subject code, name, department, and semester are required.", "error")
        return redirect(url_for("departments.index"))
    try:
        execute_db(
            """INSERT INTO subjects (code, name, department_id, semester_id, faculty_id, subject_type, credits, weekly_periods, is_active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (code, name, dept_id, sem_id, fac_id, request.form.get("subject_type", "Theory"), safe_float(request.form.get("credits", 3.0), 3.0), safe_int(request.form.get("weekly_periods", 4), 4)),
        )
        log_activity("SUBJECT_ADDED", "Academics", f"Added subject {code}", user)
        flash(f"Subject {code} — {name} added.", "success")
    except Exception as exc:
        flash(f"Could not add subject: {exc}", "error")
    return redirect(url_for("departments.index"))


@departments_bp.route("/academic-year/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin")
def add_academic_year():
    code = request.form.get("code", "").strip()
    label = request.form.get("label", f"Academic Year {code}").strip()
    if not code:
        flash("Academic year code is required.", "error")
        return redirect(url_for("departments.index"))
    try:
        ay_id = execute_db(
            "INSERT INTO academic_years (code, label, start_date, end_date, is_current) VALUES (?, ?, ?, ?, 0)",
            (code, label, request.form.get("start_date", ""), request.form.get("end_date", "")),
        )
        for s_num in range(1, 7):
            execute_db("INSERT INTO semesters (number, name, academic_year_id, is_active) VALUES (?, ?, ?, 1)", (s_num, f"Semester {s_num}", ay_id))
        flash(f"Academic year {code} added with 6 semesters.", "success")
    except Exception as exc:
        flash(f"Could not add academic year: {exc}", "error")
    return redirect(url_for("departments.index"))
