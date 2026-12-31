"""Academic Management Blueprint: Exams, Internal/Assignment/Practical/Lab Marks & Results."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import compute_grade, execute_db, query_all, query_one
from services.auth_service import get_current_user, get_hod_department_id, log_activity, login_required, now_str, roles_required, safe_float, safe_int

academics_bp = Blueprint("academics", __name__, url_prefix="/academics")


@academics_bp.route("")
@login_required
def index():
    user = get_current_user()
    if user["role_name"] == "student":
        return redirect(url_for("academics.results"))
    exams = query_all(
        """SELECT e.*, sem.number AS semester_no, ay.code AS ay_code,
                  (SELECT COUNT(*) FROM internal_marks m WHERE m.examination_id = e.id) AS marks_count
           FROM examinations e
           JOIN semesters sem ON sem.id = e.semester_id
           JOIN academic_years ay ON ay.id = e.academic_year_id
           ORDER BY e.id DESC"""
    )
    subjects = query_all(
        """SELECT sub.*, d.code AS dept_code, sem.number AS semester_no, f.full_name AS faculty_name
           FROM subjects sub
           JOIN departments d ON d.id = sub.department_id
           JOIN semesters sem ON sem.id = sub.semester_id
           LEFT JOIN faculty f ON f.id = sub.faculty_id
           WHERE sub.is_active = 1 ORDER BY d.code, sem.number, sub.code"""
    )
    semesters = query_all("SELECT * FROM semesters ORDER BY number")
    academic_years = query_all("SELECT * FROM academic_years ORDER BY is_current DESC, code DESC")
    return render_template("academics/index.html", exams=exams, subjects=subjects, semesters=semesters, academic_years=academic_years)


@academics_bp.route("/exams/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def add_exam():
    user = get_current_user()
    name = request.form.get("name", "").strip()
    exam_type = request.form.get("exam_type", "Internal").strip()
    sem_id = safe_int(request.form.get("semester_id"))
    ay_id = safe_int(request.form.get("academic_year_id"))
    if not name or not sem_id or not ay_id:
        flash("Examination name, semester, and academic year are required.", "error")
        return redirect(url_for("academics.index"))
    execute_db(
        """INSERT INTO examinations (name, exam_type, semester_id, academic_year_id, start_date, end_date, max_marks, is_published, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)""",
        (name, exam_type, sem_id, ay_id, request.form.get("start_date", ""), request.form.get("end_date", ""), safe_float(request.form.get("max_marks", 100), 100), now_str()),
    )
    log_activity("EXAM_CREATED", "Academics", f"Created exam {name}", user)
    flash(f"Examination '{name}' created.", "success")
    return redirect(url_for("academics.index"))


@academics_bp.route("/marks", methods=["GET", "POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def marks():
    user = get_current_user()
    if request.method == "POST":
        student_id = safe_int(request.form.get("student_id"))
        subject_id = safe_int(request.form.get("subject_id"))
        exam_id = safe_int(request.form.get("examination_id"))
        internal = safe_float(request.form.get("internal_score"), 0, 0, 20)
        assignment = safe_float(request.form.get("assignment_score"), 0, 0, 10)
        practical = safe_float(request.form.get("practical_score"), 0, 0, 10)
        lab_rec = safe_float(request.form.get("lab_record_score"), 0, 0, 10)
        external = safe_float(request.form.get("external_score"), 0, 0, 60)
        max_total = max(1.0, safe_float(request.form.get("max_total"), 100, 1, 200))

        total = round(min(max_total, internal + assignment + practical + lab_rec + external), 1)
        pct = round((total / max_total) * 100, 1)
        grade, status = compute_grade(pct)

        existing = query_one(
            "SELECT id FROM internal_marks WHERE student_id = ? AND subject_id = ? AND examination_id = ?",
            (student_id, subject_id, exam_id),
        )
        if existing:
            execute_db(
                """UPDATE internal_marks SET internal_score=?, assignment_score=?, practical_score=?, lab_record_score=?,
                   external_score=?, total_score=?, max_total=?, percentage=?, grade=?, status=?, entered_by_user_id=?, updated_at=?
                   WHERE id=?""",
                (internal, assignment, practical, lab_rec, external, total, max_total, pct, grade, status, user["id"], now_str(), existing["id"]),
            )
        else:
            execute_db(
                """INSERT INTO internal_marks
                   (student_id, subject_id, examination_id, internal_score, assignment_score, practical_score, lab_record_score, external_score,
                    total_score, max_total, percentage, grade, status, entered_by_user_id, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (student_id, subject_id, exam_id, internal, assignment, practical, lab_rec, external, total, max_total, pct, grade, status, user["id"], now_str()),
            )
        log_activity("MARKS_SAVED", "Academics", f"Saved marks student={student_id} subj={subject_id} exam={exam_id} total={total}/{max_total}", user)
        flash(f"Marks saved & calculated: {total}/{max_total:g} ({pct}% — Grade {grade}).", "success")
        return redirect(url_for("academics.marks", exam_id=exam_id, subject_id=subject_id))

    exam_filter = request.args.get("exam_id", "").strip()
    subj_filter = request.args.get("subject_id", "").strip()
    clauses = []
    params = []
    if user["role_name"] == "hod":
        clauses.append("s.department_id = ?")
        params.append(get_hod_department_id(user) or -1)
    if exam_filter:
        clauses.append("m.examination_id = ?")
        params.append(safe_int(exam_filter))
    if subj_filter:
        clauses.append("m.subject_id = ?")
        params.append(safe_int(subj_filter))
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    records = query_all(
        f"""SELECT m.*, s.roll_no, s.full_name, s.branch, sub.code AS subject_code, sub.name AS subject_name, e.name AS exam_name
            FROM internal_marks m
            JOIN students s ON s.id = m.student_id
            JOIN subjects sub ON sub.id = m.subject_id
            JOIN examinations e ON e.id = m.examination_id
            {where_sql}
            ORDER BY m.updated_at DESC, s.roll_no ASC LIMIT 120""",
        params,
    )
    if user["role_name"] == "hod":
        did = get_hod_department_id(user) or -1
        students = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 AND department_id = ? ORDER BY roll_no", (did,))
        subjects = query_all("SELECT id, code, name FROM subjects WHERE is_active = 1 AND department_id = ? ORDER BY code", (did,))
    else:
        students = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 ORDER BY roll_no")
        subjects = query_all("SELECT id, code, name FROM subjects WHERE is_active = 1 ORDER BY code")
    exams = query_all("SELECT id, name, exam_type FROM examinations ORDER BY id DESC")
    return render_template(
        "academics/marks.html",
        records=records,
        students=students,
        subjects=subjects,
        exams=exams,
        exam_filter=exam_filter,
        subj_filter=subj_filter,
    )


@academics_bp.route("/results")
@login_required
def results():
    user = get_current_user()
    if user["role_name"] == "student":
        st = query_one("SELECT * FROM students WHERE user_id = ?", (user["id"],))
        students_list = []
    elif user["role_name"] == "hod":
        did = get_hod_department_id(user) or -1
        sid = safe_int(request.args.get("student_id"))
        st = query_one("SELECT * FROM students WHERE id = ? AND department_id = ?", (sid, did)) if sid else query_one("SELECT * FROM students WHERE is_active = 1 AND department_id = ? ORDER BY roll_no LIMIT 1", (did,))
        students_list = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 AND department_id = ? ORDER BY roll_no", (did,))
    else:
        sid = safe_int(request.args.get("student_id"))
        st = query_one("SELECT * FROM students WHERE id = ?", (sid,)) if sid else query_one("SELECT * FROM students WHERE is_active = 1 ORDER BY roll_no LIMIT 1")
        students_list = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 ORDER BY roll_no")

    rows = query_all(
        """SELECT m.*, sub.code AS subject_code, sub.name AS subject_name, sub.credits, e.name AS exam_name, e.exam_type
           FROM internal_marks m
           JOIN subjects sub ON sub.id = m.subject_id
           JOIN examinations e ON e.id = m.examination_id
           WHERE m.student_id = ?
           ORDER BY e.id DESC, sub.code ASC""",
        (st["id"],),
    ) if st else []

    by_exam: dict[str, list] = {}
    for r in rows:
        by_exam.setdefault(r["exam_name"], []).append(r)

    exam_summaries = []
    for ename, items in by_exam.items():
        tot = sum(float(i["total_score"] or 0) for i in items)
        max_t = sum(float(i["max_total"] or 0) for i in items)
        pct = round((tot / max_t) * 100, 1) if max_t else 0.0
        grade, status = compute_grade(pct)
        if any(i["status"] == "Fail" for i in items):
            status = "Fail (Backlog)"
        exam_summaries.append({"exam_name": ename, "items": items, "total": round(tot, 1), "max_total": round(max_t, 1), "percentage": pct, "grade": grade, "status": status})

    return render_template("academics/results.html", student=st, students_list=students_list, exam_summaries=exam_summaries)
