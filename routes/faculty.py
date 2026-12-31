"""Faculty Management Blueprint: CRUD, workload overview, assigned subjects, profile."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import (
    get_current_user,
    get_hod_department_id,
    hash_password,
    log_activity,
    login_required,
    now_str,
    roles_required,
    safe_int,
)

faculty_bp = Blueprint("faculty", __name__, url_prefix="/faculty")


@faculty_bp.route("")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def list_faculty():
    user = get_current_user()
    dept_filter = request.args.get("department_id", "").strip()
    search = request.args.get("q", "").strip()
    clauses = ["f.is_active = 1"]
    params = []

    if user["role_name"] == "hod" and user["department_id"]:
        clauses.append("f.department_id = ?")
        params.append(user["department_id"])
    elif dept_filter:
        clauses.append("f.department_id = ?")
        params.append(safe_int(dept_filter))

    if search:
        like = f"%{search}%"
        clauses.append("(f.faculty_uid LIKE ? OR f.full_name LIKE ? OR f.designation LIKE ? OR f.specialization LIKE ?)")
        params.extend([like, like, like, like])

    where_sql = "WHERE " + " AND ".join(clauses)
    rows = query_all(
        f"""SELECT f.*, d.short_name AS dept_short, d.code AS dept_code,
                   (SELECT COUNT(*) FROM subjects s WHERE s.faculty_id = f.id AND s.is_active = 1) AS subject_count,
                   (SELECT COUNT(*) FROM timetable t WHERE t.faculty_id = f.id) AS assigned_periods
            FROM faculty f
            JOIN departments d ON d.id = f.department_id
            {where_sql}
            ORDER BY d.code, f.full_name""",
        params,
    )
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    return render_template("faculty/list.html", faculty_list=rows, departments=departments, dept_filter=dept_filter, search=search)


@faculty_bp.route("/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def add_faculty():
    user = get_current_user()
    fuid = request.form.get("faculty_uid", "").strip().upper()
    full_name = request.form.get("full_name", "").strip()
    dept_id = get_hod_department_id(user) if user["role_name"] == "hod" else safe_int(request.form.get("department_id"))
    br_row = query_one("SELECT id FROM branches WHERE department_id = ?", (dept_id,))
    branch_id = br_row["id"] if br_row else None
    designation = request.form.get("designation", "Lecturer").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    if not fuid or not full_name or not dept_id:
        flash("Faculty ID, name, and department are required.", "error")
        return redirect(url_for("faculty.list_faculty"))
    now = now_str()
    try:
        role_row = query_one("SELECT id FROM roles WHERE name = 'faculty'")
        uname = fuid.lower().replace("-", "_")
        initials = "".join([p[0] for p in full_name.split()[:2]]).upper() or "FC"
        uid = execute_db(
            """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, branch_id, phone, avatar_initials, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (uname, email or f"{uname}@edunexa.edu.in", hash_password("Faculty@123"), full_name, role_row["id"], dept_id, branch_id, phone, initials, now, now),
        )
        execute_db(
            """INSERT INTO faculty
               (user_id, faculty_uid, full_name, department_id, branch_id, designation, qualification, specialization, phone, email, max_weekly_periods, joining_date, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                uid,
                fuid,
                full_name,
                dept_id,
                branch_id,
                designation,
                request.form.get("qualification", "").strip(),
                request.form.get("specialization", "").strip(),
                phone,
                email,
                safe_int(request.form.get("max_weekly_periods", 24), 24),
                request.form.get("joining_date", ""),
                now,
                now,
            ),
        )
        log_activity("FACULTY_ADDED", "Faculty", f"Registered {fuid} - {full_name}", user)
        flash(f"Faculty {full_name} registered successfully (default login: {uname} / Faculty@123).", "success")
    except Exception as exc:
        flash(f"Could not register faculty: {exc}", "error")
    return redirect(url_for("faculty.list_faculty"))


@faculty_bp.route("/<int:faculty_id>/edit", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def edit_faculty(faculty_id: int):
    user = get_current_user()
    fac = query_one("SELECT * FROM faculty WHERE id = ?", (faculty_id,))
    if not fac:
        flash("Faculty member not found.", "error")
        return redirect(url_for("faculty.list_faculty"))
    if user["role_name"] == "hod" and fac["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from editing faculty_id={faculty_id}", user)
        flash("Access denied: you can only edit faculty in your assigned branch.", "error")
        return redirect(url_for("faculty.list_faculty"))
    full_name = request.form.get("full_name", fac["full_name"]).strip()
    dept_id = get_hod_department_id(user) if user["role_name"] == "hod" else safe_int(request.form.get("department_id"), fac["department_id"])
    phone = request.form.get("phone", fac["phone"]).strip()
    email = request.form.get("email", fac["email"]).strip()
    execute_db(
        """UPDATE faculty SET full_name=?, department_id=?, designation=?, qualification=?, specialization=?,
           phone=?, email=?, max_weekly_periods=?, updated_at=? WHERE id=?""",
        (
            full_name,
            dept_id,
            request.form.get("designation", fac["designation"]).strip(),
            request.form.get("qualification", fac["qualification"]).strip(),
            request.form.get("specialization", fac["specialization"]).strip(),
            phone,
            email,
            safe_int(request.form.get("max_weekly_periods", fac["max_weekly_periods"]), 24),
            now_str(),
            faculty_id,
        ),
    )
    if fac.get("user_id"):
        execute_db("UPDATE users SET full_name=?, department_id=?, phone=?, updated_at=? WHERE id=?", (full_name, dept_id, phone, now_str(), fac["user_id"]))
    log_activity("FACULTY_UPDATED", "Faculty", f"Updated {fac['faculty_uid']}", user)
    flash(f"Faculty profile for {full_name} updated.", "success")
    return redirect(request.referrer or url_for("faculty.list_faculty"))


@faculty_bp.route("/<int:faculty_id>")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def profile(faculty_id: int):
    fac = query_one(
        """SELECT f.*, d.name AS department_name, d.code AS dept_code
           FROM faculty f JOIN departments d ON d.id = f.department_id
           WHERE f.id = ?""",
        (faculty_id,),
    )
    if not fac:
        flash("Faculty profile not found.", "error")
        return redirect(url_for("faculty.list_faculty"))
    user = get_current_user()
    if user["role_name"] == "hod" and fac["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from viewing faculty_id={faculty_id}", user)
        flash("Access denied: faculty member belongs to another branch.", "error")
        return redirect(url_for("faculty.list_faculty"))
    subjects = query_all(
        """SELECT s.*, sem.number AS semester_no FROM subjects s
           JOIN semesters sem ON sem.id = s.semester_id
           WHERE s.faculty_id = ? AND s.is_active = 1 ORDER BY s.code""",
        (faculty_id,),
    )
    schedule = query_all(
        """SELECT t.*, sub.code AS subject_code, sub.name AS subject_name, d.code AS dept_code
           FROM timetable t
           JOIN subjects sub ON sub.id = t.subject_id
           JOIN departments d ON d.id = t.department_id
           WHERE t.faculty_id = ?
           ORDER BY CASE t.day_of_week
             WHEN 'Monday' THEN 1 WHEN 'Tuesday' THEN 2 WHEN 'Wednesday' THEN 3
             WHEN 'Thursday' THEN 4 WHEN 'Friday' THEN 5 ELSE 6 END, t.period_no""",
        (faculty_id,),
    )
    return render_template("faculty/profile.html", fac=fac, subjects=subjects, schedule=schedule)
