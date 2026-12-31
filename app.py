"""EduNexa — Smart Institution Management System (Flask Entry Point).

Education for Next Generation | AP Polytechnic Edition
"""
from __future__ import annotations

from datetime import timedelta

from flask import Flask, jsonify, redirect, render_template, request, url_for

from config import Config
from models.db import init_db
from routes.academics import academics_bp
from routes.admin import admin_bp
from routes.ai_attendance import ai_bp
from routes.attendance import attendance_bp
from routes.auth import auth_bp
from routes.branches import branches_bp
from routes.dashboard import dashboard_bp
from routes.departments import departments_bp
from routes.faculty import faculty_bp
from routes.fees import fees_bp
from routes.grievances import grievances_bp
from routes.holidays import holidays_bp
from routes.notices import notices_bp
from routes.parent_portal import parent_bp
from routes.payments import payments_bp
from routes.reports import reports_bp
from routes.sbtet import sbtet_bp
from routes.students import students_bp
from routes.timetable import timetable_bp
from services.auth_service import (
    ensure_csrf_token,
    get_current_user,
    get_setting,
    get_unread_notifications,
    verify_csrf_token,
)


def create_app(seed_db: bool = True) -> Flask:
    Config.ensure_dirs()
    app = Flask(__name__)
    app.secret_key = Config.SECRET_KEY
    app.config.update(
        SESSION_COOKIE_HTTPONLY=Config.SESSION_COOKIE_HTTPONLY,
        SESSION_COOKIE_SAMESITE=Config.SESSION_COOKIE_SAMESITE,
        SESSION_COOKIE_SECURE=Config.SESSION_COOKIE_SECURE,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=Config.PERMANENT_SESSION_LIFETIME_HOURS),
        MAX_CONTENT_LENGTH=Config.MAX_CONTENT_LENGTH,
    )

    # Initialize normalized database & seed demo dataset on first launch
    init_db(seed=seed_db)

    # Register modular blueprints
    for bp in (
        auth_bp,
        dashboard_bp,
        branches_bp,
        payments_bp,
        students_bp,
        faculty_bp,
        departments_bp,
        attendance_bp,
        ai_bp,
        academics_bp,
        sbtet_bp,
        timetable_bp,
        fees_bp,
        holidays_bp,
        parent_bp,
        notices_bp,
        grievances_bp,
        reports_bp,
        admin_bp,
    ):
        app.register_blueprint(bp)

    # Global CSRF verification for all state-changing requests
    # Server-to-server payment gateway webhooks authenticate via cryptographic HMAC-SHA256 signatures instead of cookies.
    CSRF_EXEMPT_PATHS = {"/api/payments/webhook", "/api/payments/webhook/razorpay"}

    @app.before_request
    def _csrf_protect():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.path in CSRF_EXEMPT_PATHS:
                return None
            if app.config.get("WTF_CSRF_ENABLED") is False or app.config.get("DISABLE_CSRF_FOR_TESTS"):
                return None
            if not verify_csrf_token():
                if request.path.startswith("/api/") or request.is_json:
                    return jsonify({"ok": False, "error": "Invalid or missing CSRF token."}), 400
                return render_template("errors/403.html", message="Security token expired or missing. Please refresh and try again."), 403
        return None

    # Security response headers
    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return resp

    # Template context processor
    @app.context_processor
    def _inject_globals():
        user = get_current_user()
        unread_count, recent_notifs = (0, [])
        if user:
            unread_count, recent_notifs = get_unread_notifications(user["id"], limit=6)
        return {
            "app_name": Config.APP_NAME,
            "app_tagline": Config.APP_TAGLINE,
            "inst_name": get_setting("institution_name", Config.INSTITUTION_DEFAULT),
            "inst_code": get_setting("institution_code", Config.INSTITUTION_CODE_DEFAULT),
            "current_user": user,
            "csrf_token": ensure_csrf_token(),
            "unread_notif_count": unread_count,
            "header_notifications": recent_notifs,
        }

    # Health endpoint for deployment monitoring
    @app.route("/health")
    def health():
        return jsonify({"ok": True, "app": Config.APP_NAME, "tagline": Config.APP_TAGLINE})

    # Clean error pages
    @app.errorhandler(403)
    def _err_403(e):
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def _err_404(e):
        return render_template("errors/404.html"), 404

    @app.errorhandler(500)
    def _err_500(e):
        return render_template("errors/500.html"), 500

    return app


app = create_app(seed_db=True)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
