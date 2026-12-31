"""Notices & In-App Notification System Blueprint."""
from __future__ import annotations

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from models.db import execute_db, query_all
from services.auth_service import get_current_user, log_activity, login_required, now_str, push_notification, roles_required, safe_int

notices_bp = Blueprint("notices", __name__, url_prefix="/notices")


@notices_bp.route("", methods=["GET", "POST"])
@login_required
def index():
    user = get_current_user()
    if request.method == "POST":
        if user["role_name"] not in ("super_admin", "college_admin", "hod", "faculty"):
            flash("Only staff members can publish notices.", "error")
            return redirect(url_for("notices.index"))
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        category = request.form.get("category", "Announcement").strip()
        priority = request.form.get("priority", "Normal").strip()
        audience_role = request.form.get("audience_role", "all").strip()
        dept_id = safe_int(request.form.get("department_id")) or None
        is_pinned = 1 if request.form.get("is_pinned") == "1" else 0
        if not title or not body:
            flash("Notice title and message body are required.", "error")
            return redirect(url_for("notices.index"))
        execute_db(
            """INSERT INTO notices (title, body, category, priority, audience_role, department_id, is_pinned, valid_until, author_user_id, author_name, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (title, body, category, priority, audience_role, dept_id, is_pinned, request.form.get("valid_until", ""), user["id"], user["full_name"], now_str()),
        )
        # Fan out in-app notifications to matching active users
        target_sql = "SELECT id FROM users WHERE is_active = 1"
        t_params = []
        if audience_role != "all":
            target_sql += " AND role_id = (SELECT id FROM roles WHERE name = ?)"
            t_params.append(audience_role)
        if dept_id:
            target_sql += " AND (department_id = ? OR role_id IN (SELECT id FROM roles WHERE name IN ('super_admin','college_admin')))"
            t_params.append(dept_id)
        for u in query_all(target_sql, t_params):
            if u["id"] != user["id"]:
                push_notification(u["id"], f"{category}: {title[:60]}", body[:140], "info" if priority != "High" else "warning", "/notices")

        log_activity("NOTICE_PUBLISHED", "Notices", f"Published '{title}' ({category}/{audience_role})", user)
        flash("Notice published and audience notified.", "success")
        return redirect(url_for("notices.index"))

    cat_filter = request.args.get("category", "").strip()
    clauses = []
    params = []
    if user["role_name"] == "student":
        clauses.append("n.audience_role IN ('all', 'student')")
        if user["department_id"]:
            clauses.append("(n.department_id IS NULL OR n.department_id = ?)")
            params.append(user["department_id"])
    elif user["role_name"] == "faculty":
        clauses.append("n.audience_role IN ('all', 'faculty')")
    if cat_filter:
        clauses.append("n.category = ?")
        params.append(cat_filter)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    notices = query_all(
        f"""SELECT n.*, d.short_name AS dept_short FROM notices n
            LEFT JOIN departments d ON d.id = n.department_id
            {where_sql}
            ORDER BY n.is_pinned DESC, n.id DESC""",
        params,
    )
    notifications = query_all("SELECT * FROM notifications WHERE user_id = ? ORDER BY is_read ASC, id DESC LIMIT 20", (user["id"],))
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    return render_template("notices/index.html", notices=notices, notifications=notifications, departments=departments, cat_filter=cat_filter)


@notices_bp.route("/edit/<int:notice_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def edit_notice(notice_id: int):
    user = get_current_user()
    n = query_all("SELECT * FROM notices WHERE id = ?", (notice_id,))
    if not n:
        flash("Notice not found.", "error")
        return redirect(url_for("notices.index"))
    item = n[0]
    title = request.form.get("title", item["title"]).strip()
    body = request.form.get("body", item["body"]).strip()
    if not title or not body:
        flash("Title and message body cannot be empty.", "error")
        return redirect(url_for("notices.index"))
    execute_db(
        "UPDATE notices SET title=?, body=?, category=?, priority=?, is_pinned=? WHERE id=?",
        (title, body, request.form.get("category", item["category"]).strip(), request.form.get("priority", item["priority"]).strip(), 1 if request.form.get("is_pinned") == "1" else 0, notice_id),
    )
    log_activity("NOTICE_UPDATED", "Notices", f"Updated notice id={notice_id}", user)
    flash("Notice updated.", "success")
    return redirect(url_for("notices.index"))


@notices_bp.route("/delete/<int:notice_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def delete_notice(notice_id: int):
    execute_db("DELETE FROM notices WHERE id = ?", (notice_id,))
    flash("Notice deleted.", "info")
    return redirect(url_for("notices.index"))


@notices_bp.route("/api/notifications/read-all", methods=["POST"])
@login_required
def read_all_notifications():
    user = get_current_user()
    execute_db("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
    return jsonify({"ok": True})


@notices_bp.route("/api/notifications/<int:notif_id>/read", methods=["POST"])
@login_required
def read_one_notification(notif_id: int):
    user = get_current_user()
    execute_db("UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?", (notif_id, user["id"]))
    return jsonify({"ok": True})
