"""Role-based Dashboards & Chart Analytics JSON APIs (Multi-Branch & Payment Analytics)."""
from __future__ import annotations

from datetime import datetime

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from models.db import query_all, query_one
from services.attendance_service import (
    get_department_attendance_summary,
    get_monthly_attendance_trend,
    get_shortage_students,
    get_student_attendance_summary,
    get_student_subject_breakdown,
    get_threshold,
    get_today_attendance_metrics,
)
from services.auth_service import (
    get_current_user,
    get_hod_department_id,
    log_activity,
    login_required,
    safe_int,
    user_branch_scope,
)
from services.payment_service import get_branch_collection_comparison, get_payment_metrics

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/dashboard")
@login_required
def index():
    user = get_current_user()
    role = user["role_name"]
    if role == "parent":
        return redirect(url_for("parent_portal.index"))

    threshold = get_threshold()
    today_name = datetime.now().strftime("%A")

    if role == "student":
        student = query_one(
            """SELECT s.*, d.name AS department_name, sem.number AS semester_no, ay.label AS academic_year_label
               FROM students s
               JOIN departments d ON d.id = s.department_id
               JOIN semesters sem ON sem.id = s.semester_id
               JOIN academic_years ay ON ay.id = s.academic_year_id
               WHERE s.user_id = ?""",
            (user["id"],),
        )
        att_summary = get_student_attendance_summary(student["id"]) if student else {"total": 0, "attended": 0, "absent": 0, "late": 0, "percentage": 0}
        subject_att = get_student_subject_breakdown(student["id"]) if student else []
        recent_marks = query_all(
            """SELECT m.*, sub.code AS subject_code, sub.name AS subject_name, e.name AS exam_name
               FROM internal_marks m
               JOIN subjects sub ON sub.id = m.subject_id
               JOIN examinations e ON e.id = m.examination_id
               WHERE m.student_id = ?
               ORDER BY m.updated_at DESC, m.id DESC LIMIT 6""",
            (student["id"],),
        ) if student else []
        avg_score = round(sum(float(m["percentage"] or 0) for m in recent_marks) / len(recent_marks), 1) if recent_marks else 0.0
        today_classes = query_all(
            """SELECT t.*, sub.code AS subject_code, sub.name AS subject_name, f.full_name AS faculty_name
               FROM timetable t
               JOIN subjects sub ON sub.id = t.subject_id
               LEFT JOIN faculty f ON f.id = t.faculty_id
               WHERE t.department_id = ? AND t.semester_id = ? AND t.section = ? AND t.day_of_week = ?
               ORDER BY t.period_no""",
            (student["department_id"], student["semester_id"], student["section"], today_name if today_name != "Sunday" else "Monday"),
        ) if student else []
        notices = query_all(
            """SELECT * FROM notices
               WHERE (audience_role IN ('all', 'student'))
                 AND (department_id IS NULL OR department_id = ?)
               ORDER BY is_pinned DESC, id DESC LIMIT 4""",
            (student["department_id"] if student else -1,),
        )
        my_grievances = query_one(
            "SELECT COUNT(*) AS cnt FROM grievances WHERE submitted_by_user_id = ? AND status != 'Resolved'",
            (user["id"],),
        )
        my_pending_fees = query_one(
            "SELECT COALESCE(SUM(total_amount - paid_amount), 0) AS due FROM fee_heads WHERE student_id = ? AND status != 'Paid'",
            (student["id"] if student else -1,),
        )
        return render_template(
            "dashboard/index.html",
            role=role,
            student=student,
            att_summary=att_summary,
            subject_att=subject_att,
            recent_marks=recent_marks,
            avg_score=avg_score,
            today_classes=today_classes,
            notices=notices,
            open_grievances=int(my_grievances["cnt"] if my_grievances else 0),
            pending_fee_due=round(float(my_pending_fees["due"] or 0), 2) if my_pending_fees else 0.0,
            threshold=threshold,
            today_label="Monday (Preview)" if today_name == "Sunday" else today_name,
        )

    # Resolve branch/department scoping cleanly and securely
    req_branch_id = safe_int(request.args.get("branch_id"))
    hod_branch_scope = user_branch_scope(user)
    selected_branch = None

    if role == "hod":
        if req_branch_id and req_branch_id != hod_branch_scope:
            log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from dashboard branch_id={req_branch_id}", user, branch_id=hod_branch_scope)
            flash("Access denied: you may only access your assigned branch dashboard.", "error")
            return redirect(url_for("dashboard.index"))
        active_branch_id = hod_branch_scope
        dept_scope = get_hod_department_id(user)
        selected_branch = query_one("SELECT * FROM branches WHERE id = ?", (active_branch_id,))
    elif role in ("super_admin", "college_admin") and req_branch_id:
        selected_branch = query_one("SELECT * FROM branches WHERE id = ?", (req_branch_id,))
        active_branch_id = selected_branch["id"] if selected_branch else None
        dept_scope = selected_branch.get("department_id") if selected_branch else None
    else:
        active_branch_id = None
        dept_scope = None

    if dept_scope:
        total_students = int(query_one("SELECT COUNT(*) AS c FROM students WHERE is_active = 1 AND department_id = ?", (dept_scope,))["c"])
        total_faculty = int(query_one("SELECT COUNT(*) AS c FROM faculty WHERE is_active = 1 AND department_id = ?", (dept_scope,))["c"])
        total_depts = 1
        total_classes = int(query_one("SELECT COUNT(*) AS c FROM subjects WHERE is_active = 1 AND department_id = ?", (dept_scope,))["c"])
        pending_grievances = int(query_one("SELECT COUNT(*) AS c FROM grievances WHERE status IN ('Open','In Progress') AND (department_id = ? OR department_id IS NULL)", (dept_scope,))["c"])
        notices = query_all(
            "SELECT * FROM notices WHERE department_id IS NULL OR department_id = ? ORDER BY is_pinned DESC, id DESC LIMIT 5",
            (dept_scope,),
        )
        recent_attendance = query_all(
            """SELECT a.class_date, a.period_no, a.status, a.source, a.confidence_score,
                      s.roll_no, s.full_name, sub.code AS subject_code
               FROM attendance a
               JOIN students s ON s.id = a.student_id
               JOIN subjects sub ON sub.id = a.subject_id
               WHERE s.department_id = ?
               ORDER BY a.id DESC LIMIT 7""",
            (dept_scope,),
        )
        perf_overview = query_all(
            """SELECT d.short_name, d.code, ROUND(AVG(m.percentage), 1) AS avg_pct, COUNT(m.id) AS records
               FROM departments d
               LEFT JOIN students s ON s.department_id = d.id AND s.is_active = 1
               LEFT JOIN internal_marks m ON m.student_id = s.id
               WHERE d.id = ?
               GROUP BY d.id""",
            (dept_scope,),
        )
    else:
        total_students = int(query_one("SELECT COUNT(*) AS c FROM students WHERE is_active = 1")["c"])
        total_faculty = int(query_one("SELECT COUNT(*) AS c FROM faculty WHERE is_active = 1")["c"])
        total_depts = int(query_one("SELECT COUNT(*) AS c FROM departments WHERE is_active = 1")["c"])
        total_classes = int(query_one("SELECT COUNT(*) AS c FROM subjects WHERE is_active = 1")["c"])
        pending_grievances = int(query_one("SELECT COUNT(*) AS c FROM grievances WHERE status IN ('Open','In Progress')")["c"])
        notices = query_all("SELECT * FROM notices ORDER BY is_pinned DESC, id DESC LIMIT 5")
        recent_attendance = query_all(
            """SELECT a.class_date, a.period_no, a.status, a.source, a.confidence_score,
                      s.roll_no, s.full_name, sub.code AS subject_code
               FROM attendance a
               JOIN students s ON s.id = a.student_id
               JOIN subjects sub ON sub.id = a.subject_id
               ORDER BY a.id DESC LIMIT 7"""
        )
        perf_overview = query_all(
            """SELECT d.short_name, d.code, ROUND(AVG(m.percentage), 1) AS avg_pct, COUNT(m.id) AS records
               FROM departments d
               LEFT JOIN students s ON s.department_id = d.id AND s.is_active = 1
               LEFT JOIN internal_marks m ON m.student_id = s.id
               WHERE d.is_active = 1
               GROUP BY d.id
               ORDER BY d.code"""
        )

    # Multi-branch & Payment KPIs
    pay_metrics = get_payment_metrics(active_branch_id)
    total_branches = int(query_one("SELECT COUNT(*) AS c FROM branches WHERE is_active = 1")["c"])
    branch_comparison = get_branch_collection_comparison() if role in ("super_admin", "college_admin") else []
    all_branches = query_all("SELECT id, code, name, short_name FROM branches WHERE is_active = 1 ORDER BY code") if role in ("super_admin", "college_admin") else []

    recent_payments = query_all(
        f"""SELECT p.id, p.payment_ref, p.payer_name, p.description, p.amount, p.status, p.created_at,
                   b.code AS branch_code, r.id AS receipt_id, r.receipt_no
            FROM payments p
            JOIN branches b ON b.id = p.branch_id
            LEFT JOIN payment_receipts r ON r.payment_id = p.id
            {"WHERE p.branch_id = ?" if active_branch_id else ""}
            ORDER BY p.id DESC LIMIT 6""",
        (active_branch_id,) if active_branch_id else (),
    )

    today_metrics = get_today_attendance_metrics(dept_scope)
    shortage_list = get_shortage_students(dept_scope, threshold)

    fac_row = None
    fac_classes = []
    if role == "faculty":
        fac_row = query_one("SELECT * FROM faculty WHERE user_id = ?", (user["id"],))
        if fac_row:
            fac_classes = query_all(
                """SELECT t.*, sub.code AS subject_code, sub.name AS subject_name, d.code AS dept_code
                   FROM timetable t
                   JOIN subjects sub ON sub.id = t.subject_id
                   JOIN departments d ON d.id = t.department_id
                   WHERE t.faculty_id = ? AND t.day_of_week = ?
                   ORDER BY t.period_no""",
                (fac_row["id"], today_name if today_name != "Sunday" else "Monday"),
            )

    return render_template(
        "dashboard/index.html",
        role=role,
        total_students=total_students,
        total_faculty=total_faculty,
        total_depts=total_depts,
        total_branches=total_branches,
        total_classes=total_classes,
        pending_grievances=pending_grievances,
        today_metrics=today_metrics,
        shortage_count=len(shortage_list),
        shortage_preview=shortage_list[:5],
        notices=notices,
        recent_attendance=recent_attendance,
        recent_payments=recent_payments,
        pay_metrics=pay_metrics,
        branch_comparison=branch_comparison,
        all_branches=all_branches,
        selected_branch=selected_branch,
        perf_overview=perf_overview,
        fac_row=fac_row,
        fac_classes=fac_classes,
        threshold=threshold,
        today_label="Monday (Preview)" if today_name == "Sunday" else today_name,
    )


@dashboard_bp.route("/api/analytics/overview")
@login_required
def api_analytics_overview():
    user = get_current_user()
    if user["role_name"] == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        if not st:
            return jsonify({"ok": True, "student_mode": True, "subject_labels": [], "subject_pct": []})
        breakdown = get_student_subject_breakdown(st["id"])
        marks = query_all(
            """SELECT sub.code, ROUND(AVG(m.percentage), 1) AS avg_pct
               FROM internal_marks m JOIN subjects sub ON sub.id = m.subject_id
               WHERE m.student_id = ? GROUP BY sub.id ORDER BY sub.code""",
            (st["id"],),
        )
        return jsonify({
            "ok": True,
            "student_mode": True,
            "subject_labels": [r["code"] for r in breakdown],
            "subject_pct": [r["percentage"] for r in breakdown],
            "marks_labels": [m["code"] for m in marks],
            "marks_pct": [float(m["avg_pct"] or 0) for m in marks],
        })

    hod_branch_scope = user_branch_scope(user)
    req_branch_id = safe_int(request.args.get("branch_id"))
    if user["role_name"] == "hod":
        dept_scope = get_hod_department_id(user)
        branch_scope = hod_branch_scope
    elif user["role_name"] in ("super_admin", "college_admin") and req_branch_id:
        br = query_one("SELECT id, department_id FROM branches WHERE id = ?", (req_branch_id,))
        branch_scope = br["id"] if br else None
        dept_scope = br.get("department_id") if br else None
    else:
        dept_scope = None
        branch_scope = None

    trend = get_monthly_attendance_trend(dept_scope, days=12)

    if user["role_name"] == "hod" and dept_scope:
        dept_att = [d for d in get_department_attendance_summary() if d["id"] == dept_scope]
        dept_perf = query_all(
            """SELECT d.short_name, ROUND(COALESCE(AVG(m.percentage), 0), 1) AS avg_pct
               FROM departments d
               LEFT JOIN students s ON s.department_id = d.id AND s.is_active = 1
               LEFT JOIN internal_marks m ON m.student_id = s.id
               WHERE d.id = ? GROUP BY d.id""",
            (dept_scope,),
        )
        branch_collections = {"labels": [], "collected": []}
    else:
        dept_att = get_department_attendance_summary()
        dept_perf = query_all(
            """SELECT d.short_name, ROUND(COALESCE(AVG(m.percentage), 0), 1) AS avg_pct
               FROM departments d
               LEFT JOIN students s ON s.department_id = d.id AND s.is_active = 1
               LEFT JOIN internal_marks m ON m.student_id = s.id
               WHERE d.is_active = 1
               GROUP BY d.id ORDER BY d.code"""
        )
        bc = get_branch_collection_comparison()
        branch_collections = {
            "labels": [b["code"] for b in bc],
            "collected": [round(float(b["collected"] or 0), 2) for b in bc],
            "today": [round(float(b["today_collected"] or 0), 2) for b in bc],
        }

    pay_kpi = get_payment_metrics(branch_scope)
    return jsonify({
        "ok": True,
        "student_mode": False,
        "trend": trend,
        "dept_att": {
            "labels": [d["short_name"] for d in dept_att],
            "students": [int(d["student_count"] or 0) for d in dept_att],
            "percentages": [
                round((int(d["present_records"] or 0) / int(d["total_records"] or 1)) * 100, 1) if d["total_records"] else 0
                for d in dept_att
            ],
        },
        "dept_perf": {
            "labels": [p["short_name"] for p in dept_perf],
            "avg_pct": [float(p["avg_pct"] or 0) for p in dept_perf],
        },
        "branch_collections": branch_collections,
        "payment_status": {
            "labels": ["Success", "Pending", "Failed"],
            "counts": [pay_kpi["success_count"], pay_kpi["pending_count"], pay_kpi["failed_count"]],
        },
    })
