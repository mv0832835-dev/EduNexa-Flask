"""QR Code Payment Gateway, Server-Side Webhooks, Transactions & Official Receipts Blueprint."""
from __future__ import annotations

import json

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for

from config import Config
from models.db import query_all, query_one
from services.auth_service import (
    can_access_branch,
    get_current_user,
    log_activity,
    login_required,
    roles_required,
    safe_float,
    safe_int,
    user_branch_scope,
)
from services.payment_service import (
    apply_verified_gateway_outcome,
    generate_qr_png_bytes,
    get_branch_collection_comparison,
    get_gateway_public_status,
    get_payment_metrics,
    initiate_payment,
    server_verify_with_gateway_api,
    verify_generic_webhook_signature,
    verify_razorpay_webhook_signature,
)
from services.report_service import build_csv_bytes, build_excel_bytes, build_pdf_bytes

payments_bp = Blueprint("payments", __name__)


def _user_can_view_payment(user: dict, payment: dict) -> bool:
    if not user or not payment:
        return False
    role = user["role_name"]
    if role in ("super_admin", "college_admin"):
        return True
    if role == "hod":
        return can_access_branch(user, payment.get("branch_id"))
    if role == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        return bool(payment.get("user_id") == user["id"] or (st and payment.get("student_id") == st["id"]))
    if role == "parent":
        link = query_one("SELECT student_id FROM parent_links WHERE user_id = ?", (user["id"],))
        return bool(payment.get("user_id") == user["id"] or (link and payment.get("student_id") == link["student_id"]))
    if role == "faculty":
        return bool(payment.get("user_id") == user["id"])
    return False


def _user_can_pay_fee_head(user: dict, fee_head_id: int) -> tuple[bool, str]:
    fh = query_one(
        "SELECT f.*, s.user_id AS student_user_id, s.branch_id AS st_branch_id FROM fee_heads f JOIN students s ON s.id = f.student_id WHERE f.id = ?",
        (fee_head_id,),
    )
    if not fh:
        return False, "Fee item not found."
    role = user["role_name"]
    if role in ("super_admin", "college_admin"):
        return True, ""
    if role == "hod":
        if can_access_branch(user, fh.get("branch_id") or fh.get("st_branch_id")):
            return True, ""
        return False, "HOD can only manage payments for their assigned branch."
    if role == "student":
        if fh.get("student_user_id") == user["id"]:
            return True, ""
        return False, "Students can only pay their own fees."
    if role == "parent":
        link = query_one("SELECT student_id FROM parent_links WHERE user_id = ?", (user["id"],))
        if link and link["student_id"] == fh["student_id"]:
            return True, ""
        return False, "Parents can only pay their linked ward's fees."
    return False, "Insufficient permissions."


@payments_bp.route("/payments")
@login_required
def index():
    user = get_current_user()
    role = user["role_name"]
    branch_scope = user_branch_scope(user)
    status_filter = request.args.get("status", "").strip().upper()
    branch_filter = safe_int(request.args.get("branch_id"))
    search = request.args.get("q", "").strip()

    # Strict HOD isolation: cannot override branch filter via query string!
    if branch_scope is not None:
        if branch_filter and branch_filter != branch_scope:
            log_activity("BRANCH_ACCESS_DENIED", "Security", f"HOD blocked from viewing payments of branch_id={branch_filter}", user, branch_id=branch_scope)
            flash("Access denied: you can only view your assigned branch's payments.", "error")
            return redirect(url_for("payments.index"))
        effective_branch = branch_scope
    else:
        effective_branch = branch_filter or None

    clauses = []
    params: list = []

    if role == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        clauses.append("(p.user_id = ? OR p.student_id = ?)")
        params.extend([user["id"], st["id"] if st else -1])
    elif role == "parent":
        link = query_one("SELECT student_id FROM parent_links WHERE user_id = ?", (user["id"],))
        clauses.append("(p.user_id = ? OR p.student_id = ?)")
        params.extend([user["id"], link["student_id"] if link else -1])
    elif role == "faculty":
        clauses.append("p.user_id = ?")
        params.append(user["id"])
    elif effective_branch:
        clauses.append("p.branch_id = ?")
        params.append(effective_branch)

    if status_filter in ("SUCCESS", "PENDING", "FAILED"):
        clauses.append("p.status = ?")
        params.append(status_filter)

    if search:
        like = f"%{search}%"
        clauses.append("(p.payment_ref LIKE ? OR p.payer_name LIKE ? OR p.description LIKE ? OR t.utr_number LIKE ? OR t.gateway_payment_id LIKE ?)")
        params.extend([like, like, like, like, like])

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    payments = query_all(
        f"""SELECT p.*, b.code AS branch_code, b.short_name AS branch_short, b.name AS branch_name,
                   s.roll_no, t.txn_ref, t.gateway_payment_id, t.utr_number, t.upi_app, t.verified_via, t.failure_reason,
                   r.id AS receipt_id, r.receipt_no
            FROM payments p
            JOIN branches b ON b.id = p.branch_id
            LEFT JOIN students s ON s.id = p.student_id
            LEFT JOIN transactions t ON t.id = (SELECT t2.id FROM transactions t2 WHERE t2.payment_id = p.id ORDER BY t2.id DESC LIMIT 1)
            LEFT JOIN payment_receipts r ON r.payment_id = p.id
            {where_sql}
            ORDER BY p.id DESC LIMIT 200""",
        params,
    )

    if role in ("super_admin", "college_admin", "hod"):
        metrics = get_payment_metrics(effective_branch)
        branch_comparison = get_branch_collection_comparison() if role in ("super_admin", "college_admin") else []
    else:
        metrics = {
            "total_txns": len(payments),
            "total_collected": round(sum(float(x["amount"]) for x in payments if x["status"] == "SUCCESS"), 2),
            "today_collected": 0.0,
            "success_count": sum(1 for x in payments if x["status"] == "SUCCESS"),
            "pending_count": sum(1 for x in payments if x["status"] == "PENDING"),
            "failed_count": sum(1 for x in payments if x["status"] == "FAILED"),
            "today_count": 0,
        }
        branch_comparison = []

    branches = query_all("SELECT * FROM branches WHERE is_active = 1 ORDER BY code") if role in ("super_admin", "college_admin") else query_all("SELECT * FROM branches WHERE id = ?", (branch_scope or user.get("branch_id") or 0,))
    unpaid_fees = []
    if role == "student":
        st = query_one("SELECT id FROM students WHERE user_id = ?", (user["id"],))
        if st:
            unpaid_fees = query_all("SELECT * FROM fee_heads WHERE student_id = ? AND status != 'Paid' ORDER BY due_date", (st["id"],))
    elif role == "parent":
        link = query_one("SELECT student_id FROM parent_links WHERE user_id = ?", (user["id"],))
        if link:
            unpaid_fees = query_all("SELECT * FROM fee_heads WHERE student_id = ? AND status != 'Paid' ORDER BY due_date", (link["student_id"],))

    return render_template(
        "payments/index.html",
        payments=payments,
        metrics=metrics,
        branches=branches,
        branch_comparison=branch_comparison,
        effective_branch=effective_branch or 0,
        status_filter=status_filter,
        search=search,
        gateway=get_gateway_public_status(),
        unpaid_fees=unpaid_fees,
    )


@payments_bp.route("/payments/api/initiate", methods=["POST"])
@login_required
def api_initiate():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form or {}
    fee_head_id = safe_int(data.get("fee_head_id")) or None
    amount = safe_float(data.get("amount"), 0.0, 0.0, 1000000.0)
    description = str(data.get("description", "")).strip()
    branch_id = safe_int(data.get("branch_id")) or user.get("branch_id") or 0
    idem_key = request.headers.get("Idempotency-Key") or str(data.get("idempotency_key", "")).strip()

    if fee_head_id:
        allowed, err = _user_can_pay_fee_head(user, fee_head_id)
        if not allowed:
            return jsonify({"ok": False, "error": err}), 403
        fh = query_one("SELECT total_amount, paid_amount, title, branch_id FROM fee_heads WHERE id = ?", (fee_head_id,))
        if not fh:
            return jsonify({"ok": False, "error": "Fee head not found."}), 404
        rem = round(max(0.0, float(fh["total_amount"]) - float(fh["paid_amount"])), 2)
        if amount <= 0:
            amount = rem
        description = description or fh["title"]
        branch_id = branch_id or int(fh["branch_id"] or 0)
    else:
        # Custom branch payment initiation (e.g. HOD/Admin or student paying miscellaneous branch fee)
        if user["role_name"] == "hod":
            branch_id = user_branch_scope(user) or 0
        if not branch_id:
            first_br = query_one("SELECT id FROM branches WHERE is_active = 1 ORDER BY code LIMIT 1")
            branch_id = first_br["id"] if first_br else 0
        if not description:
            description = "Campus Fee / Service Payment"

    if amount <= 0:
        return jsonify({"ok": False, "error": "Please enter a valid payment amount greater than ₹0."}), 400

    res = initiate_payment(
        branch_id=branch_id,
        amount=amount,
        description=description,
        user=user,
        fee_head_id=fee_head_id,
        idempotency_key=idem_key or None,
    )
    if not res.get("ok"):
        return jsonify(res), int(res.get("status_code", 400))
    return jsonify(res)


@payments_bp.route("/payments/qr/<payment_ref>.png")
@login_required
def qr_image(payment_ref: str):
    user = get_current_user()
    payment = query_one("SELECT * FROM payments WHERE payment_ref = ?", (payment_ref,))
    if not payment or not _user_can_view_payment(user, payment):
        return Response("Not found", status=404)
    payload = payment.get("qr_payload") or ""
    if not payload:
        gw = get_gateway_public_status()
        payload = f"upi://pay?pa={gw['merchant_vpa'] or 'CONFIGURE-VPA@upi'}&pn={gw['merchant_name']}&tr={payment['payment_ref']}&am={float(payment['amount']):.2f}&cu=INR"
    png = generate_qr_png_bytes(payload)
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-store, max-age=0"})


@payments_bp.route("/payments/api/status/<payment_ref>")
@login_required
def api_status(payment_ref: str):
    user = get_current_user()
    payment = query_one("SELECT * FROM payments WHERE payment_ref = ?", (payment_ref,))
    if not payment:
        return jsonify({"ok": False, "error": "Payment not found."}), 404
    if not _user_can_view_payment(user, payment):
        log_activity("BRANCH_ACCESS_DENIED", "Security", f"Blocked payment status read for {payment_ref}", user, branch_id=user_branch_scope(user))
        return jsonify({"ok": False, "error": "Access denied."}), 403
    from services.payment_service import _format_payment_response
    return jsonify(_format_payment_response(payment))


@payments_bp.route("/payments/api/verify/<payment_ref>", methods=["POST"])
@login_required
def api_verify(payment_ref: str):
    """Server-side gateway verification check (NEVER marks SUCCESS without gateway confirmation)."""
    user = get_current_user()
    payment = query_one("SELECT * FROM payments WHERE payment_ref = ?", (payment_ref,))
    if not payment:
        return jsonify({"ok": False, "error": "Payment not found."}), 404
    if not _user_can_view_payment(user, payment):
        return jsonify({"ok": False, "error": "Access denied."}), 403
    res = server_verify_with_gateway_api(payment_ref)
    if not res.get("ok"):
        return jsonify(res), int(res.get("status_code", 400))
    return jsonify(res)


@payments_bp.route("/api/payments/webhook", methods=["POST"])
def webhook_generic():
    """Server-to-server HMAC-SHA256 verified UPI/Payment Gateway webhook (CSRF-exempt)."""
    raw = request.get_data() or b""
    sig = request.headers.get("X-Payment-Signature", "")
    if not Config.PAYMENT_WEBHOOK_SECRET:
        return jsonify({"ok": False, "error": "PAYMENT_WEBHOOK_SECRET not configured on server."}), 503
    ok, err = verify_generic_webhook_signature(raw, sig)
    if not ok:
        log_activity("WEBHOOK_INVALID_SIG", "Payments", f"Rejected webhook: {err}")
        return jsonify({"ok": False, "error": err}), 401

    payload = json.loads(raw.decode("utf-8") or "{}")
    payment_ref = str(payload.get("payment_ref", "")).strip()
    status = str(payload.get("status", "")).upper().strip()
    gateway_payment_id = str(payload.get("gateway_payment_id", "")).strip()
    amount = payload.get("amount")
    if not payment_ref or status not in ("SUCCESS", "FAILED", "PENDING"):
        return jsonify({"ok": False, "error": "payment_ref and valid status (SUCCESS/FAILED/PENDING) are required."}), 400

    res = apply_verified_gateway_outcome(
        payment_ref=payment_ref,
        new_status=status,
        gateway_payment_id=gateway_payment_id,
        amount_received=float(amount) if amount is not None else None,
        verified_via="webhook",
        signature=sig,
        utr_number=str(payload.get("utr_number", "")).strip(),
        upi_app=str(payload.get("upi_app", "UPI")).strip(),
        failure_reason=str(payload.get("failure_reason", "")).strip(),
        raw_payload=payload,
    )
    return jsonify(res), int(res.get("status_code", 200))


@payments_bp.route("/api/payments/webhook/razorpay", methods=["POST"])
def webhook_razorpay():
    """Official Razorpay Webhook endpoint verified by X-Razorpay-Signature HMAC-SHA256."""
    raw = request.get_data() or b""
    sig = request.headers.get("X-Razorpay-Signature", "")
    if not Config.RAZORPAY_WEBHOOK_SECRET:
        return jsonify({"ok": False, "error": "RAZORPAY_WEBHOOK_SECRET not configured on server."}), 503
    ok, err = verify_razorpay_webhook_signature(raw, sig)
    if not ok:
        log_activity("RAZORPAY_WEBHOOK_INVALID_SIG", "Payments", err)
        return jsonify({"ok": False, "error": err}), 401

    data = json.loads(raw.decode("utf-8") or "{}")
    event = data.get("event", "")
    entity = ((data.get("payload") or {}).get("payment") or {}).get("entity") or {}
    notes = entity.get("notes") or {}
    payment_ref = notes.get("payment_ref", "")
    if not payment_ref and entity.get("order_id"):
        p_row = query_one("SELECT payment_ref FROM payments WHERE gateway_order_id = ?", (entity["order_id"],))
        payment_ref = p_row["payment_ref"] if p_row else ""
    if not payment_ref:
        return jsonify({"ok": True, "ignored": True, "reason": "No matching payment_ref in event"}), 200

    if event in ("payment.captured", "order.paid", "qr_code.credited"):
        new_status = "SUCCESS"
    elif event == "payment.failed":
        new_status = "FAILED"
    else:
        return jsonify({"ok": True, "ignored": True, "event": event}), 200

    res = apply_verified_gateway_outcome(
        payment_ref=payment_ref,
        new_status=new_status,
        gateway_payment_id=str(entity.get("id", "")),
        amount_received=(float(entity.get("amount", 0)) / 100.0) if entity.get("amount") is not None else None,
        verified_via="webhook",
        signature=sig,
        utr_number=((entity.get("acquirer_data") or {}).get("upi_transaction_id", "") or entity.get("id", "")),
        upi_app=str(entity.get("method", "UPI")),
        failure_reason=str(entity.get("error_description", "")),
        raw_payload=data,
    )
    return jsonify(res), int(res.get("status_code", 200))


@payments_bp.route("/payments/receipt/<int:receipt_id>")
@login_required
def receipt_view(receipt_id: int):
    user = get_current_user()
    r = query_one(
        """SELECT r.*, p.payment_ref, p.description, p.payment_method, p.gateway_provider, p.status AS payment_status,
                  p.user_id, p.student_id AS pay_student_id,
                  t.txn_ref, t.gateway_payment_id, t.utr_number, t.upi_app, t.verified_via, t.verified_at,
                  b.code AS branch_code, b.name AS branch_name, b.address AS branch_address,
                  s.roll_no
           FROM payment_receipts r
           JOIN payments p ON p.id = r.payment_id
           JOIN transactions t ON t.id = r.transaction_id
           JOIN branches b ON b.id = r.branch_id
           LEFT JOIN students s ON s.id = r.student_id
           WHERE r.id = ?""",
        (receipt_id,),
    )
    if not r or not _user_can_view_payment(user, r):
        flash("Payment receipt not found or access denied.", "error")
        return redirect(url_for("payments.index"))
    return render_template("payments/receipt.html", receipt=r)


@payments_bp.route("/payments/receipt/<int:receipt_id>.pdf")
@login_required
def receipt_pdf(receipt_id: int):
    user = get_current_user()
    r = query_one(
        """SELECT r.*, p.payment_ref, p.description, p.payment_method, p.gateway_provider, p.status AS payment_status,
                  p.user_id, p.student_id AS pay_student_id,
                  t.txn_ref, t.gateway_payment_id, t.utr_number, t.upi_app, t.verified_via, t.verified_at,
                  b.code AS branch_code, b.name AS branch_name,
                  s.roll_no
           FROM payment_receipts r
           JOIN payments p ON p.id = r.payment_id
           JOIN transactions t ON t.id = r.transaction_id
           JOIN branches b ON b.id = r.branch_id
           LEFT JOIN students s ON s.id = r.student_id
           WHERE r.id = ?""",
        (receipt_id,),
    )
    if not r or not _user_can_view_payment(user, r):
        flash("Payment receipt not found or access denied.", "error")
        return redirect(url_for("payments.index"))
    headers = ["Field", "Verified Payment Details"]
    rows = [
        ["Receipt Number", r["receipt_no"]],
        ["Branch", f"{r['branch_name']} ({r['branch_code']})"],
        ["Issued To", f"{r['issued_to_name']}" + (f" ({r['roll_no']})" if r.get("roll_no") else "")],
        ["Description", r["description"]],
        ["Payment Reference", r["payment_ref"]],
        ["Transaction ID", r["txn_ref"]],
        ["Gateway Payment ID", r["gateway_payment_id"] or "-"],
        ["UTR / Bank Reference", r["utr_number"] or "-"],
        ["Method / App", f"{r['payment_method']} ({r['upi_app'] or 'UPI'})"],
        ["Amount Paid", f"INR {float(r['amount']):,.2f}"],
        ["Status", "SUCCESS (Gateway Verified)" if r["verified_via"] in ("webhook", "server_api") else f"SUCCESS ({r['verified_via']})"],
        ["Verified At", r["verified_at"] or r["issued_at"]],
        ["SHA-256 Verification Hash", r["verification_hash"]],
    ]
    data = build_pdf_bytes(f"Official Payment Receipt — {r['receipt_no']}", headers, rows, subtitle=r["branch_name"], use_landscape=False)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename={r['receipt_no']}.pdf"})


@payments_bp.route("/payments/export.<fmt>")
@login_required
@roles_required("super_admin", "college_admin", "hod")
def export_payments(fmt: str):
    user = get_current_user()
    scope = user_branch_scope(user)
    req_branch = safe_int(request.args.get("branch_id"))
    effective_branch = scope if scope is not None else (req_branch or None)
    status_filter = request.args.get("status", "").strip().upper()
    clauses = []
    params: list = []
    if effective_branch:
        clauses.append("p.branch_id = ?")
        params.append(effective_branch)
    if status_filter in ("SUCCESS", "PENDING", "FAILED"):
        clauses.append("p.status = ?")
        params.append(status_filter)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows_db = query_all(
        f"""SELECT p.payment_ref, b.code AS branch_code, p.payer_name, p.description, p.amount, p.status,
                   p.payment_method, t.gateway_payment_id, t.utr_number, t.verified_via, r.receipt_no, p.created_at, p.paid_at
            FROM payments p
            JOIN branches b ON b.id = p.branch_id
            LEFT JOIN transactions t ON t.id = (SELECT t2.id FROM transactions t2 WHERE t2.payment_id = p.id ORDER BY t2.id DESC LIMIT 1)
            LEFT JOIN payment_receipts r ON r.payment_id = p.id
            {where_sql}
            ORDER BY p.id DESC""",
        params,
    )
    headers = ["Payment Ref", "Branch", "Payer", "Description", "Amount (INR)", "Status", "Method", "Gateway Payment ID", "UTR", "Verified Via", "Receipt No", "Created At", "Paid At"]
    rows = [
        [x["payment_ref"], x["branch_code"], x["payer_name"], x["description"], x["amount"], x["status"], x["payment_method"], x["gateway_payment_id"], x["utr_number"], x["verified_via"], x["receipt_no"], x["created_at"], x["paid_at"]]
        for x in rows_db
    ]
    base = f"edunexa_payments_branch_{effective_branch}" if effective_branch else "edunexa_payments_all_branches"
    title = f"Payment & Transaction Report ({'Branch ID ' + str(effective_branch) if effective_branch else 'All Branches'})"
    log_activity("PAYMENT_REPORT_EXPORTED", "Payments", f"Exported {base}.{fmt}", user, branch_id=effective_branch)
    if fmt == "csv":
        return Response(build_csv_bytes(headers, rows), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename={base}.csv"})
    if fmt in ("xlsx", "excel"):
        return Response(build_excel_bytes(title, headers, rows), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f"attachment; filename={base}.xlsx"})
    return Response(build_pdf_bytes(title, headers, rows), mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename={base}.pdf"})
