"""Academic Holidays Calendar Blueprint (ported from EduNexa-main)."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all
from services.auth_service import get_current_user, log_activity, login_required, now_str, roles_required

holidays_bp = Blueprint("holidays", __name__, url_prefix="/holidays")


@holidays_bp.route("", methods=["GET", "POST"])
@login_required
def index():
    user = get_current_user()
    if request.method == "POST":
        if user["role_name"] not in ("super_admin", "college_admin", "hod"):
            flash("Only administrators and HODs can manage holidays.", "error")
            return redirect(url_for("holidays.index"))
        title = request.form.get("title", "").strip()
        hdate = request.form.get("holiday_date", "").strip()
        category = request.form.get("category", "Festival").strip()
        desc = request.form.get("description", "").strip()
        if not title or not hdate:
            flash("Holiday title and date are required.", "error")
            return redirect(url_for("holidays.index"))
        try:
            execute_db(
                "INSERT INTO holidays (title, holiday_date, category, description, created_by_user_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (title, hdate, category, desc, user["id"], now_str()),
            )
            log_activity("HOLIDAY_ADDED", "Holidays", f"{hdate}: {title}", user)
            flash(f"Holiday '{title}' ({hdate}) added to campus calendar.", "success")
        except Exception as exc:
            flash(f"Could not add holiday (date may already exist): {exc}", "error")
        return redirect(url_for("holidays.index"))

    rows = query_all("SELECT * FROM holidays ORDER BY holiday_date ASC")
    return render_template("holidays/index.html", holidays=rows)


@holidays_bp.route("/edit/<int:holiday_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def edit_holiday(holiday_id: int):
    user = get_current_user()
    title = request.form.get("title", "").strip()
    hdate = request.form.get("holiday_date", "").strip()
    if not title or not hdate:
        flash("Holiday title and date are required.", "error")
        return redirect(url_for("holidays.index"))
    try:
        execute_db(
            "UPDATE holidays SET title=?, holiday_date=?, category=?, description=? WHERE id=?",
            (title, hdate, request.form.get("category", "Festival").strip(), request.form.get("description", "").strip(), holiday_id),
        )
        log_activity("HOLIDAY_UPDATED", "Holidays", f"Updated holiday id={holiday_id} ({title})", user)
        flash(f"Holiday '{title}' updated.", "success")
    except Exception as exc:
        flash(f"Could not update holiday: {exc}", "error")
    return redirect(url_for("holidays.index"))


@holidays_bp.route("/delete/<int:holiday_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def delete_holiday(holiday_id: int):
    execute_db("DELETE FROM holidays WHERE id = ?", (holiday_id,))
    flash("Holiday removed from calendar.", "info")
    return redirect(url_for("holidays.index"))
