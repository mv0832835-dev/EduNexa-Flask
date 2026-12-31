"""Attendance Management Blueprint: Daily/Period/Subject Register, Shortage, History, Audit & Offline Sync."""
from __future__ import annotations

from datetime import date
from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from models.db import query_all, query_one
from services.attendance_service import (
    get_shortage_students,
    get_student_attendance_summary,
    get_student_subject_breakdown,
    get_threshold,
    record_attendance_entry,
)
from services.auth_service import get_current_user, get_hod_department_id, log_activity, login_required, roles_required, safe_int

attendance_bp = Blueprint("attendance", __name__, url_prefix="/attendance")


@attendance_bp.route("")
@login_required
def index():
    user = get_current_user()
    if user["role_name"] == "student":
        return redirect(url_for("attendance.history"))

    dept_filter = request.args.get("department_id", "").strip()
    date_filter = request.args.get("date", "").strip()
    subj_filter = request.args.get("subject_id", "").strip()
    clauses = []
    params = []
    if user["role_name"] == "hod" and user["department_id"]:
        clauses.append("s.department_id = ?")
        params.append(user["department_id"])
    elif dept_filter:
        clauses.append("s.department_id = ?")
        params.append(safe_int(dept_filter))
    if date_filter:
        clauses.append("a.class_date = ?")
        params.append(date_filter)
    if subj_filter:
        clauses.append("a.subject_id = ?")
        params.append(safe_int(subj_filter))

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    records = query_all(
        f"""SELECT a.*, s.roll_no, s.full_name, s.branch, sub.code AS subject_code, sub.name AS subject_name
            FROM attendance a
            JOIN students s ON s.id = a.student_id
            JOIN subjects sub ON sub.id = a.subject_id
            {where_sql}
            ORDER BY a.class_date DESC, a.period_no DESC, a.id DESC
            LIMIT 120""",
        params,
    )
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    subjects = query_all("SELECT * FROM subjects WHERE is_active = 1 ORDER BY code")
    shortage_cnt = len(get_shortage_students(user["department_id"] if user["role_name"] == "hod" else None))
    return render_template(
        "attendance/index.html",
        records=records,
        departments=departments,
        subjects=subjects,
        dept_filter=dept_filter,
        date_filter=date_filter,
        subj_filter=subj_filter,
        shortage_cnt=shortage_cnt,
        threshold=get_threshold(),
    )


@attendance_bp.route("/mark", methods=["GET", "POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def mark():
    user = get_current_user()
    if request.method == "POST":
        subject_id = safe_int(request.form.get("subject_id"))
        class_date = request.form.get("class_date", date.today().isoformat()).strip()
        period_no = max(1, min(7, safe_int(request.form.get("period_no", 1), 1)))
        reason = request.form.get("audit_reason", "").strip()
        fac = query_one("SELECT id FROM faculty WHERE user_id = ?", (user["id"],))
        saved = 0
        for key, val in request.form.items():
            if key.startswith("status_"):
                sid = safe_int(key.replace("status_", ""))
                if sid > 0 and val in ("Present", "Absent", "Late", "Excused"):
                    res = record_attendance_entry(
                        student_id=sid,
                        subject_id=subject_id,
                        class_date=class_date,
                        period_no=period_no,
                        status=val,
                        marked_by_user_id=user["id"],
                        marked_by_name=user["full_name"],
                        faculty_id=fac["id"] if fac else None,
                        source="Manual",
                        verification_status="Verified",
                        audit_reason=reason,
                    )
                    if res["ok"]:
                        saved += 1
        log_activity("ATTENDANCE_MARKED", "Attendance", f"Marked {saved} students for subj={subject_id} {class_date} P{period_no}", user)
        flash(f"Attendance saved for {saved} student(s) (Date: {class_date}, Period {period_no}).", "success")
        return redirect(url_for("attendance.index", date=class_date, subject_id=subject_id))

    selected_dept = request.args.get("department_id", "").strip()
    selected_subj = request.args.get("subject_id", "").strip()
    selected_date = request.args.get("date", date.today().isoformat())
    selected_period = safe_int(request.args.get("period_no", 1), 1)

    departments = query_all("SELECT * FROM departments WHERE id = ?", (get_hod_department_id(user) or -1,)) if user["role_name"] == "hod" else query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    if not selected_dept and departments:
        selected_dept = str(user["department_id"] or departments[0]["id"])
    dept_id_int = get_hod_department_id(user) if user["role_name"] == "hod" else safe_int(selected_dept)
    selected_dept = str(dept_id_int)

    subjects = query_all("SELECT * FROM subjects WHERE is_active = 1 AND department_id = ? ORDER BY code", (dept_id_int,))
    if not selected_subj and subjects:
        selected_subj = str(subjects[0]["id"])
    students = query_all("SELECT * FROM students WHERE is_active = 1 AND department_id = ? ORDER BY roll_no", (dept_id_int,))

    existing_map = {}
    if selected_subj:
        rows = query_all(
            "SELECT student_id, status FROM attendance WHERE subject_id = ? AND class_date = ? AND period_no = ?",
            (safe_int(selected_subj), selected_date, selected_period),
        )
        existing_map = {r["student_id"]: r["status"] for r in rows}

    return render_template(
        "attendance/mark.html",
        departments=departments,
        subjects=subjects,
        students=students,
        existing_map=existing_map,
        selected_dept=selected_dept,
        selected_subj=selected_subj,
        selected_date=selected_date,
        selected_period=selected_period,
    )


@attendance_bp.route("/correct/<int:att_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def correct(att_id: int):
    user = get_current_user()
    row = query_one("SELECT * FROM attendance WHERE id = ?", (att_id,))
    if not row:
        flash("Attendance record not found.", "error")
        return redirect(url_for("attendance.index"))
    new_status = request.form.get("status", row["status"])
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("A correction reason is required for the audit log.", "error")
        return redirect(request.referrer or url_for("attendance.index"))
    record_attendance_entry(
        student_id=row["student_id"],
        subject_id=row["subject_id"],
        class_date=row["class_date"],
        period_no=row["period_no"],
        status=new_status,
        marked_by_user_id=user["id"],
        marked_by_name=user["full_name"],
        faculty_id=row["faculty_id"],
        source="Manual-Correction",
        verification_status="Verified",
        remarks=reason,
        audit_reason=reason,
    )
    log_activity("ATTENDANCE_CORRECTED", "Attendance", f"att_id={att_id} {row['status']}->{new_status}: {reason}", user)
    flash("Attendance corrected and recorded in audit trail.", "success")
    return redirect(request.referrer or url_for("attendance.index"))


@attendance_bp.route("/shortage")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def shortage():
    user = get_current_user()
    dept_scope = user["department_id"] if user["role_name"] == "hod" else (safe_int(request.args.get("department_id")) or None)
    threshold = float(request.args.get("threshold", get_threshold()) or get_threshold())
    rows = get_shortage_students(dept_scope, threshold)
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    return render_template("attendance/shortage.html", rows=rows, threshold=threshold, departments=departments, dept_filter=str(dept_scope or ""))


@attendance_bp.route("/history")
@login_required
def history():
    user = get_current_user()
    if user["role_name"] == "student":
        st = query_one("SELECT * FROM students WHERE user_id = ?", (user["id"],))
        students_list = []
    elif user["role_name"] == "hod":
        did = get_hod_department_id(user) or -1
        sid = safe_int(request.args.get("student_id"))
        st = query_one("SELECT * FROM students WHERE id = ? AND department_id = ?", (sid, did)) if sid else query_one("SELECT * FROM students WHERE department_id = ? ORDER BY roll_no LIMIT 1", (did,))
        students_list = query_all("SELECT id, roll_no, full_name FROM students WHERE is_active = 1 AND department_id = ? ORDER BY roll_no", (did,))
    else:
        sid = safe_int(request.args.get("student_id"))
        st = query_one("SELECT * FROM students WHERE id = ?", (sid,)) if sid else query_one("SELECT * FROM students ORDER BY roll_no LIMIT 1")
        students_list = query_all("SELECT id, roll_no, full_name FROM students WHERE is_active = 1 ORDER BY roll_no")
    summary = get_student_attendance_summary(st["id"]) if st else {"total": 0, "attended": 0, "absent": 0, "late": 0, "percentage": 0}
    breakdown = get_student_subject_breakdown(st["id"]) if st else []
    records = query_all(
        """SELECT a.*, sub.code AS subject_code, sub.name AS subject_name
           FROM attendance a JOIN subjects sub ON sub.id = a.subject_id
           WHERE a.student_id = ? ORDER BY a.class_date DESC, a.period_no DESC LIMIT 100""",
        (st["id"],),
    ) if st else []
    return render_template(
        "attendance/history.html",
        student=st,
        students_list=students_list,
        summary=summary,
        breakdown=breakdown,
        records=records,
        threshold=get_threshold(),
    )


@attendance_bp.route("/audit")
@login_required
@roles_required("super_admin", "college_admin", "hod")
def audit():
    user = get_current_user()
    if user["role_name"] == "hod":
        rows = query_all(
            """SELECT aa.*, s.roll_no, s.full_name, sub.code AS subject_code
               FROM attendance_audit aa
               JOIN students s ON s.id = aa.student_id
               LEFT JOIN subjects sub ON sub.id = aa.subject_id
               WHERE s.department_id = ?
               ORDER BY aa.id DESC LIMIT 150""",
            (get_hod_department_id(user) or -1,),
        )
    else:
        rows = query_all(
            """SELECT aa.*, s.roll_no, s.full_name, sub.code AS subject_code
               FROM attendance_audit aa
               JOIN students s ON s.id = aa.student_id
               LEFT JOIN subjects sub ON sub.id = aa.subject_id
               ORDER BY aa.id DESC LIMIT 150"""
        )
    return render_template("attendance/audit.html", logs=rows)


@attendance_bp.route("/api/offline-sync", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def api_offline_sync():
    """Safely synchronize buffered offline attendance entries without duplicates."""
    user = get_current_user()
    payload = request.get_json(silent=True) or {}
    entries = payload.get("entries", [])
    if not isinstance(entries, list):
        return jsonify({"ok": False, "error": "Invalid payload."}), 400
    fac = query_one("SELECT id FROM faculty WHERE user_id = ?", (user["id"],))
    synced = 0
    duplicates = 0
    failed = 0
    for item in entries[:200]:
        res = record_attendance_entry(
            student_id=safe_int(item.get("student_id")),
            subject_id=safe_int(item.get("subject_id")),
            class_date=str(item.get("class_date", date.today().isoformat())),
            period_no=max(1, min(7, safe_int(item.get("period_no", 1), 1))),
            status=str(item.get("status", "Present")),
            marked_by_user_id=user["id"],
            marked_by_name=user["full_name"],
            faculty_id=fac["id"] if fac else None,
            source="Offline-Sync",
            verification_status="Verified",
            remarks=str(item.get("remarks", "Synced from offline queue")),
            client_sync_id=str(item.get("client_sync_id", "")) or None,
        )
        if res.get("ok"):
            if res.get("action") == "skipped_duplicate":
                duplicates += 1
            else:
                synced += 1
        else:
            failed += 1
    log_activity("OFFLINE_SYNC", "Attendance", f"Synced={synced}, dup={duplicates}, failed={failed}", user)
    return jsonify({"ok": True, "synced": synced, "duplicates": duplicates, "failed": failed})
