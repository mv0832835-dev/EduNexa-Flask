"""Student Management Blueprint: Full CRUD, search/filter/pagination, Excel import, profile."""
from __future__ import annotations

import math
from pathlib import Path
import pandas as pd
from flask import Blueprint, flash, redirect, render_template, request, url_for

from config import Config
from models.db import execute_db, query_all, query_one
from services.attendance_service import get_student_attendance_summary, get_student_subject_breakdown, get_threshold
from services.auth_service import (
    get_current_user,
    get_hod_department_id,
    hash_password,
    log_activity,
    login_required,
    now_str,
    roles_required,
    safe_int,
    sanitize_filename,
)

students_bp = Blueprint("students", __name__, url_prefix="/students")


@students_bp.route("")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def list_students():
    user = get_current_user()
    search = request.args.get("q", "").strip()
    dept_filter = request.args.get("department_id", "").strip()
    sem_filter = request.args.get("semester_id", "").strip()
    status_filter = request.args.get("status", "active").strip()
    page = max(1, safe_int(request.args.get("page", 1), 1))
    per_page = Config.DEFAULT_PAGE_SIZE

    clauses = []
    params: list = []

    if user["role_name"] == "hod" and user["department_id"]:
        clauses.append("s.department_id = ?")
        params.append(user["department_id"])
    elif dept_filter:
        clauses.append("s.department_id = ?")
        params.append(safe_int(dept_filter))

    if sem_filter:
        clauses.append("s.semester_id = ?")
        params.append(safe_int(sem_filter))

    if status_filter == "active":
        clauses.append("s.is_active = 1")
    elif status_filter == "inactive":
        clauses.append("s.is_active = 0")

    if search:
        like = f"%{search}%"
        clauses.append("(s.roll_no LIKE ? OR s.full_name LIKE ? OR s.student_uid LIKE ? OR s.phone LIKE ? OR s.email LIKE ?)")
        params.extend([like, like, like, like, like])

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    total_row = query_one(f"SELECT COUNT(*) AS cnt FROM students s {where_sql}", params)
    total = int(total_row["cnt"] if total_row else 0)
    total_pages = max(1, math.ceil(total / per_page))
    page = min(page, total_pages)
    offset = (page - 1) * per_page

    rows = query_all(
        f"""SELECT s.*, d.short_name AS dept_short, d.code AS dept_code, sem.number AS semester_no,
                   ay.code AS ay_code,
                   (SELECT COUNT(*) FROM face_templates ft WHERE ft.student_id = s.id AND ft.is_active = 1 AND ft.consent_given = 1) AS face_enrolled
            FROM students s
            JOIN departments d ON d.id = s.department_id
            JOIN semesters sem ON sem.id = s.semester_id
            JOIN academic_years ay ON ay.id = s.academic_year_id
            {where_sql}
            ORDER BY s.roll_no ASC
            LIMIT ? OFFSET ?""",
        params + [per_page, offset],
    )

    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    semesters = query_all("SELECT * FROM semesters ORDER BY number")
    academic_years = query_all("SELECT * FROM academic_years ORDER BY is_current DESC, code DESC")
    return render_template(
        "students/list.html",
        students=rows,
        departments=departments,
        semesters=semesters,
        academic_years=academic_years,
        search=search,
        dept_filter=dept_filter,
        sem_filter=sem_filter,
        status_filter=status_filter,
        page=page,
        total_pages=total_pages,
        total=total,
    )


@students_bp.route("/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def add_student():
    user = get_current_user()
    roll_no = request.form.get("roll_no", "").strip().upper()
    full_name = request.form.get("full_name", "").strip()
    dept_id = safe_int(request.form.get("department_id"))
    if user["role_name"] == "hod":
        dept_id = get_hod_department_id(user) or 0
    sem_id = safe_int(request.form.get("semester_id"))
    ay_id = safe_int(request.form.get("academic_year_id"))
    if not roll_no or not full_name or not dept_id or not sem_id or not ay_id:
        flash("Roll number, name, department, semester, and academic year are required.", "error")
        return redirect(url_for("students.list_students"))

    dept = query_one("SELECT code FROM departments WHERE id = ?", (dept_id,))
    br_row = query_one("SELECT id FROM branches WHERE department_id = ?", (dept_id,))
    branch_id = br_row["id"] if br_row else None
    branch = dept["code"] if dept else request.form.get("branch", "GEN").strip().upper()
    email = request.form.get("email", "").strip() or f"{roll_no.lower().replace('-', '')}@edunexa.edu.in"
    phone = request.form.get("phone", "").strip()
    create_login = request.form.get("create_login", "1") == "1"
    default_pw = request.form.get("initial_password", "").strip() or "Student@123"
    now = now_str()

    photo_path = ""
    file = request.files.get("photo")
    if file and file.filename:
        ext = Path(file.filename).suffix.lower()
        if ext in (".png", ".jpg", ".jpeg", ".webp"):
            Config.ensure_dirs()
            photos_dir = Config.UPLOAD_DIR / "students"
            photos_dir.mkdir(parents=True, exist_ok=True)
            fname = sanitize_filename(f"{roll_no}_{file.filename}")
            file.save(str(photos_dir / fname))
            photo_path = f"uploads/students/{fname}"

    try:
        user_id = None
        if create_login:
            role_row = query_one("SELECT id FROM roles WHERE name = 'student'")
            uname = roll_no.lower().replace(" ", "")
            initials = "".join([p[0] for p in full_name.split()[:2]]).upper() or "ST"
            user_id = execute_db(
                """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, branch_id, phone, avatar_initials, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (uname, email, hash_password(default_pw), full_name, role_row["id"], dept_id, branch_id, phone, initials, now, now),
            )
        count_row = query_one("SELECT COALESCE(MAX(id), 0) + 1 AS nxt FROM students")
        student_uid = f"EDU-S-{2026}{int(count_row['nxt']):04d}"
        execute_db(
            """INSERT INTO students
               (user_id, student_uid, roll_no, full_name, gender, dob, photo_path, department_id, branch_id, branch, semester_id,
                section, academic_year_id, phone, email, parent_name, parent_phone, address, admission_no, admission_date, admission_category, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (
                user_id,
                student_uid,
                roll_no,
                full_name,
                request.form.get("gender", "Not Specified"),
                request.form.get("dob", ""),
                photo_path,
                dept_id,
                branch_id,
                branch,
                sem_id,
                request.form.get("section", "A").strip().upper()[:2],
                ay_id,
                phone,
                email,
                request.form.get("parent_name", "").strip(),
                request.form.get("parent_phone", "").strip(),
                request.form.get("address", "").strip(),
                request.form.get("admission_no", "").strip(),
                request.form.get("admission_date", ""),
                request.form.get("admission_category", "POLYCET").strip(),
                now,
                now,
            ),
        )
        log_activity("STUDENT_ADDED", "Students", f"Added {roll_no} - {full_name}", user)
        flash(f"Student {full_name} ({roll_no}) added successfully.", "success")
    except Exception as exc:
        flash(f"Could not add student (roll number or email may already exist): {exc}", "error")
    return redirect(url_for("students.list_students"))


@students_bp.route("/<int:student_id>/edit", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def edit_student(student_id: int):
    user = get_current_user()
    st = query_one("SELECT * FROM students WHERE id = ?", (student_id,))
    if not st:
        flash("Student not found.", "error")
        return redirect(url_for("students.list_students"))
    if user["role_name"] == "hod" and st["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from editing student_id={student_id}", user)
        flash("Access denied: you can only edit students in your assigned branch.", "error")
        return redirect(url_for("students.list_students"))

    dept_id = get_hod_department_id(user) if user["role_name"] == "hod" else safe_int(request.form.get("department_id"), st["department_id"])
    dept = query_one("SELECT code FROM departments WHERE id = ?", (dept_id,))
    branch = dept["code"] if dept else st["branch"]
    full_name = request.form.get("full_name", st["full_name"]).strip()
    phone = request.form.get("phone", st["phone"]).strip()
    email = request.form.get("email", st["email"]).strip()

    try:
        execute_db(
            """UPDATE students SET full_name=?, gender=?, dob=?, department_id=?, branch=?, semester_id=?, section=?,
               phone=?, email=?, parent_name=?, parent_phone=?, address=?, admission_no=?, admission_category=?, updated_at=?
               WHERE id=?""",
            (
                full_name,
                request.form.get("gender", st["gender"]),
                request.form.get("dob", st["dob"]),
                dept_id,
                branch,
                safe_int(request.form.get("semester_id"), st["semester_id"]),
                request.form.get("section", st["section"]).strip().upper()[:2],
                phone,
                email,
                request.form.get("parent_name", st["parent_name"]).strip(),
                request.form.get("parent_phone", st["parent_phone"]).strip(),
                request.form.get("address", st["address"]).strip(),
                request.form.get("admission_no", st["admission_no"]).strip(),
                request.form.get("admission_category", st["admission_category"]).strip(),
                now_str(),
                student_id,
            ),
        )
        if st.get("user_id"):
            execute_db("UPDATE users SET full_name=?, phone=?, department_id=?, updated_at=? WHERE id=?", (full_name, phone, dept_id, now_str(), st["user_id"]))
        log_activity("STUDENT_UPDATED", "Students", f"Updated {st['roll_no']}", user)
        flash("Student record updated.", "success")
    except Exception as exc:
        flash(f"Update failed: {exc}", "error")
    return redirect(url_for("students.profile", student_id=student_id))


@students_bp.route("/<int:student_id>/toggle-status", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def toggle_status(student_id: int):
    user = get_current_user()
    st = query_one("SELECT * FROM students WHERE id = ?", (student_id,))
    if not st:
        flash("Student not found.", "error")
        return redirect(url_for("students.list_students"))
    if user["role_name"] == "hod" and st["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from toggling student_id={student_id}", user)
        flash("Access denied: you can only manage students in your assigned branch.", "error")
        return redirect(url_for("students.list_students"))
    new_state = 0 if st["is_active"] else 1
    execute_db("UPDATE students SET is_active = ?, updated_at = ? WHERE id = ?", (new_state, now_str(), student_id))
    if st.get("user_id"):
        execute_db("UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?", (new_state, now_str(), st["user_id"]))
    log_activity("STUDENT_STATUS", "Students", f"Set {st['roll_no']} active={new_state}", user)
    flash(f"Student {'reactivated' if new_state else 'deactivated'}.", "success")
    return redirect(request.referrer or url_for("students.list_students"))


@students_bp.route("/<int:student_id>")
@login_required
def profile(student_id: int):
    user = get_current_user()
    st = query_one(
        """SELECT s.*, d.name AS department_name, d.code AS dept_code, sem.number AS semester_no,
                  sem.name AS semester_name, ay.label AS ay_label
           FROM students s
           JOIN departments d ON d.id = s.department_id
           JOIN semesters sem ON sem.id = s.semester_id
           JOIN academic_years ay ON ay.id = s.academic_year_id
           WHERE s.id = ?""",
        (student_id,),
    )
    if not st:
        flash("Student profile not found.", "error")
        return redirect(url_for("dashboard.index"))

    # Strict privacy check: students can ONLY view their own profile; HODs ONLY their own branch!
    if user["role_name"] == "student" and st.get("user_id") != user["id"]:
        log_activity("PRIVACY_BLOCK", "Students", f"Student blocked from viewing student_id={student_id}", user)
        flash("You can only view your own student profile.", "error")
        return redirect(url_for("dashboard.index"))
    if user["role_name"] == "hod" and st["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from viewing student_id={student_id}", user)
        flash("Access denied: student belongs to another branch.", "error")
        return redirect(url_for("students.list_students"))

    att_summary = get_student_attendance_summary(student_id)
    subject_att = get_student_subject_breakdown(student_id)
    marks = query_all(
        """SELECT m.*, sub.code AS subject_code, sub.name AS subject_name, e.name AS exam_name
           FROM internal_marks m
           JOIN subjects sub ON sub.id = m.subject_id
           JOIN examinations e ON e.id = m.examination_id
           WHERE m.student_id = ?
           ORDER BY e.id DESC, sub.code ASC""",
        (student_id,),
    )
    face_tpl = query_one(
        "SELECT id, sample_count, algorithm, consent_given, consent_date, retention_until FROM face_templates WHERE student_id = ? AND is_active = 1",
        (student_id,),
    )
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    semesters = query_all("SELECT * FROM semesters ORDER BY number")
    return render_template(
        "students/profile.html",
        student=st,
        att_summary=att_summary,
        subject_att=subject_att,
        marks=marks,
        face_tpl=face_tpl,
        threshold=get_threshold(),
        departments=departments,
        semesters=semesters,
    )


@students_bp.route("/me")
@login_required
def my_profile():
    user = get_current_user()
    if user["role_name"] == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        if st:
            return redirect(url_for("students.profile", student_id=st["id"]))
    return render_template("admin/my_account.html", profile_user=user)


@students_bp.route("/import", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def import_students():
    user = get_current_user()
    file = request.files.get("excel_file")
    if not file or not file.filename:
        flash("Please choose an Excel (.xlsx) or CSV file.", "error")
        return redirect(url_for("students.list_students"))
    try:
        if file.filename.lower().endswith(".csv"):
            df = pd.read_csv(file)
        else:
            df = pd.read_excel(file)
    except Exception as exc:
        flash(f"Could not read file: {exc}", "error")
        return redirect(url_for("students.list_students"))

    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    required = {"roll_no", "full_name"}
    if not required.issubset(set(df.columns)):
        flash("File must contain at least columns: roll_no, full_name (optional: department_code, semester, section, phone, email, parent_phone).", "error")
        return redirect(url_for("students.list_students"))

    default_dept = query_one("SELECT id, code FROM departments WHERE is_active = 1 ORDER BY id LIMIT 1")
    default_sem = query_one("SELECT id FROM semesters WHERE number = 3 LIMIT 1") or query_one("SELECT id FROM semesters ORDER BY number LIMIT 1")
    default_ay = query_one("SELECT id FROM academic_years WHERE is_current = 1 LIMIT 1")
    imported = 0
    skipped = 0
    now = now_str()

    for _, row in df.iterrows():
        roll_no = str(row.get("roll_no", "")).strip().upper()
        full_name = str(row.get("full_name", "")).strip()
        if not roll_no or not full_name or roll_no == "NAN":
            skipped += 1
            continue
        if query_one("SELECT id FROM students WHERE roll_no = ?", (roll_no,)):
            skipped += 1
            continue
        dcode = str(row.get("department_code", row.get("branch", ""))).strip().upper()
        dept = query_one("SELECT id, code FROM departments WHERE code = ?", (dcode,)) or default_dept
        sem_num = safe_int(row.get("semester", 3), 3)
        sem = query_one("SELECT id FROM semesters WHERE number = ?", (sem_num,)) or default_sem
        section = str(row.get("section", "A")).strip().upper()[:2] or "A"
        phone = "" if pd.isna(row.get("phone")) else str(row.get("phone", "")).strip()
        email = "" if pd.isna(row.get("email")) else str(row.get("email", "")).strip()
        parent_phone = "" if pd.isna(row.get("parent_phone")) else str(row.get("parent_phone", "")).strip()
        nxt = int(query_one("SELECT COALESCE(MAX(id), 0) + 1 AS n FROM students")["n"])
        try:
            execute_db(
                """INSERT INTO students
                   (student_uid, roll_no, full_name, department_id, branch, semester_id, section, academic_year_id,
                    phone, email, parent_phone, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (f"EDU-IMP-{nxt:04d}", roll_no, full_name, dept["id"], dept["code"], sem["id"], section, default_ay["id"], phone, email, parent_phone, now, now),
            )
            imported += 1
        except Exception:
            skipped += 1

    log_activity("STUDENT_IMPORT", "Students", f"Imported {imported}, skipped {skipped}", user)
    flash(f"Excel import completed: {imported} added, {skipped} skipped (duplicates/invalid).", "success")
    return redirect(url_for("students.list_students"))
