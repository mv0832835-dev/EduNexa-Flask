"""Authentication Blueprint: Local RBAC Login, Firebase Email/Password Auth, Logout, Password Reset."""
from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from config import Config
from models.db import execute_db, query_one
from services.auth_service import (
    get_current_user,
    hash_password,
    hash_token,
    log_activity,
    login_required,
    now_str,
    validate_password_strength,
    verify_password,
)

auth_bp = Blueprint("auth", __name__)


def _render_login():
    return render_template(
        "auth/login.html",
        demo_hints=Config.ALLOW_DEMO_CREDENTIALS_HINT,
        firebase_config=Config.firebase_web_config(),
    )


def verify_firebase_id_token(id_token: str) -> dict | None:
    """Verify a Firebase Auth ID token via Google Identity Toolkit REST API."""
    if not Config.firebase_enabled() or not id_token:
        return None
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={Config.FIREBASE_API_KEY}"
    body = json.dumps({"idToken": id_token}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        users = data.get("users") or []
        return users[0] if users else None
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None


@auth_bp.route("/", methods=["GET", "POST"])
@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if get_current_user():
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        if not username or not password:
            flash("Please enter both username and password.", "error")
            return _render_login()

        user = query_one(
            """SELECT u.*, r.name AS role_name, r.label AS role_label
               FROM users u JOIN roles r ON r.id = u.role_id
               WHERE LOWER(u.username) = ? OR LOWER(COALESCE(u.email, '')) = ?""",
            (username, username),
        )
        if not user:
            log_activity("LOGIN_FAILED", "Auth", f"Unknown username: {username}")
            flash("Invalid username or password.", "error")
            return _render_login()

        if not user["is_active"]:
            log_activity("LOGIN_BLOCKED", "Auth", f"Deactivated account login attempt: {username}", user)
            flash("Your account has been deactivated. Please contact the College Admin.", "error")
            return _render_login()

        if user.get("locked_until"):
            try:
                lock_dt = datetime.strptime(user["locked_until"], "%Y-%m-%d %H:%M:%S")
                if datetime.now() < lock_dt:
                    mins = max(1, int((lock_dt - datetime.now()).total_seconds() // 60) + 1)
                    flash(f"Account temporarily locked after repeated failures. Try again in {mins} min.", "error")
                    return _render_login()
            except Exception:
                pass

        if not verify_password(user["password_hash"], password):
            fails = int(user.get("failed_logins") or 0) + 1
            locked_until = None
            if fails >= 5:
                locked_until = (datetime.now() + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
            execute_db(
                "UPDATE users SET failed_logins = ?, locked_until = ?, updated_at = ? WHERE id = ?",
                (fails, locked_until, now_str(), user["id"]),
            )
            log_activity("LOGIN_FAILED", "Auth", f"Bad password ({fails}/5) for {username}", user)
            flash("Invalid username or password.", "error")
            return _render_login()

        session.clear()
        session.permanent = True
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session["role"] = user["role_name"]
        session["full_name"] = user["full_name"]
        execute_db(
            "UPDATE users SET failed_logins = 0, locked_until = NULL, last_login = ?, updated_at = ? WHERE id = ?",
            (now_str(), now_str(), user["id"]),
        )
        log_activity("LOGIN_SUCCESS", "Auth", f"Signed in as {user['role_label']}", user)
        flash(f"Welcome back, {user['full_name']}!", "success")
        return redirect(url_for("dashboard.index"))

    return _render_login()


@auth_bp.route("/api/auth/firebase-login", methods=["POST"])
def firebase_login():
    """Exchange a verified Firebase Email/Password ID token for a secure EduNexa RBAC session."""
    if not Config.firebase_enabled():
        return jsonify({"ok": False, "error": "Firebase Auth is not configured yet. Add FIREBASE_* keys to .env."}), 503

    payload = request.get_json(silent=True) or {}
    id_token = str(payload.get("idToken", "")).strip()
    if not id_token:
        return jsonify({"ok": False, "error": "Missing Firebase ID token."}), 400

    fb_user = verify_firebase_id_token(id_token)
    if not fb_user or not fb_user.get("email"):
        log_activity("FIREBASE_LOGIN_FAILED", "Auth", "Invalid or expired Firebase ID token")
        return jsonify({"ok": False, "error": "Firebase token verification failed. Please sign in again."}), 401

    email = str(fb_user["email"]).strip().lower()
    display_name = str(fb_user.get("displayName") or email.split("@")[0]).strip()
    user = query_one(
        """SELECT u.*, r.name AS role_name, r.label AS role_label
           FROM users u JOIN roles r ON r.id = u.role_id
           WHERE LOWER(COALESCE(u.email, '')) = ? OR LOWER(u.username) = ?""",
        (email, email),
    )

    if not user and Config.FIREBASE_AUTO_REGISTER_STUDENTS:
        role_row = query_one("SELECT id FROM roles WHERE name = 'student'")
        if role_row:
            uname = email.split("@")[0].replace(".", "_")[:28]
            if query_one("SELECT id FROM users WHERE LOWER(username) = ?", (uname,)):
                uname = f"{uname}_{secrets.token_hex(2)}"
            initials = "".join([p[0] for p in display_name.split()[:2]]).upper() or "ST"
            now = now_str()
            uid = execute_db(
                """INSERT INTO users (username, email, password_hash, full_name, role_id, avatar_initials, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (uname, email, hash_password(secrets.token_urlsafe(24)), display_name, role_row["id"], initials, now, now),
            )
            user = query_one(
                """SELECT u.*, r.name AS role_name, r.label AS role_label
                   FROM users u JOIN roles r ON r.id = u.role_id WHERE u.id = ?""",
                (uid,),
            )

    if not user:
        log_activity("FIREBASE_LOGIN_UNLINKED", "Auth", f"No EduNexa account linked to Firebase email {email}")
        return jsonify({
            "ok": False,
            "error": f"No EduNexa account is linked to {email}. Ask an Admin to add this email in Users & Roles.",
        }), 403

    if not user["is_active"]:
        log_activity("FIREBASE_LOGIN_BLOCKED", "Auth", f"Deactivated account {email}", user)
        return jsonify({"ok": False, "error": "Your EduNexa account is deactivated. Contact the College Admin."}), 403

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = user["role_name"]
    session["full_name"] = user["full_name"]
    session["auth_provider"] = "firebase"
    execute_db(
        "UPDATE users SET failed_logins = 0, locked_until = NULL, last_login = ?, updated_at = ? WHERE id = ?",
        (now_str(), now_str(), user["id"]),
    )
    log_activity("FIREBASE_LOGIN_SUCCESS", "Auth", f"Signed in via Firebase Email/Password ({email})", user)
    return jsonify({"ok": True, "redirect": url_for("dashboard.index")})


@auth_bp.route("/logout", methods=["GET", "POST"])
def logout():
    user = get_current_user()
    if user:
        log_activity("LOGOUT", "Auth", "User signed out", user)
    session.clear()
    flash("You have been signed out securely.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    demo_reset_link = None
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip().lower()
        user = query_one(
            "SELECT * FROM users WHERE LOWER(username) = ? OR LOWER(COALESCE(email, '')) = ?",
            (identifier, identifier),
        )
        if user and user["is_active"]:
            raw_token = secrets.token_urlsafe(24)
            expires = (datetime.now() + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
            execute_db(
                "UPDATE users SET reset_token_hash = ?, reset_expires_at = ?, updated_at = ? WHERE id = ?",
                (hash_token(raw_token), expires, now_str(), user["id"]),
            )
            log_activity("PASSWORD_RESET_REQUEST", "Auth", f"Reset token issued for {user['username']}", user)
            if Config.ALLOW_DEMO_CREDENTIALS_HINT:
                demo_reset_link = url_for("auth.reset_password", token=raw_token, _external=True)
        flash("If a matching active account exists, a password reset link has been generated (valid for 30 minutes).", "info")
    return render_template("auth/forgot_password.html", demo_reset_link=demo_reset_link)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token: str):
    thash = hash_token(token)
    user = query_one("SELECT * FROM users WHERE reset_token_hash = ?", (thash,))
    if not user or not user.get("reset_expires_at"):
        flash("This password reset link is invalid or has already been used.", "error")
        return redirect(url_for("auth.forgot_password"))
    try:
        if datetime.now() > datetime.strptime(user["reset_expires_at"], "%Y-%m-%d %H:%M:%S"):
            flash("This password reset link has expired. Please request a new one.", "error")
            return redirect(url_for("auth.forgot_password"))
    except Exception:
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        new_pw = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if new_pw != confirm:
            flash("Passwords do not match.", "error")
            return render_template("auth/reset_password.html", token=token)
        ok, msg = validate_password_strength(new_pw)
        if not ok:
            flash(msg, "error")
            return render_template("auth/reset_password.html", token=token)
        execute_db(
            """UPDATE users SET password_hash = ?, reset_token_hash = NULL, reset_expires_at = NULL,
               failed_logins = 0, locked_until = NULL, updated_at = ? WHERE id = ?""",
            (hash_password(new_pw), now_str(), user["id"]),
        )
        log_activity("PASSWORD_RESET_COMPLETE", "Auth", f"Password reset for {user['username']}", user)
        flash("Password updated successfully. You may now sign in.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html", token=token)


@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    user = get_current_user()
    if request.method == "POST":
        current_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        if not verify_password(user["password_hash"], current_pw):
            flash("Current password is incorrect.", "error")
            return render_template("auth/change_password.html")
        if new_pw != confirm:
            flash("New passwords do not match.", "error")
            return render_template("auth/change_password.html")
        ok, msg = validate_password_strength(new_pw)
        if not ok:
            flash(msg, "error")
            return render_template("auth/change_password.html")
        execute_db(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(new_pw), now_str(), user["id"]),
        )
        log_activity("PASSWORD_CHANGED", "Auth", "User changed own password", user)
        flash("Your password has been updated successfully.", "success")
        return redirect(url_for("dashboard.index"))
    return render_template("auth/change_password.html")
