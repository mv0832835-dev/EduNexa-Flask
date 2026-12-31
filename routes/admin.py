"""Admin & System Blueprint: Users/RBAC/Permissions, Backups/Restore, Audit Logs, Global Search & Settings."""
from __future__ import annotations

import json

from flask import Blueprint, flash, redirect, render_template, request, send_file, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import (
    get_current_user,
    get_setting,
    hash_password,
    log_activity,
    login_required,
    now_str,
    roles_required,
    safe_int,
    set_setting,
    user_branch_scope,
    validate_password_strength,
)
from services.backup_service import create_backup, delete_backup, get_backup_file, list_backups, restore_backup
from services.payment_service import get_gateway_public_status

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.route("/users", methods=["GET", "POST"])
@login_required
@roles_required("super_admin")
def users():
    user = get_current_user()
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip()
        role_id = safe_int(request.form.get("role_id"))
        branch_id = safe_int(request.form.get("branch_id")) or None
        dept_id = safe_int(request.form.get("department_id")) or None
        if branch_id and not dept_id:
            br = query_one("SELECT department_id FROM branches WHERE id = ?", (branch_id,))
            dept_id = br["department_id"] if br else None
        elif dept_id and not branch_id:
            br = query_one("SELECT id FROM branches WHERE department_id = ?", (dept_id,))
            branch_id = br["id"] if br else None
        password = request.form.get("password", "").strip()
        if not username or not full_name or not role_id or not password:
            flash("Username, full name, role, and password are required.", "error")
            return redirect(url_for("admin.users"))
        ok_pw, pw_msg = validate_password_strength(password)
        if not ok_pw:
            flash(pw_msg, "error")
            return redirect(url_for("admin.users"))
        try:
            initials = "".join([p[0] for p in full_name.split()[:2]]).upper() or "EN"
            uid = execute_db(
                """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, branch_id, phone, avatar_initials, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (username, email or None, hash_password(password), full_name, role_id, dept_id, branch_id, request.form.get("phone", "").strip(), initials, now_str(), now_str()),
            )
            log_activity("USER_CREATED", "Admin", f"Created user {username}", user, branch_id=branch_id, entity_type="user", entity_id=uid)
            flash(f"User account '{username}' created.", "success")
        except Exception as exc:
            flash(f"Could not create user: {exc}", "error")
        return redirect(url_for("admin.users"))

    all_users = query_all(
        """SELECT u.*, r.name AS role_name, r.label AS role_label, d.short_name AS dept_short, b.code AS branch_code
           FROM users u
           JOIN roles r ON r.id = u.role_id
           LEFT JOIN departments d ON d.id = u.department_id
           LEFT JOIN branches b ON b.id = u.branch_id
           ORDER BY r.id, u.username"""
    )
    roles = query_all("SELECT * FROM roles ORDER BY id")
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    branches = query_all("SELECT * FROM branches WHERE is_active = 1 ORDER BY code")
    return render_template("admin/users.html", users=all_users, roles=roles, departments=departments, branches=branches)


@admin_bp.route("/users/<int:uid>/edit", methods=["POST"])
@login_required
@roles_required("super_admin")
def edit_user(uid: int):
    me = get_current_user()
    target = query_one("SELECT * FROM users WHERE id = ?", (uid,))
    if not target:
        flash("User not found.", "error")
        return redirect(url_for("admin.users"))
    full_name = request.form.get("full_name", target["full_name"]).strip()
    role_id = safe_int(request.form.get("role_id"), target["role_id"])
    branch_id = safe_int(request.form.get("branch_id")) or None
    dept_id = None
    if branch_id:
        br = query_one("SELECT department_id FROM branches WHERE id = ?", (branch_id,))
        dept_id = br["department_id"] if br else None
    new_pw = request.form.get("new_password", "").strip()
    if new_pw:
        ok_pw, pw_msg = validate_password_strength(new_pw)
        if not ok_pw:
            flash(pw_msg, "error")
            return redirect(url_for("admin.users"))
        execute_db(
            "UPDATE users SET full_name=?, role_id=?, branch_id=?, department_id=?, phone=?, password_hash=?, failed_logins=0, locked_until=NULL, updated_at=? WHERE id=?",
            (full_name, role_id, branch_id, dept_id, request.form.get("phone", target["phone"]).strip(), hash_password(new_pw), now_str(), uid),
        )
    else:
        execute_db(
            "UPDATE users SET full_name=?, role_id=?, branch_id=?, department_id=?, phone=?, updated_at=? WHERE id=?",
            (full_name, role_id, branch_id, dept_id, request.form.get("phone", target["phone"]).strip(), now_str(), uid),
        )
    log_activity("USER_UPDATED", "Admin", f"Updated user {target['username']}" + (" (password reset)" if new_pw else ""), me, branch_id=branch_id, entity_type="user", entity_id=uid)
    flash(f"User '{target['username']}' updated.", "success")
    return redirect(url_for("admin.users"))


@admin_bp.route("/roles/<int:role_id>/permissions", methods=["POST"])
@login_required
@roles_required("super_admin")
def update_role_permissions(role_id: int):
    me = get_current_user()
    role = query_one("SELECT * FROM roles WHERE id = ?", (role_id,))
    if not role:
        flash("Role not found.", "error")
        return redirect(url_for("admin.users"))
    raw_json = request.form.get("permissions_json", "{}").strip()
    try:
        parsed = json.loads(raw_json)
        if not isinstance(parsed, dict):
            raise ValueError("Permissions must be a JSON object.")
        execute_db("UPDATE roles SET permissions_json=?, description=? WHERE id=?", (json.dumps(parsed), request.form.get("description", role["description"]).strip(), role_id))
        log_activity("ROLE_PERMISSIONS_UPDATED", "Admin", f"Updated permissions for role '{role['name']}'", me, entity_type="role", entity_id=role_id)
        flash(f"Permissions updated for role '{role['label']}'.", "success")
    except Exception as exc:
        flash(f"Invalid permissions JSON: {exc}", "error")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/<int:uid>/toggle", methods=["POST"])
@login_required
@roles_required("super_admin")
def toggle_user(uid: int):
    me = get_current_user()
    if uid == me["id"]:
        flash("You cannot deactivate your own active account.", "error")
        return redirect(url_for("admin.users"))
    target = query_one("SELECT * FROM users WHERE id = ?", (uid,))
    if not target:
        flash("User not found.", "error")
        return redirect(url_for("admin.users"))
    new_state = 0 if target["is_active"] else 1
    execute_db("UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?", (new_state, now_str(), uid))
    log_activity("USER_STATUS", "Admin", f"Set {target['username']} active={new_state}", me, branch_id=target.get("branch_id"), entity_type="user", entity_id=uid)
    flash(f"Account '{target['username']}' {'activated' if new_state else 'deactivated'}.", "success")
    return redirect(url_for("admin.users"))


@admin_bp.route("/backups", methods=["GET", "POST"])
@login_required
@roles_required("super_admin")
def backups():
    user = get_current_user()
    if request.method == "POST":
        label = request.form.get("label", "manual").strip()
        res = create_backup(label)
        if res["ok"]:
            log_activity("BACKUP_CREATED", "System", f"Created {res['filename']}", user)
            flash(f"Backup created: {res['filename']} ({res['size_kb']} KB).", "success")
        else:
            flash(res["error"], "error")
        return redirect(url_for("admin.backups"))
    return render_template("admin/backups.html", backups=list_backups())


@admin_bp.route("/backups/download/<filename>")
@login_required
@roles_required("super_admin")
def download_backup(filename: str):
    try:
        path = get_backup_file(filename)
        return send_file(str(path), as_attachment=True, download_name=path.name)
    except Exception:
        flash("Backup file not found.", "error")
        return redirect(url_for("admin.backups"))


@admin_bp.route("/backups/restore/<filename>", methods=["POST"])
@login_required
@roles_required("super_admin")
def restore_db_backup(filename: str):
    user = get_current_user()
    res = restore_backup(filename)
    if res["ok"]:
        log_activity("BACKUP_RESTORED", "System", f"Restored {res['restored']}", user)
        flash(f"Database restored from {res['restored']}. Safety pre-restore backup saved.", "success")
    else:
        flash(res["error"], "error")
    return redirect(url_for("admin.backups"))


@admin_bp.route("/backups/delete/<filename>", methods=["POST"])
@login_required
@roles_required("super_admin")
def remove_backup(filename: str):
    res = delete_backup(filename)
    flash("Backup deleted." if res["ok"] else res["error"], "info" if res["ok"] else "error")
    return redirect(url_for("admin.backups"))


@admin_bp.route("/logs")
@login_required
@roles_required("super_admin", "college_admin", "hod")
def logs():
    user = get_current_user()
    scope = user_branch_scope(user)
    module_filter = request.args.get("module", "").strip()
    clauses = []
    params: list = []
    if scope is not None:
        clauses.append("a.branch_id = ?")
        params.append(scope)
    if module_filter:
        clauses.append("a.module = ?")
        params.append(module_filter)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = query_all(
        f"""SELECT a.*, b.code AS branch_code
            FROM audit_logs a
            LEFT JOIN branches b ON b.id = a.branch_id
            {where_sql}
            ORDER BY a.id DESC LIMIT 250""",
        params,
    )
    modules = [r["module"] for r in query_all("SELECT DISTINCT module FROM audit_logs ORDER BY module")]
    return render_template("admin/logs.html", logs=rows, modules=modules, module_filter=module_filter)


@admin_bp.route("/settings", methods=["GET", "POST"])
@login_required
@roles_required("super_admin")
def settings():
    user = get_current_user()
    if request.method == "POST":
        for key in (
            "institution_name",
            "institution_code",
            "institution_location",
            "affiliation_note",
            "attendance_threshold",
            "biometric_retention_days",
            "upi_merchant_vpa",
            "upi_merchant_name",
            "payment_gateway_mode",
        ):
            if key in request.form:
                set_setting(key, request.form.get(key, "").strip())
        log_activity("SETTINGS_UPDATED", "Admin", "Updated institution & payment gateway settings", user)
        flash("System settings saved.", "success")
        return redirect(url_for("admin.settings"))
    all_settings = query_all("SELECT * FROM settings ORDER BY key")
    return render_template(
        "admin/settings.html",
        settings=all_settings,
        threshold=get_setting("attendance_threshold", "75"),
        gateway=get_gateway_public_status(),
    )


@admin_bp.route("/search")
@login_required
def global_search():
    user = get_current_user()
    scope = user_branch_scope(user)
    q = request.args.get("q", "").strip()
    like = f"%{q}%"
    results = {"students": [], "faculty": [], "subjects": [], "notices": [], "grievances": []}
    if q:
        if user["role_name"] not in ("student", "parent"):
            if scope is not None:
                results["students"] = query_all(
                    "SELECT id, roll_no, full_name, branch, section FROM students WHERE branch_id = ? AND (roll_no LIKE ? OR full_name LIKE ? OR email LIKE ?) LIMIT 10",
                    (scope, like, like, like),
                )
                results["faculty"] = query_all(
                    "SELECT id, faculty_uid, full_name, designation FROM faculty WHERE branch_id = ? AND (faculty_uid LIKE ? OR full_name LIKE ? OR specialization LIKE ?) LIMIT 10",
                    (scope, like, like, like),
                )
                results["grievances"] = query_all(
                    "SELECT id, ticket_id, subject, category, status FROM grievances WHERE department_id = ? AND (ticket_id LIKE ? OR subject LIKE ?) LIMIT 10",
                    (user.get("department_id") or -1, like, like),
                )
            else:
                results["students"] = query_all(
                    "SELECT id, roll_no, full_name, branch, section FROM students WHERE roll_no LIKE ? OR full_name LIKE ? OR email LIKE ? LIMIT 10",
                    (like, like, like),
                )
                results["faculty"] = query_all(
                    "SELECT id, faculty_uid, full_name, designation FROM faculty WHERE faculty_uid LIKE ? OR full_name LIKE ? OR specialization LIKE ? LIMIT 10",
                    (like, like, like),
                )
                results["grievances"] = query_all(
                    "SELECT id, ticket_id, subject, category, status FROM grievances WHERE ticket_id LIKE ? OR subject LIKE ? LIMIT 10",
                    (like, like),
                )
        results["subjects"] = query_all(
            "SELECT id, code, name, subject_type FROM subjects WHERE code LIKE ? OR name LIKE ? LIMIT 10",
            (like, like),
        )
        results["notices"] = query_all(
            "SELECT id, title, category, created_at FROM notices WHERE title LIKE ? OR body LIKE ? LIMIT 10",
            (like, like),
        )
    return render_template("admin/search.html", q=q, results=results)
