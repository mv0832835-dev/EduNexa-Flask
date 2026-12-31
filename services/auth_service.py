"""Authentication, RBAC, CSRF, Validation, Notifications & Audit Logging Service."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime
from functools import wraps
from typing import Any

from flask import flash, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from models.db import execute_db, query_all, query_one

# Optional Argon2 support; otherwise Werkzeug scrypt (memory-hard KDF) is used.
try:
    from argon2 import PasswordHasher  # type: ignore
    from argon2.exceptions import VerifyMismatchError  # type: ignore

    _ARGON2 = PasswordHasher()
except ImportError:
    _ARGON2 = None
    VerifyMismatchError = Exception


ROLE_HIERARCHY = {
    "super_admin": 6,
    "college_admin": 5,
    "hod": 4,
    "faculty": 3,
    "student": 2,
    "parent": 1,
}

ROLE_LABELS = {
    "super_admin": "Super Admin",
    "college_admin": "College Admin",
    "hod": "HOD",
    "faculty": "Faculty",
    "student": "Student",
    "parent": "Parent / Guardian",
}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hash_password(password: str) -> str:
    if _ARGON2 is not None:
        return _ARGON2.hash(password)
    return generate_password_hash(password, method="scrypt")


def verify_password(stored_hash: str, candidate: str) -> bool:
    if not stored_hash or not candidate:
        return False
    if stored_hash.startswith("$argon2"):
        if _ARGON2 is None:
            return False
        try:
            return _ARGON2.verify(stored_hash, candidate)
        except Exception:
            return False
    return check_password_hash(stored_hash, candidate)


def validate_password_strength(password: str) -> tuple[bool, str]:
    if len(password) < 8:
        return False, "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", password):
        return False, "Password must contain at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return False, "Password must contain at least one lowercase letter."
    if not re.search(r"\d", password):
        return False, "Password must contain at least one number."
    if not re.search(r"[^A-Za-z0-9]", password):
        return False, "Password must contain at least one special character."
    return True, ""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ensure_csrf_token() -> str:
    tok = session.get("_csrf_token")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["_csrf_token"] = tok
    return tok


def verify_csrf_token() -> bool:
    expected = session.get("_csrf_token")
    if not expected:
        return False
    provided = (
        request.form.get("csrf_token")
        or request.headers.get("X-CSRF-Token")
        or (request.get_json(silent=True) or {}).get("csrf_token")
        if request.is_json
        else request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    )
    if not provided:
        return False
    return hmac.compare_digest(str(expected), str(provided))


def log_activity(
    action: str,
    module: str,
    details: str = "",
    user: dict[str, Any] | None = None,
    branch_id: int | None = None,
    entity_type: str = "",
    entity_id: Any = "",
) -> None:
    try:
        uid = user.get("id") if user else session.get("user_id")
        uname = user.get("username") if user else session.get("username", "system")
        rname = user.get("role_name") if user else session.get("role", "guest")
        bid = branch_id if branch_id is not None else (user.get("branch_id") if user else None)
        ip = request.remote_addr if request else "127.0.0.1"
        ts = now_str()
        execute_db(
            """INSERT INTO activity_logs (user_id, username, role_name, action, module, details, ip_address, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, uname, rname, action, module, details[:500], ip, ts),
        )
        execute_db(
            """INSERT INTO audit_logs (user_id, username, role_name, branch_id, action, module, entity_type, entity_id, details, ip_address, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, uname, rname, bid, action, module, entity_type[:60], str(entity_id)[:60], details[:500], ip, ts),
        )
    except Exception:
        pass


def push_notification(user_id: int, title: str, message: str, notif_type: str = "info", link_url: str = "") -> None:
    try:
        execute_db(
            """INSERT INTO notifications (user_id, title, message, notif_type, link_url, is_read, created_at)
               VALUES (?, ?, ?, ?, ?, 0, ?)""",
            (user_id, title[:120], message[:400], notif_type, link_url, now_str()),
        )
    except Exception:
        pass


def get_setting(key: str, default: str = "") -> str:
    row = query_one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


def set_setting(key: str, value: str, description: str = "") -> None:
    existing = query_one("SELECT key FROM settings WHERE key = ?", (key,))
    if existing:
        execute_db("UPDATE settings SET value = ?, updated_at = ? WHERE key = ?", (str(value), now_str(), key))
    else:
        execute_db(
            "INSERT INTO settings (key, value, description, updated_at) VALUES (?, ?, ?, ?)",
            (key, str(value), description, now_str()),
        )


def get_current_user() -> dict[str, Any] | None:
    uid = session.get("user_id")
    if not uid:
        return None
    user = query_one(
        """SELECT u.*, r.name AS role_name, r.label AS role_label, r.permissions_json,
                  d.name AS department_name, d.code AS department_code, d.short_name AS department_short,
                  b.name AS branch_name, b.code AS branch_code, b.short_name AS branch_short, b.is_active AS branch_active
           FROM users u
           JOIN roles r ON r.id = u.role_id
           LEFT JOIN departments d ON d.id = u.department_id
           LEFT JOIN branches b ON b.id = u.branch_id
           WHERE u.id = ?""",
        (uid,),
    )
    if not user or not user["is_active"]:
        session.clear()
        return None
    return user


def user_branch_scope(user: dict[str, Any]) -> int | None:
    """Return enforced branch_id for HODs, or None for global roles (Super Admin / College Admin)."""
    if user and user.get("role_name") == "hod":
        if user.get("branch_id"):
            return int(user["branch_id"])
        if user.get("department_id"):
            br = query_one("SELECT id FROM branches WHERE department_id = ?", (user["department_id"],))
            return int(br["id"]) if br else -1
        return -1
    return None


def can_access_branch(user: dict[str, Any], branch_id: int | None) -> bool:
    if not user:
        return False
    role = user.get("role_name")
    if role in ("super_admin", "college_admin"):
        return True
    scope = user_branch_scope(user)
    if scope is not None:
        return branch_id is not None and int(branch_id) == scope
    return False


def get_hod_department_id(user: dict[str, Any]) -> int | None:
    if user and user.get("role_name") == "hod":
        if user.get("department_id"):
            return int(user["department_id"])
        if user.get("branch_id"):
            br = query_one("SELECT department_id FROM branches WHERE id = ?", (user["branch_id"],))
            return int(br["department_id"]) if br and br.get("department_id") else -1
        return -1
    return None


def get_unread_notifications(user_id: int, limit: int = 8) -> tuple[int, list[dict[str, Any]]]:
    cnt_row = query_one("SELECT COUNT(*) AS cnt FROM notifications WHERE user_id = ? AND is_read = 0", (user_id,))
    rows = query_all(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY is_read ASC, id DESC LIMIT ?",
        (user_id, limit),
    )
    return int(cnt_row["cnt"] if cnt_row else 0), rows


def is_api_request() -> bool:
    return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json" and not request.accept_mimetypes.accept_html


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            if is_api_request():
                return jsonify({"ok": False, "error": "Authentication required."}), 401
            flash("Please sign in to continue.", "warning")
            return redirect(url_for("auth.login"))
        return fn(*args, **kwargs)

    return wrapper


def roles_required(*allowed_roles: str):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = get_current_user()
            if not user:
                if is_api_request():
                    return jsonify({"ok": False, "error": "Authentication required."}), 401
                return redirect(url_for("auth.login"))
            if user["role_name"] not in allowed_roles:
                log_activity("ACCESS_DENIED", "Security", f"Blocked {user['role_name']} from {request.path}", user)
                if is_api_request():
                    return jsonify({"ok": False, "error": "Insufficient permissions."}), 403
                flash("You do not have permission to access that section.", "error")
                return redirect(url_for("dashboard.index"))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name or "file")


def safe_float(val: Any, default: float = 0.0, min_val: float | None = None, max_val: float | None = None) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if min_val is not None:
        num = max(min_val, num)
    if max_val is not None:
        num = min(max_val, num)
    return num


def safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default
