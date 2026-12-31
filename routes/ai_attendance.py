"""AI Face Recognition Attendance Blueprint (Consent-based, encrypted templates, manual fallback)."""
from __future__ import annotations

from datetime import date
from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from ai_engine.face_service import (
    delete_student_biometrics,
    enroll_student_faces,
    get_ai_status,
    recognize_faces_from_frame,
)
from models.db import query_all, query_one
from services.attendance_service import record_attendance_entry
from services.auth_service import get_current_user, log_activity, login_required, roles_required, safe_float, safe_int

ai_bp = Blueprint("ai_attendance", __name__, url_prefix="/ai-attendance")


@ai_bp.route("")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def index():
    status = get_ai_status()
    templates = query_all(
        """SELECT ft.id, ft.student_id, ft.sample_count, ft.algorithm, ft.consent_given, ft.consent_by,
                  ft.consent_date, ft.retention_until, ft.is_active,
                  s.roll_no, s.full_name, s.branch, s.section
           FROM face_templates ft
           JOIN students s ON s.id = ft.student_id
           WHERE ft.is_active = 1
           ORDER BY ft.created_at DESC"""
    )
    subjects = query_all("SELECT id, code, name, department_id FROM subjects WHERE is_active = 1 ORDER BY code")
    students = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 ORDER BY roll_no")
    return render_template(
        "ai_attendance/index.html",
        ai_status=status,
        templates=templates,
        subjects=subjects,
        students=students,
        today=date.today().isoformat(),
    )


@ai_bp.route("/enroll", methods=["GET"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def enroll_page():
    students = query_all("SELECT id, roll_no, full_name, branch, section FROM students WHERE is_active = 1 ORDER BY roll_no")
    return render_template("ai_attendance/enroll.html", students=students, ai_status=get_ai_status())


@ai_bp.route("/camera", methods=["GET"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def camera_page():
    subjects = query_all("SELECT id, code, name, department_id FROM subjects WHERE is_active = 1 ORDER BY code")
    students = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 ORDER BY roll_no")
    return render_template(
        "ai_attendance/camera.html",
        subjects=subjects,
        students=students,
        today=date.today().isoformat(),
        ai_status=get_ai_status(),
    )


@ai_bp.route("/api/enroll", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def api_enroll():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    student_id = safe_int(data.get("student_id"))
    consent_given = bool(data.get("consent_given"))
    consent_by = str(data.get("consent_by") or user["full_name"]).strip()
    images = data.get("images", [])
    res = enroll_student_faces(student_id, images, consent_given, consent_by)
    if res["ok"]:
        log_activity("FACE_ENROLLED", "AI-Biometrics", f"Enrolled student_id={student_id}, samples={res['samples_saved']}, consent_by={consent_by}", user)
        return jsonify(res)
    return jsonify(res), 400


@ai_bp.route("/api/recognize", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def api_recognize():
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    frame = data.get("image", "")
    dept_scope = user["department_id"] if user["role_name"] == "hod" else None
    res = recognize_faces_from_frame(frame, department_id=dept_scope)
    if not res.get("ok"):
        return jsonify(res), 400
    return jsonify(res)


@ai_bp.route("/api/record", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def api_record():
    """Record verified AI recognition or manual fallback attendance with duplicate protection."""
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    student_id = safe_int(data.get("student_id"))
    subject_id = safe_int(data.get("subject_id"))
    class_date = str(data.get("class_date") or date.today().isoformat())
    period_no = max(1, min(7, safe_int(data.get("period_no", 1), 1)))
    status = str(data.get("status", "Present"))
    source = str(data.get("source", "AI-Face"))
    confidence = safe_float(data.get("confidence")) if data.get("confidence") is not None else None
    manually_verified = bool(data.get("manually_verified", False))

    # Enforce safety rule: uncertain AI matches require manual faculty confirmation!
    if source == "AI-Face" and (confidence is None or confidence < 51.0) and not manually_verified:
        return jsonify({"ok": False, "error": "Uncertain face match cannot be auto-marked. Please verify manually first."}), 400

    fac = query_one("SELECT id FROM faculty WHERE user_id = ?", (user["id"],))
    res = record_attendance_entry(
        student_id=student_id,
        subject_id=subject_id,
        class_date=class_date,
        period_no=period_no,
        status=status,
        marked_by_user_id=user["id"],
        marked_by_name=user["full_name"],
        faculty_id=fac["id"] if fac else None,
        source=source,
        confidence_score=confidence,
        verification_status="Manually Verified" if manually_verified else "Verified",
        remarks=f"AI confidence {confidence}%" if confidence is not None else "Manual fallback verification",
        client_sync_id=str(data.get("client_sync_id", "")) or None,
    )
    if res["ok"]:
        log_activity("AI_ATTENDANCE_RECORDED", "AI-Attendance", f"s={student_id} subj={subject_id} P{period_no} src={source} conf={confidence}", user)
    return jsonify(res)


@ai_bp.route("/delete/<int:student_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def delete_biometrics(student_id: int):
    user = get_current_user()
    res = delete_student_biometrics(student_id)
    log_activity("FACE_DELETED", "AI-Biometrics", f"Deleted biometric templates for student_id={student_id} (removed={res['removed']})", user)
    flash("Biometric template permanently deleted and consent revoked.", "success")
    return redirect(url_for("ai_attendance.index"))
