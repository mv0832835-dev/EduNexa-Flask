"""Dedicated Parent / Guardian Portal Blueprint (ported from EduNexa-main)."""
from __future__ import annotations

from flask import Blueprint, render_template

from models.db import query_all, query_one
from services.attendance_service import get_student_attendance_summary, get_student_subject_breakdown, get_threshold
from services.auth_service import get_current_user, login_required, roles_required

parent_bp = Blueprint("parent_portal", __name__, url_prefix="/parent")


@parent_bp.route("")
@login_required
@roles_required("parent", "super_admin", "college_admin")
def index():
    user = get_current_user()
    link = query_one("SELECT * FROM parent_links WHERE user_id = ?", (user["id"],))
    if link:
        ward_id = link["student_id"]
    else:
        st_first = query_one("SELECT id FROM students ORDER BY id LIMIT 1")
        ward_id = st_first["id"] if st_first else 0

    ward = query_one(
        """SELECT s.*, d.name AS department_name, sem.number AS semester_no, ay.label AS ay_label
           FROM students s
           JOIN departments d ON d.id = s.department_id
           JOIN semesters sem ON sem.id = s.semester_id
           JOIN academic_years ay ON ay.id = s.academic_year_id
           WHERE s.id = ?""",
        (ward_id,),
    ) if ward_id else None

    att_summary = get_student_attendance_summary(ward_id) if ward_id else {"total": 0, "attended": 0, "absent": 0, "late": 0, "percentage": 0}
    breakdown = get_student_subject_breakdown(ward_id) if ward_id else []
    marks = query_all(
        """SELECT m.*, sub.code AS subject_code, sub.name AS subject_name, e.name AS exam_name
           FROM internal_marks m
           JOIN subjects sub ON sub.id = m.subject_id
           JOIN examinations e ON e.id = m.examination_id
           WHERE m.student_id = ?
           ORDER BY e.id DESC, sub.code ASC LIMIT 12""",
        (ward_id,),
    ) if ward_id else []
    fees = query_all("SELECT * FROM fee_heads WHERE student_id = ? ORDER BY due_date ASC", (ward_id,)) if ward_id else []
    fee_balance = sum(max(0.0, float(f["total_amount"]) - float(f["paid_amount"])) for f in fees)
    fee_paid = sum(float(f["paid_amount"]) for f in fees)
    upcoming_holidays = query_all("SELECT * FROM holidays ORDER BY holiday_date ASC LIMIT 4")
    notices = query_all("SELECT * FROM notices WHERE audience_role IN ('all', 'student') ORDER BY is_pinned DESC, id DESC LIMIT 4")

    return render_template(
        "parent/index.html",
        ward=ward,
        relation=link["relation"] if link else "Admin Preview",
        att_summary=att_summary,
        breakdown=breakdown,
        marks=marks,
        fees=fees,
        fee_balance=fee_balance,
        fee_paid=fee_paid,
        upcoming_holidays=upcoming_holidays,
        notices=notices,
        threshold=get_threshold(),
    )
