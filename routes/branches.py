"""Super Admin Multi-Branch Management & Per-Branch HOD Credentials Blueprint."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import (
    get_current_user,
    hash_password,
    log_activity,
    login_required,
    now_str,
    roles_required,
    user_branch_scope,
    validate_password_strength,
)
from services.payment_service import get_branch_collection_comparison

branches_bp = Blueprint("branches", __name__, url_prefix="/branches")


def _initials(name: str) -> str:
    parts = [p for p in name.strip().split() if p]
    if not parts:
        return "HD"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


@branches_bp.route("")
@login_required
@roles_required("super_admin")
def index():
    branches = get_branch_collection_comparison()
    # Attach full branch metadata (email, phone, address, hod_user_id)
    meta_map = {b["id"]: b for b in query_all("SELECT * FROM branches")}
    for b in branches:
        m = meta_map.get(b["id"], {})
        b["email"] = m.get("email", "")
        b["phone"] = m.get("phone", "")
        b["address"] = m.get("address", "")
        b["hod_user_id"] = m.get("hod_user_id")
    hod_users = query_all(
        """SELECT u.id, u.username, u.full_name, u.email, u.phone, u.is_active, u.last_login,
                  u.branch_id, b.code AS branch_code, b.short_name AS branch_short
           FROM users u
           JOIN roles r ON r.id = u.role_id
           LEFT JOIN branches b ON b.id = u.branch_id
           WHERE r.name = 'hod'
           ORDER BY b.code, u.username"""
    )
    return render_template("branches/index.html", branches=branches, hod_users=hod_users)


@branches_bp.route("/add", methods=["POST"])
@login_required
@roles_required("super_admin")
def add_branch():
    user = get_current_user()
    code = request.form.get("code", "").strip().upper()[:12]
    name = request.form.get("name", "").strip()
    short_name = request.form.get("short_name", code).strip().upper()[:16]
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    address = request.form.get("address", "").strip()
    hod_username = request.form.get("hod_username", "").strip().lower()
    hod_full_name = request.form.get("hod_full_name", "").strip()
    hod_password = request.form.get("hod_password", "").strip()
    if not code or not name:
        flash("Branch code and full name are required.", "error")
        return redirect(url_for("branches.index"))
    if query_one("SELECT id FROM branches WHERE code = ?", (code,)):
        flash(f"Branch code '{code}' already exists.", "error")
        return redirect(url_for("branches.index"))

    now = now_str()
    try:
        # Keep departments synchronized so Students, Faculty, Timetable & Marks work seamlessly
        dept = query_one("SELECT id FROM departments WHERE code = ?", (code,))
        if dept:
            dept_id = dept["id"]
        else:
            dept_id = execute_db(
                """INSERT INTO departments (code, name, short_name, hod_name, email, phone, is_active, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                (code, name, short_name, hod_full_name, email, phone, now),
            )
        bid = execute_db(
            """INSERT INTO branches (code, name, short_name, department_id, email, phone, address, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (code, name, short_name, dept_id, email, phone, address, now, now),
        )
        # Optionally create dedicated HOD login immediately
        if hod_username and hod_full_name and hod_password:
            ok_pw, pw_msg = validate_password_strength(hod_password)
            if not ok_pw:
                flash(f"Branch '{code}' created, but HOD account skipped: {pw_msg}", "warning")
            else:
                hod_role = query_one("SELECT id FROM roles WHERE name = 'hod'")
                h_email = email or f"{hod_username}@edunexa.edu.in"
                huid = execute_db(
                    """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, branch_id, phone, avatar_initials, is_active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                    (hod_username, h_email, hash_password(hod_password), hod_full_name, hod_role["id"], dept_id, bid, phone, _initials(hod_full_name), now, now),
                )
                execute_db("UPDATE branches SET hod_user_id = ? WHERE id = ?", (huid, bid))
        log_activity("BRANCH_CREATED", "Branches", f"Created branch {code} — {name}", user, branch_id=bid, entity_type="branch", entity_id=bid)
        flash(f"Branch '{code} — {name}' created successfully.", "success")
    except Exception as exc:
        flash(f"Could not create branch: {exc}", "error")
    return redirect(url_for("branches.index"))


@branches_bp.route("/<int:branch_id>/edit", methods=["POST"])
@login_required
@roles_required("super_admin")
def edit_branch(branch_id: int):
    user = get_current_user()
    b = query_one("SELECT * FROM branches WHERE id = ?", (branch_id,))
    if not b:
        flash("Branch not found.", "error")
        return redirect(url_for("branches.index"))
    name = request.form.get("name", b["name"]).strip()
    short_name = request.form.get("short_name", b["short_name"]).strip().upper()
    email = request.form.get("email", b["email"]).strip()
    phone = request.form.get("phone", b["phone"]).strip()
    address = request.form.get("address", b["address"]).strip()
    now = now_str()
    execute_db(
        "UPDATE branches SET name=?, short_name=?, email=?, phone=?, address=?, updated_at=? WHERE id=?",
        (name, short_name, email, phone, address, now, branch_id),
    )
    if b.get("department_id"):
        execute_db(
            "UPDATE departments SET name=?, short_name=?, email=?, phone=? WHERE id=?",
            (name, short_name, email, phone, b["department_id"]),
        )
    log_activity("BRANCH_UPDATED", "Branches", f"Updated branch {b['code']}", user, branch_id=branch_id, entity_type="branch", entity_id=branch_id)
    flash(f"Branch {b['code']} updated.", "success")
    return redirect(url_for("branches.index"))


@branches_bp.route("/<int:branch_id>/toggle", methods=["POST"])
@login_required
@roles_required("super_admin")
def toggle_branch(branch_id: int):
    user = get_current_user()
    b = query_one("SELECT * FROM branches WHERE id = ?", (branch_id,))
    if not b:
        flash("Branch not found.", "error")
        return redirect(url_for("branches.index"))
    new_state = 0 if b["is_active"] else 1
    execute_db("UPDATE branches SET is_active=?, updated_at=? WHERE id=?", (new_state, now_str(), branch_id))
    if b.get("department_id"):
        execute_db("UPDATE departments SET is_active=? WHERE id=?", (new_state, b["department_id"]))
    log_activity("BRANCH_STATUS", "Branches", f"Set branch {b['code']} active={new_state}", user, branch_id=branch_id, entity_type="branch", entity_id=branch_id)
    flash(f"Branch '{b['code']}' {'activated' if new_state else 'deactivated'}.", "success")
    return redirect(url_for("branches.index"))


@branches_bp.route("/<int:branch_id>/hod/create", methods=["POST"])
@login_required
@roles_required("super_admin")
def create_hod(branch_id: int):
    user = get_current_user()
    b = query_one("SELECT * FROM branches WHERE id = ?", (branch_id,))
    if not b:
        flash("Branch not found.", "error")
        return redirect(url_for("branches.index"))
    username = request.form.get("username", "").strip().lower()
    full_name = request.form.get("full_name", "").strip()
    email = request.form.get("email", "").strip() or f"{username}@edunexa.edu.in"
    phone = request.form.get("phone", "").strip()
    password = request.form.get("password", "").strip()
    if not username or not full_name or not password:
        flash("Username, full name, and password are required.", "error")
        return redirect(url_for("branches.index"))
    ok_pw, pw_msg = validate_password_strength(password)
    if not ok_pw:
        flash(pw_msg, "error")
        return redirect(url_for("branches.index"))
    try:
        hod_role = query_one("SELECT id FROM roles WHERE name = 'hod'")
        now = now_str()
        huid = execute_db(
            """INSERT INTO users (username, email, password_hash, full_name, role_id, department_id, branch_id, phone, avatar_initials, is_active, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (username, email, hash_password(password), full_name, hod_role["id"], b.get("department_id"), branch_id, phone, _initials(full_name), now, now),
        )
        execute_db("UPDATE branches SET hod_user_id=?, updated_at=? WHERE id=?", (huid, now, branch_id))
        if b.get("department_id"):
            execute_db("UPDATE departments SET hod_name=? WHERE id=?", (full_name, b["department_id"]))
        log_activity("HOD_CREATED", "Branches", f"Created HOD login '{username}' for branch {b['code']}", user, branch_id=branch_id, entity_type="user", entity_id=huid)
        flash(f"HOD account '{username}' created and assigned to {b['code']}.", "success")
    except Exception as exc:
        flash(f"Could not create HOD account (username/email may exist): {exc}", "error")
    return redirect(url_for("branches.index"))


@branches_bp.route("/hod/<int:hod_user_id>/reset-password", methods=["POST"])
@login_required
@roles_required("super_admin")
def reset_hod_password(hod_user_id: int):
    user = get_current_user()
    hod = query_one(
        """SELECT u.*, r.name AS role_name FROM users u JOIN roles r ON r.id = u.role_id WHERE u.id = ?""",
        (hod_user_id,),
    )
    if not hod or hod["role_name"] != "hod":
        flash("HOD account not found.", "error")
        return redirect(url_for("branches.index"))
    new_pw = request.form.get("new_password", "").strip()
    ok_pw, pw_msg = validate_password_strength(new_pw)
    if not ok_pw:
        flash(pw_msg, "error")
        return redirect(url_for("branches.index"))
    execute_db(
        "UPDATE users SET password_hash=?, failed_logins=0, locked_until=NULL, updated_at=? WHERE id=?",
        (hash_password(new_pw), now_str(), hod_user_id),
    )
    log_activity("HOD_PASSWORD_RESET", "Branches", f"Reset password for HOD '{hod['username']}'", user, branch_id=hod.get("branch_id"), entity_type="user", entity_id=hod_user_id)
    flash(f"Password reset successfully for HOD '{hod['username']}'.", "success")
    return redirect(url_for("branches.index"))


@branches_bp.route("/<int:branch_id>/dashboard")
@login_required
def branch_dashboard(branch_id: int):
    user = get_current_user()
    role = user["role_name"]
    if role == "hod":
        scope = user_branch_scope(user)
        if scope != branch_id:
            log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from branch dashboard {branch_id}", user, branch_id=scope)
            flash("Access denied: you may only view your assigned branch dashboard.", "error")
            return redirect(url_for("dashboard.index"))
        return redirect(url_for("dashboard.index"))
    if role not in ("super_admin", "college_admin"):
        flash("Access denied.", "error")
        return redirect(url_for("dashboard.index"))
    return redirect(url_for("dashboard.index", branch_id=branch_id))
