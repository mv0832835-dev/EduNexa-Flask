"""AP SBTET Compliance Reporting Blueprint (configurable templates, no official submission claim)."""
from __future__ import annotations

from flask import Blueprint, render_template, request

from models.db import query_all
from services.attendance_service import get_threshold
from services.auth_service import get_current_user, get_setting, login_required, roles_required, safe_int

sbtet_bp = Blueprint("sbtet", __name__, url_prefix="/sbtet")


@sbtet_bp.route("")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def index():
    user = get_current_user()
    dept_filter = str(user["department_id"] if user["role_name"] == "hod" and user["department_id"] else request.args.get("department_id", "")).strip()
    clauses = ["s.is_active = 1"]
    params = []
    if dept_filter:
        clauses.append("s.department_id = ?")
        params.append(safe_int(dept_filter))
    where_sql = "WHERE " + " AND ".join(clauses)
    threshold = get_threshold()

    student_records = query_all(
        f"""SELECT s.id, s.roll_no, s.full_name, s.branch, s.section, sem.number AS semester_no,
                   COUNT(DISTINCT a.id) AS total_periods,
                   SUM(CASE WHEN a.status IN ('Present','Late','Excused') THEN 1 ELSE 0 END) AS present_periods,
                   (SELECT ROUND(AVG(m.percentage), 1) FROM internal_marks m WHERE m.student_id = s.id) AS avg_marks_pct
            FROM students s
            JOIN semesters sem ON sem.id = s.semester_id
            LEFT JOIN attendance a ON a.student_id = s.id
            {where_sql}
            GROUP BY s.id
            ORDER BY s.roll_no""",
        params,
    )
    for r in student_records:
        tp = int(r["total_periods"] or 0)
        pp = int(r["present_periods"] or 0)
        r["attendance_pct"] = round((pp / tp) * 100, 1) if tp else 0.0
        r["eligibility"] = "Eligible" if (tp == 0 or r["attendance_pct"] >= threshold) else ("Condonation Review" if r["attendance_pct"] >= 65 else "Detained Risk")

    dept_summary = query_all(
        """SELECT d.code, d.name, d.short_name,
                  COUNT(DISTINCT s.id) AS total_students,
                  ROUND(COALESCE((SELECT AVG(m.percentage) FROM internal_marks m JOIN students s2 ON s2.id = m.student_id WHERE s2.department_id = d.id), 0), 1) AS avg_score
           FROM departments d
           LEFT JOIN students s ON s.department_id = d.id AND s.is_active = 1
           WHERE d.is_active = 1
           GROUP BY d.id ORDER BY d.code"""
    )

    subject_perf = query_all(
        """SELECT sub.code, sub.name, d.code AS dept_code,
                  COUNT(m.id) AS entries,
                  ROUND(COALESCE(AVG(m.percentage), 0), 1) AS avg_pct,
                  SUM(CASE WHEN m.status = 'Pass' THEN 1 ELSE 0 END) AS pass_cnt
           FROM subjects sub
           JOIN departments d ON d.id = sub.department_id
           LEFT JOIN internal_marks m ON m.subject_id = sub.id
           WHERE sub.is_active = 1
           GROUP BY sub.id ORDER BY d.code, sub.code"""
    )

    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    return render_template(
        "sbtet/index.html",
        student_records=student_records,
        dept_summary=dept_summary,
        subject_perf=subject_perf,
        departments=departments,
        dept_filter=dept_filter,
        threshold=threshold,
        inst_name=get_setting("institution_name"),
        inst_code=get_setting("institution_code"),
        affiliation_note=get_setting("affiliation_note"),
    )
