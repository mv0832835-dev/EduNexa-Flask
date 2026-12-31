"""Grievance & Student Service Request Management Blueprint."""
from __future__ import annotations

import uuid
from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import get_current_user, get_hod_department_id, log_activity, login_required, now_str, push_notification, roles_required, safe_int

grievances_bp = Blueprint("grievances", __name__, url_prefix="/grievances")


@grievances_bp.route("", methods=["GET", "POST"])
@login_required
def index():
    user = get_current_user()
    if request.method == "POST":
        category = request.form.get("category", "Student Complaint").strip()
        subject = request.form.get("subject", "").strip()
        description = request.form.get("description", "").strip()
        priority = request.form.get("priority", "Normal").strip()
        is_anon = 1 if (request.form.get("is_anonymous") == "1" or category == "Anonymous Feedback") else 0
        if not subject or not description:
            flash("Subject and description are required.", "error")
            return redirect(url_for("grievances.index"))

        st = query_one("SELECT id, department_id FROM students WHERE user_id = ?", (user["id"],))
        dept_id = safe_int(request.form.get("department_id")) or (st["department_id"] if st else user.get("department_id"))
        ticket_id = f"GRV-2026-{uuid.uuid4().hex[:6].upper()}"
        now = now_str()
        execute_db(
            """INSERT INTO grievances
               (ticket_id, submitted_by_user_id, student_id, department_id, category, subject, description,
                is_anonymous, priority, status, resolution_notes, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', '', ?, ?)""",
            (
                ticket_id,
                None if is_anon else user["id"],
                None if is_anon else (st["id"] if st else None),
                dept_id,
                category,
                subject,
                description,
                is_anon,
                priority,
                now,
                now,
            ),
        )
        # Notify admins
        for adm in query_all("SELECT id FROM users WHERE is_active = 1 AND role_id IN (SELECT id FROM roles WHERE name IN ('super_admin','college_admin'))"):
            push_notification(adm["id"], f"New Grievance: {ticket_id}", f"{category}: {subject[:90]}", "warning", "/grievances")
        log_activity("GRIEVANCE_SUBMITTED", "Grievances", f"Ticket {ticket_id} ({category}, anon={is_anon})", user if not is_anon else None)
        flash(f"Your request has been logged with Ticket ID: {ticket_id}.", "success")
        return redirect(url_for("grievances.index"))

    status_filter = request.args.get("status", "").strip()
    clauses = []
    params = []
    if user["role_name"] == "student":
        clauses.append("g.submitted_by_user_id = ?")
        params.append(user["id"])
    elif user["role_name"] == "hod" and user["department_id"]:
        clauses.append("(g.department_id = ? OR g.department_id IS NULL)")
        params.append(user["department_id"])
    if status_filter:
        clauses.append("g.status = ?")
        params.append(status_filter)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    rows = query_all(
        f"""SELECT g.*, d.short_name AS dept_short,
                   s.roll_no AS student_roll, s.full_name AS student_name,
                   u_ass.full_name AS assigned_name
            FROM grievances g
            LEFT JOIN departments d ON d.id = g.department_id
            LEFT JOIN students s ON s.id = g.student_id
            LEFT JOIN users u_ass ON u_ass.id = g.assigned_to_user_id
            {where_sql}
            ORDER BY CASE g.status WHEN 'Open' THEN 1 WHEN 'In Progress' THEN 2 ELSE 3 END, g.id DESC""",
        params,
    )
    staff_users = query_all(
        "SELECT id, full_name FROM users WHERE is_active = 1 AND role_id IN (SELECT id FROM roles WHERE name IN ('super_admin','college_admin','hod','faculty')) ORDER BY full_name"
    )
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    counts = {
        "open": sum(1 for r in rows if r["status"] == "Open"),
        "progress": sum(1 for r in rows if r["status"] == "In Progress"),
        "resolved": sum(1 for r in rows if r["status"] == "Resolved"),
    }
    return render_template("grievances/index.html", grievances=rows, staff_users=staff_users, departments=departments, status_filter=status_filter, counts=counts)


@grievances_bp.route("/<int:grievance_id>/update", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def update_grievance(grievance_id: int):
    user = get_current_user()
    g = query_one("SELECT * FROM grievances WHERE id = ?", (grievance_id,))
    if not g:
        flash("Ticket not found.", "error")
        return redirect(url_for("grievances.index"))
    if user["role_name"] == "hod" and g.get("department_id") and g["department_id"] != get_hod_department_id(user):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from updating grievance_id={grievance_id}", user)
        flash("Access denied: grievance belongs to another branch.", "error")
        return redirect(url_for("grievances.index"))
    new_status = request.form.get("status", g["status"])
    assigned = safe_int(request.form.get("assigned_to_user_id")) or g.get("assigned_to_user_id")
    notes = request.form.get("resolution_notes", "").strip()
    now = now_str()
    resolved_at = now if new_status == "Resolved" else g.get("resolved_at")
    execute_db(
        "UPDATE grievances SET status=?, assigned_to_user_id=?, resolution_notes=?, resolved_at=?, updated_at=? WHERE id=?",
        (new_status, assigned, notes, resolved_at, now, grievance_id),
    )
    if g.get("submitted_by_user_id"):
        push_notification(g["submitted_by_user_id"], f"Ticket {g['ticket_id']} Updated", f"Status changed to {new_status}. {notes[:80]}", "success" if new_status == "Resolved" else "info", "/grievances")
    log_activity("GRIEVANCE_UPDATED", "Grievances", f"{g['ticket_id']} -> {new_status}", user)
    flash(f"Ticket {g['ticket_id']} updated to '{new_status}'.", "success")
    return redirect(url_for("grievances.index"))
