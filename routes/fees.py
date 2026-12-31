"""Fee Ledger & Payment Receipts Blueprint (ported from EduNexa-main)."""
from __future__ import annotations

import uuid
from datetime import date

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for

from models.db import execute_db, query_all, query_one
from services.auth_service import (
    can_access_branch,
    get_current_user,
    get_hod_department_id,
    log_activity,
    login_required,
    now_str,
    push_notification,
    roles_required,
    safe_float,
    safe_int,
)
from services.payment_service import get_gateway_public_status, record_offline_payment_ledger
from services.report_service import build_csv_bytes, build_pdf_bytes

fees_bp = Blueprint("fees", __name__, url_prefix="/fees")

CATEGORY_LABELS = {
    "tuition": "College / Tuition Fee",
    "hostel": "Hostel Fee",
    "exam": "Examination Fee (SBTET)",
    "misc": "Miscellaneous / Lab Fee",
}


def _recalc_status(total: float, paid: float, due_date: str) -> str:
    if paid >= total and total > 0:
        return "Paid"
    if paid > 0:
        return "Partial"
    if due_date and due_date < date.today().isoformat():
        return "Overdue"
    return "Pending"


def _allowed_student_for_user(user: dict, student_id: int) -> bool:
    role = user["role_name"]
    if role in ("super_admin", "college_admin"):
        return True
    if role == "hod":
        st = query_one("SELECT branch_id, department_id FROM students WHERE id = ?", (student_id,))
        if not st:
            return False
        if st.get("branch_id"):
            return can_access_branch(user, st["branch_id"])
        return st.get("department_id") == get_hod_department_id(user)
    if role == "faculty":
        st = query_one("SELECT department_id FROM students WHERE id = ?", (student_id,))
        return bool(st and user.get("department_id") and st["department_id"] == user["department_id"])
    if role == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        return bool(st and st["id"] == student_id)
    if role == "parent":
        link = query_one("SELECT student_id FROM parent_links WHERE user_id = ?", (user["id"],))
        return bool(link and link["student_id"] == student_id)
    return False


@fees_bp.route("")
@login_required
def index():
    user = get_current_user()
    role = user["role_name"]
    if role == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        selected_sid = st["id"] if st else 0
        students_list = []
    elif role == "parent":
        link = query_one("SELECT student_id FROM parent_links WHERE user_id = ?", (user["id"],))
        selected_sid = link["student_id"] if link else 0
        students_list = []
    elif role == "hod":
        students_list = query_all(
            "SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 AND department_id = ? ORDER BY roll_no",
            (get_hod_department_id(user) or -1,),
        )
        req_sid = safe_int(request.args.get("student_id"))
        if req_sid and not _allowed_student_for_user(user, req_sid):
            log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from fee ledger of student_id={req_sid}", user)
            flash("Access denied: student belongs to another branch.", "error")
            req_sid = 0
        selected_sid = req_sid or (students_list[0]["id"] if students_list else 0)
    else:
        students_list = query_all("SELECT id, roll_no, full_name, branch FROM students WHERE is_active = 1 ORDER BY roll_no")
        selected_sid = safe_int(request.args.get("student_id")) or (students_list[0]["id"] if students_list else 0)

    active_student = query_one(
        """SELECT s.*, d.name AS department_name, sem.number AS semester_no
           FROM students s JOIN departments d ON d.id = s.department_id JOIN semesters sem ON sem.id = s.semester_id
           WHERE s.id = ?""",
        (selected_sid,),
    ) if selected_sid else None

    fee_rows = query_all(
        "SELECT * FROM fee_heads WHERE student_id = ? ORDER BY CASE status WHEN 'Overdue' THEN 1 WHEN 'Partial' THEN 2 WHEN 'Pending' THEN 3 ELSE 4 END, due_date ASC",
        (selected_sid,),
    ) if selected_sid else []

    payments = query_all(
        """SELECT p.*, f.title AS fee_title, f.category
           FROM fee_payments p JOIN fee_heads f ON f.id = p.fee_id
           WHERE p.student_id = ? ORDER BY p.id DESC""",
        (selected_sid,),
    ) if selected_sid else []

    total_due_all = sum(float(r["total_amount"]) for r in fee_rows)
    total_paid_all = sum(float(r["paid_amount"]) for r in fee_rows)
    balance_all = max(0.0, total_due_all - total_paid_all)

    return render_template(
        "fees/index.html",
        students_list=students_list,
        active_student=active_student,
        fee_rows=fee_rows,
        payments=payments,
        category_labels=CATEGORY_LABELS,
        summary={"total": total_due_all, "paid": total_paid_all, "balance": balance_all},
        gateway=get_gateway_public_status(),
        today=date.today().isoformat(),
    )


@fees_bp.route("/add", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def add_fee_head():
    user = get_current_user()
    student_id = safe_int(request.form.get("student_id"))
    if not _allowed_student_for_user(user, student_id):
        flash("Access denied: cannot add fee head for another branch's student.", "error")
        return redirect(url_for("fees.index"))
    category = request.form.get("category", "exam").strip()
    title = request.form.get("title", "").strip()
    total = safe_float(request.form.get("total_amount"), 0, 1, 500000)
    due_date = request.form.get("due_date", date.today().isoformat()).strip()
    if not student_id or not title or total <= 0 or category not in CATEGORY_LABELS:
        flash("Please fill valid student, category, title, and amount.", "error")
        return redirect(url_for("fees.index", student_id=student_id))

    now = now_str()
    status = _recalc_status(total, 0.0, due_date)
    st = query_one("SELECT user_id, full_name, branch_id FROM students WHERE id = ?", (student_id,))
    execute_db(
        """INSERT INTO fee_heads (student_id, branch_id, category, title, total_amount, paid_amount, due_date, status, is_exam_fee, created_by_user_id, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)""",
        (student_id, st["branch_id"] if st else None, category, title, total, due_date, status, 1 if category == "exam" else 0, user["id"], now, now),
    )
    # Notify linked student & parent
    if st and st.get("user_id"):
        push_notification(st["user_id"], f"New Fee Added: {title[:60]}", f"Amount: ₹{total:,.0f} • Due: {due_date}", "warning", "/fees")
    for pl in query_all("SELECT user_id FROM parent_links WHERE student_id = ?", (student_id,)):
        push_notification(pl["user_id"], f"Fee Alert for {st['full_name'] if st else 'Ward'}", f"{title}: ₹{total:,.0f} due by {due_date}", "warning", "/fees")

    log_activity("FEE_HEAD_ADDED", "Fees", f"Added ₹{total} ({category}) for student_id={student_id}", user, branch_id=st["branch_id"] if st else None)
    flash(f"Fee head '{title}' (₹{total:,.0f}) added and alerts queued.", "success")
    return redirect(url_for("fees.index", student_id=student_id))


@fees_bp.route("/pay/<int:fee_id>", methods=["POST"])
@login_required
@roles_required("super_admin", "college_admin", "hod")
def record_payment(fee_id: int):
    """Offline Cash / Bank Challan counter entry (staff-only). Online UPI QR payments MUST go through gateway verification."""
    user = get_current_user()
    fee = query_one(
        "SELECT f.*, s.full_name AS student_name, s.email AS student_email, s.branch_id AS st_branch_id FROM fee_heads f JOIN students s ON s.id = f.student_id WHERE f.id = ?",
        (fee_id,),
    )
    if not fee or not _allowed_student_for_user(user, fee["student_id"]):
        flash("You do not have permission to record payment for this fee item.", "error")
        return redirect(url_for("fees.index"))

    remaining = max(0.0, float(fee["total_amount"]) - float(fee["paid_amount"]))
    amount = safe_float(request.form.get("amount"), 0, 0.01, remaining if remaining > 0 else 0.01)
    mode = request.form.get("payment_mode", "Cash").strip()
    if mode.upper() in ("UPI", "UPI_QR", "ONLINE PORTAL"):
        flash("Online UPI payments must be completed via the dynamic 'Pay Now (UPI QR)' gateway popup for server-side verification.", "warning")
        return redirect(url_for("fees.index", student_id=fee["student_id"]))
    ref_no = request.form.get("reference_no", "").strip() or f"{mode[:3].upper()}{uuid.uuid4().hex[:8].upper()}"
    if remaining <= 0 or amount <= 0:
        flash("This fee item is already fully paid.", "info")
        return redirect(url_for("fees.index", student_id=fee["student_id"]))

    branch_id = int(fee.get("branch_id") or fee.get("st_branch_id") or 1)
    new_paid = round(float(fee["paid_amount"]) + amount, 2)
    new_status = _recalc_status(float(fee["total_amount"]), new_paid, fee["due_date"])
    receipt_no = f"RCPT-{date.today().year}-{uuid.uuid4().hex[:6].upper()}"
    now = now_str()

    execute_db(
        "UPDATE fee_heads SET paid_amount = ?, status = ?, updated_at = ? WHERE id = ?",
        (new_paid, new_status, now, fee_id),
    )
    fp_id = execute_db(
        """INSERT INTO fee_payments (fee_id, student_id, branch_id, receipt_no, amount, payment_mode, reference_no, paid_at, recorded_by_user_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (fee_id, fee["student_id"], branch_id, receipt_no, amount, mode, ref_no, now, user["id"]),
    )
    record_offline_payment_ledger(
        branch_id=branch_id,
        fee_head_id=fee_id,
        student_id=fee["student_id"],
        payer_name=fee["student_name"],
        payer_email=fee.get("student_email") or "",
        description=fee["title"],
        amount=amount,
        mode=mode,
        reference_no=ref_no,
        receipt_no=receipt_no,
        fee_payment_id=fp_id,
        recorded_by_user=user,
    )
    log_activity("FEE_PAYMENT_OFFLINE", "Fees", f"{receipt_no}: ₹{amount} via {mode} for fee_id={fee_id}", user, branch_id=branch_id)
    flash(f"Offline payment recorded! Receipt No: {receipt_no} (₹{amount:,.2f}).", "success")
    return redirect(url_for("fees.index", student_id=fee["student_id"]))


@fees_bp.route("/receipt/<int:payment_id>.pdf")
@login_required
def receipt_pdf(payment_id: int):
    user = get_current_user()
    p = query_one(
        """SELECT p.*, f.title AS fee_title, f.category, f.total_amount, f.paid_amount, f.status,
                  s.roll_no, s.full_name, s.branch, s.section, sem.number AS semester_no
           FROM fee_payments p
           JOIN fee_heads f ON f.id = p.fee_id
           JOIN students s ON s.id = p.student_id
           JOIN semesters sem ON sem.id = s.semester_id
           WHERE p.id = ?""",
        (payment_id,),
    )
    if not p or not _allowed_student_for_user(user, p["student_id"]):
        flash("Receipt not found or access denied.", "error")
        return redirect(url_for("fees.index"))
    headers = ["Field", "Details"]
    rows = [
        ["Receipt No", p["receipt_no"]],
        ["Date & Time", p["paid_at"]],
        ["Student Name", f"{p['full_name']} ({p['roll_no']})"],
        ["Branch / Semester", f"{p['branch']} — Sem {p['semester_no']} Sec {p['section']}"],
        ["Fee Category", CATEGORY_LABELS.get(p["category"], p["category"])],
        ["Fee Description", p["fee_title"]],
        ["Payment Mode", p["payment_mode"]],
        ["Reference No", p["reference_no"] or "-"],
        ["Amount Paid", f"INR {p['amount']:,.2f}"],
        ["Balance Remaining", f"INR {max(0, float(p['total_amount']) - float(p['paid_amount'])):,.2f}"],
        ["Fee Status", p["status"]],
    ]
    data = build_pdf_bytes(f"Official Fee Receipt — {p['receipt_no']}", headers, rows, subtitle=p["roll_no"], use_landscape=False)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename={p['receipt_no']}.pdf"})


@fees_bp.route("/statement/<int:student_id>.<fmt>")
@login_required
def export_statement(student_id: int, fmt: str):
    user = get_current_user()
    if not _allowed_student_for_user(user, student_id):
        flash("Access denied.", "error")
        return redirect(url_for("fees.index"))
    st = query_one("SELECT roll_no, full_name, branch FROM students WHERE id = ?", (student_id,))
    rows_db = query_all("SELECT * FROM fee_heads WHERE student_id = ? ORDER BY due_date", (student_id,))
    headers = ["Category", "Fee Title", "Total (INR)", "Paid (INR)", "Balance (INR)", "Due Date", "Status"]
    rows = [
        [CATEGORY_LABELS.get(r["category"], r["category"]), r["title"], r["total_amount"], r["paid_amount"], max(0, float(r["total_amount"]) - float(r["paid_amount"])), r["due_date"], r["status"]]
        for r in rows_db
    ]
    base = f"edunexa_fees_{st['roll_no'] if st else student_id}"
    if fmt == "csv":
        return Response(build_csv_bytes(headers, rows), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={base}.csv"})
    data = build_pdf_bytes(f"Fee Statement — {st['full_name'] if st else ''}", headers, rows, subtitle=st["roll_no"] if st else "")
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename={base}.pdf"})
