"""Secure QR Code Payment Gateway Service.

Supports:
1. Razorpay REST API (Orders + Dynamic UPI QR Codes + Server-Side Payment Fetch + HMAC Webhook Verification)
   when RAZORPAY_KEY_ID & RAZORPAY_KEY_SECRET are configured server-side.
2. NPCI-compliant UPI Dynamic QR + Server-Side HMAC-SHA256 Signed Webhook (`upi_webhook` mode)
   when using a bank/aggregator webhook or waiting for gateway setup.

SECURITY INVARIANTS:
- Secret keys are NEVER returned to templates or client JSON.
- Payments are NEVER marked SUCCESS from QR scan or client-side action alone.
- All status updates to SUCCESS require verified server-side gateway API or HMAC webhook signature.
- Atomic SQLite BEGIN IMMEDIATE / Postgres transaction prevents duplicate credits & duplicate receipts.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import qrcode

from config import Config
from models.db import atomic_db, execute_db, is_postgres, query_all, query_one
from services.auth_service import get_setting, log_activity, now_str, push_notification


def _adapt(sql: str) -> str:
    return sql.replace("?", "%s") if is_postgres() else sql


def get_gateway_public_status() -> dict[str, Any]:
    """Safe, non-secret gateway configuration snapshot for UI/Admin diagnostics."""
    provider = Config.active_payment_provider()
    merchant_vpa = (get_setting("upi_merchant_vpa", "") or Config.UPI_MERCHANT_VPA).strip()
    merchant_name = (get_setting("upi_merchant_name", "") or Config.UPI_MERCHANT_NAME or "EduNexa").strip()
    return {
        "provider": provider,
        "razorpay_api_ready": Config.razorpay_enabled(),
        "razorpay_webhook_ready": bool(Config.RAZORPAY_WEBHOOK_SECRET),
        "generic_webhook_ready": bool(Config.PAYMENT_WEBHOOK_SECRET),
        "merchant_vpa_configured": bool(merchant_vpa),
        "merchant_vpa": merchant_vpa,  # Merchant VPA is public (shown inside UPI QR!)
        "merchant_name": merchant_name,
        "qr_expiry_minutes": max(5, min(60, Config.PAYMENT_QR_EXPIRY_MINUTES)),
        "live_verification_ready": Config.razorpay_enabled() or Config.gateway_webhook_enabled(),
    }


def build_upi_deep_links(payment_ref: str, amount: float, description: str, merchant_vpa: str, merchant_name: str) -> dict[str, str]:
    """Build standards-compliant NPCI UPI URI + Google Pay, PhonePe, Paytm deep links."""
    vpa = merchant_vpa.strip() or "CONFIGURE-VPA@upi"
    note = (description or f"EduNexa {payment_ref}")[:50]
    params = {
        "pa": vpa,
        "pn": merchant_name[:40],
        "tr": payment_ref,
        "tn": note,
        "am": f"{float(amount):.2f}",
        "cu": "INR",
    }
    qs = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return {
        "upi": f"upi://pay?{qs}",
        "gpay": f"tez://upi/pay?{qs}",
        "phonepe": f"phonepe://pay?{qs}",
        "paytm": f"paytmmp://pay?{qs}",
    }


def generate_qr_png_bytes(payload: str) -> bytes:
    """Dynamically render a crisp PNG QR code from the unique transaction payload."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0B1F44", back_color="#FFFFFF")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _razorpay_request(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
    """Server-to-server authenticated Razorpay REST API call (secrets never leave backend)."""
    if not Config.razorpay_enabled():
        return False, {"error": "Razorpay API credentials are not configured on the server."}
    url = f"https://api.razorpay.com/v1{path}"
    auth_raw = f"{Config.RAZORPAY_KEY_ID}:{Config.RAZORPAY_KEY_SECRET}".encode("utf-8")
    auth_hdr = "Basic " + base64.b64encode(auth_raw).decode("ascii")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": auth_hdr,
            "Content-Type": "application/json",
            "User-Agent": "EduNexa-Server/2.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return True, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
        except Exception:
            err_body = {"error": str(exc)}
        return False, {"http_status": exc.code, "error": err_body}
    except Exception as exc:
        return False, {"error": str(exc)}


def _compute_receipt_hash(receipt_no: str, payment_ref: str, gateway_payment_id: str, amount: float) -> str:
    seed = f"{receipt_no}|{payment_ref}|{gateway_payment_id}|{amount:.2f}|{Config.SECRET_KEY[:12]}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24].upper()


def _recalc_fee_status(total: float, paid: float, due_date: str) -> str:
    if paid >= total and total > 0:
        return "Paid"
    if paid > 0:
        return "Partial"
    if due_date and due_date < date.today().isoformat():
        return "Overdue"
    return "Pending"


def initiate_payment(
    *,
    branch_id: int,
    amount: float,
    description: str,
    user: dict[str, Any],
    fee_head_id: int | None = None,
    student_id: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Create (or safely reuse) a PENDING payment + dynamic QR transaction with duplicate protection."""
    amount = round(float(amount), 2)
    if amount <= 0:
        return {"ok": False, "error": "Payment amount must be greater than zero.", "status_code": 400}

    # Check existing fee head & enforce exact balance ceiling
    payer_name = user.get("full_name", "EduNexa User")
    payer_email = user.get("email", "")
    if fee_head_id:
        fh = query_one(
            """SELECT f.*, s.full_name AS student_name, s.email AS student_email, s.branch_id AS st_branch_id
               FROM fee_heads f JOIN students s ON s.id = f.student_id WHERE f.id = ?""",
            (fee_head_id,),
        )
        if not fh:
            return {"ok": False, "error": "Fee head not found.", "status_code": 404}
        remaining = round(max(0.0, float(fh["total_amount"]) - float(fh["paid_amount"])), 2)
        if remaining <= 0 or fh["status"] == "Paid":
            return {"ok": False, "error": "This fee head is already fully paid. Duplicate payment blocked.", "status_code": 409}
        if amount > remaining + 0.01:
            return {"ok": False, "error": f"Amount exceeds remaining balance (₹{remaining:,.2f}).", "status_code": 400}
        branch_id = int(fh["branch_id"] or fh["st_branch_id"] or branch_id)
        student_id = int(fh["student_id"])
        payer_name = fh["student_name"]
        payer_email = fh["student_email"] or payer_email
        description = description or fh["title"]

    # Enforce active branch
    branch = query_one("SELECT * FROM branches WHERE id = ?", (branch_id,))
    if not branch or not branch["is_active"]:
        return {"ok": False, "error": "Selected branch is inactive or does not exist.", "status_code": 400}

    # 1. Exact idempotency key lookup (prevents double-click duplicate payment creation!)
    clean_idem = (idempotency_key or "").strip()[:100] or None
    if clean_idem:
        existing_idem = query_one("SELECT * FROM payments WHERE idempotency_key = ?", (clean_idem,))
        if existing_idem:
            return _format_payment_response(existing_idem, reused=True)

    # 2. Reuse active unexpired PENDING payment for the same fee head & amount
    now = now_str()
    if fee_head_id:
        active_pending = query_one(
            """SELECT * FROM payments
               WHERE fee_head_id = ? AND status = 'PENDING' AND ABS(amount - ?) < 0.01
                 AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY id DESC LIMIT 1""",
            (fee_head_id, amount, now),
        )
        if active_pending:
            return _format_payment_response(active_pending, reused=True)

    gw = get_gateway_public_status()
    payment_ref = f"PAY-{date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
    txn_ref = f"TXN-{date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
    idem = clean_idem or f"idem_{payment_ref}"
    expiry_dt = datetime.now() + timedelta(minutes=gw["qr_expiry_minutes"])
    expires_at = expiry_dt.strftime("%Y-%m-%d %H:%M:%S")

    provider = gw["provider"]
    gateway_order_id = f"ord_{uuid.uuid4().hex[:14]}"
    gateway_qr_id = ""
    links = build_upi_deep_links(payment_ref, amount, description, gw["merchant_vpa"], gw["merchant_name"])
    qr_payload = links["upi"]

    # Real Razorpay dynamic order + QR code when server keys are configured
    if provider == "razorpay" and Config.razorpay_enabled():
        amount_paise = int(round(amount * 100))
        ok_ord, ord_res = _razorpay_request(
            "POST",
            "/orders",
            {
                "amount": amount_paise,
                "currency": "INR",
                "receipt": payment_ref,
                "notes": {"branch_id": str(branch_id), "payment_ref": payment_ref, "student_id": str(student_id or "")},
            },
        )
        if ok_ord and ord_res.get("id"):
            gateway_order_id = ord_res["id"]
            # Try creating a Razorpay dynamic UPI QR Code bound to this exact amount & ref
            ok_qr, qr_res = _razorpay_request(
                "POST",
                "/payments/qr_codes",
                {
                    "type": "upi_qr",
                    "name": gw["merchant_name"][:40],
                    "usage": "single_use",
                    "fixed_amount": True,
                    "payment_amount": amount_paise,
                    "description": f"{payment_ref} - {description}"[:120],
                    "close_by": int(expiry_dt.timestamp()),
                    "notes": {"payment_ref": payment_ref, "branch_id": str(branch_id)},
                },
            )
            if ok_qr and qr_res.get("id"):
                gateway_qr_id = qr_res["id"]
                if qr_res.get("image_content"):
                    qr_payload = qr_res["image_content"]
        else:
            return {"ok": False, "error": "Payment gateway order creation failed. Please retry.", "status_code": 502}

    pid = execute_db(
        """INSERT INTO payments
           (payment_ref, branch_id, fee_head_id, student_id, user_id, payer_name, payer_email, description,
            amount, currency, status, payment_method, gateway_provider, gateway_order_id, gateway_qr_id, qr_payload,
            idempotency_key, expires_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'INR', 'PENDING', 'UPI_QR', ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            payment_ref,
            branch_id,
            fee_head_id,
            student_id,
            user.get("id"),
            payer_name,
            payer_email,
            description[:180],
            amount,
            provider,
            gateway_order_id,
            gateway_qr_id or None,
            qr_payload,
            idem,
            expires_at,
            now,
            now,
        ),
    )
    execute_db(
        """INSERT INTO transactions
           (txn_ref, payment_id, branch_id, gateway_provider, gateway_order_id, amount, currency, status, verified_via, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, 'INR', 'PENDING', 'awaiting_gateway', ?, ?)""",
        (txn_ref, pid, branch_id, provider, gateway_order_id, amount, now, now),
    )
    log_activity(
        "PAYMENT_INITIATED",
        "Payments",
        f"{payment_ref} ₹{amount:,.2f} ({provider}) awaiting gateway verification",
        user=user,
        branch_id=branch_id,
        entity_type="payment",
        entity_id=payment_ref,
    )
    payment_row = query_one("SELECT * FROM payments WHERE id = ?", (pid,))
    return _format_payment_response(payment_row, reused=False)


def _format_payment_response(payment: dict[str, Any], reused: bool = False) -> dict[str, Any]:
    gw = get_gateway_public_status()
    txn = query_one("SELECT * FROM transactions WHERE payment_id = ? ORDER BY id DESC LIMIT 1", (payment["id"],))
    receipt = query_one("SELECT * FROM payment_receipts WHERE payment_id = ?", (payment["id"],))
    branch = query_one("SELECT id, code, name, short_name FROM branches WHERE id = ?", (payment["branch_id"],))
    links = build_upi_deep_links(
        payment["payment_ref"],
        float(payment["amount"]),
        payment["description"],
        gw["merchant_vpa"],
        gw["merchant_name"],
    )
    return {
        "ok": True,
        "reused": reused,
        "payment_id": payment["id"],
        "payment_ref": payment["payment_ref"],
        "txn_ref": txn["txn_ref"] if txn else "",
        "gateway_order_id": payment.get("gateway_order_id") or "",
        "gateway_payment_id": (txn.get("gateway_payment_id") if txn else "") or "",
        "utr_number": (txn.get("utr_number") if txn else "") or "",
        "amount": round(float(payment["amount"]), 2),
        "currency": payment.get("currency", "INR"),
        "description": payment.get("description", ""),
        "payer_name": payment.get("payer_name", ""),
        "branch_id": payment["branch_id"],
        "branch_name": branch["name"] if branch else "",
        "branch_code": branch["code"] if branch else "",
        "status": payment["status"],
        "gateway_provider": payment["gateway_provider"],
        "merchant_vpa_configured": gw["merchant_vpa_configured"],
        "merchant_vpa": gw["merchant_vpa"] if gw["merchant_vpa_configured"] else "",
        "live_verification_ready": gw["live_verification_ready"],
        "qr_url": f"/payments/qr/{payment['payment_ref']}.png",
        "upi_links": links,
        "expires_at": payment.get("expires_at") or "",
        "paid_at": payment.get("paid_at") or "",
        "verified_via": txn.get("verified_via") if txn else "",
        "failure_reason": (txn.get("failure_reason") if txn else "") or "",
        "receipt": {
            "id": receipt["id"],
            "receipt_no": receipt["receipt_no"],
            "verification_hash": receipt["verification_hash"],
            "pdf_url": f"/payments/receipt/{receipt['id']}.pdf",
            "view_url": f"/payments/receipt/{receipt['id']}",
        } if receipt else None,
    }


def apply_verified_gateway_outcome(
    *,
    payment_ref: str,
    new_status: str,
    gateway_payment_id: str,
    amount_received: float | None,
    verified_via: str,
    signature: str = "",
    utr_number: str = "",
    upi_app: str = "",
    failure_reason: str = "",
    raw_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically finalize a payment ONLY after cryptographic webhook / server-API verification."""
    new_status = new_status.upper().strip()
    if new_status not in ("SUCCESS", "FAILED", "PENDING"):
        return {"ok": False, "error": "Invalid payment status.", "status_code": 400}

    now = now_str()
    notify_targets: list[tuple[int, str, str, str, str]] = []
    log_info: dict[str, Any] | None = None

    with atomic_db() as conn:
        p = conn.execute(_adapt("SELECT * FROM payments WHERE payment_ref = ?"), (payment_ref,)).fetchone()
        if not p:
            return {"ok": False, "error": f"Unknown payment_ref: {payment_ref}", "status_code": 404}
        payment = dict(p)

        # Duplicate / replay protection 1: Payment already finalized as SUCCESS
        if payment["status"] == "SUCCESS":
            rec = conn.execute(_adapt("SELECT id, receipt_no FROM payment_receipts WHERE payment_id = ?"), (payment["id"],)).fetchone()
            return {
                "ok": True,
                "duplicate_ignored": True,
                "status": "SUCCESS",
                "payment_ref": payment_ref,
                "receipt_no": rec["receipt_no"] if rec else None,
            }

        # Duplicate / replay protection 2: gateway_payment_id already consumed by a different payment
        if gateway_payment_id:
            dup_txn = conn.execute(
                _adapt("SELECT id, payment_id FROM transactions WHERE gateway_payment_id = ?"),
                (gateway_payment_id,),
            ).fetchone()
            if dup_txn and dup_txn["payment_id"] != payment["id"]:
                return {"ok": False, "error": "Duplicate gateway_payment_id rejected.", "status_code": 409}

        # Amount tamper check on SUCCESS
        expected_amount = round(float(payment["amount"]), 2)
        if new_status == "SUCCESS":
            if amount_received is None or abs(round(float(amount_received), 2) - expected_amount) > 0.01:
                conn.execute(
                    _adapt(
                        """UPDATE transactions SET status='FAILED', verified_via=?, failure_reason=?, raw_response_json=?, updated_at=?
                           WHERE payment_id=?"""
                    ),
                    (verified_via, f"Amount mismatch: expected {expected_amount:.2f}, got {amount_received}", json.dumps(raw_payload or {})[:2000], now, payment["id"]),
                )
                conn.execute(_adapt("UPDATE payments SET status='FAILED', updated_at=? WHERE id=?"), (now, payment["id"]))
                return {"ok": False, "error": "Verified amount mismatch. Payment flagged as FAILED.", "status_code": 400}

        # Update or fetch transaction row
        txn_row = conn.execute(
            _adapt("SELECT * FROM transactions WHERE payment_id = ? ORDER BY id DESC LIMIT 1"),
            (payment["id"],),
        ).fetchone()
        raw_json = json.dumps(raw_payload or {})[:2000]
        if txn_row:
            txn_id = txn_row["id"]
            conn.execute(
                _adapt(
                    """UPDATE transactions SET gateway_payment_id=?, gateway_signature=?, utr_number=?, upi_app=?,
                       status=?, verified_via=?, failure_reason=?, raw_response_json=?, verified_at=?, updated_at=?
                       WHERE id=?"""
                ),
                (
                    gateway_payment_id or txn_row["gateway_payment_id"],
                    signature[:255],
                    utr_number[:80] or txn_row["utr_number"],
                    upi_app[:40] or txn_row["upi_app"],
                    new_status,
                    verified_via,
                    failure_reason[:255],
                    raw_json,
                    now if new_status in ("SUCCESS", "FAILED") else None,
                    now,
                    txn_id,
                ),
            )
        else:
            tref = f"TXN-{date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
            cur = conn.execute(
                _adapt(
                    """INSERT INTO transactions
                       (txn_ref, payment_id, branch_id, gateway_provider, gateway_order_id, gateway_payment_id, gateway_signature,
                        utr_number, upi_app, amount, currency, status, verified_via, failure_reason, raw_response_json, verified_at, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?, ?, ?, ?, ?)"""
                ),
                (tref, payment["id"], payment["branch_id"], payment["gateway_provider"], payment.get("gateway_order_id"), gateway_payment_id or None, signature[:255], utr_number[:80], upi_app[:40], expected_amount, new_status, verified_via, failure_reason[:255], raw_json, now if new_status in ("SUCCESS", "FAILED") else None, now, now),
            )
            txn_id = int(getattr(cur, "lastrowid", 0) or 0)

        conn.execute(
            _adapt("UPDATE payments SET status=?, paid_at=?, updated_at=? WHERE id=?"),
            (new_status, now if new_status == "SUCCESS" else payment.get("paid_at"), now, payment["id"]),
        )

        receipt_no = None
        receipt_id = None
        if new_status == "SUCCESS":
            receipt_no = f"RCPT-{date.today().year}-{uuid.uuid4().hex[:6].upper()}"
            fee_payment_id = None
            if payment.get("fee_head_id") and payment.get("student_id"):
                fh = conn.execute(_adapt("SELECT * FROM fee_heads WHERE id = ?"), (payment["fee_head_id"],)).fetchone()
                if fh:
                    new_paid = round(min(float(fh["total_amount"]), float(fh["paid_amount"]) + expected_amount), 2)
                    new_fstatus = _recalc_fee_status(float(fh["total_amount"]), new_paid, fh["due_date"])
                    conn.execute(
                        _adapt("UPDATE fee_heads SET paid_amount=?, status=?, updated_at=? WHERE id=?"),
                        (new_paid, new_fstatus, now, fh["id"]),
                    )
                    cur_fp = conn.execute(
                        _adapt(
                            """INSERT INTO fee_payments (fee_id, student_id, branch_id, receipt_no, amount, payment_mode, reference_no, paid_at, recorded_by_user_id)
                               VALUES (?, ?, ?, ?, ?, 'UPI_QR', ?, ?, ?)"""
                        ),
                        (fh["id"], payment["student_id"], payment["branch_id"], receipt_no, expected_amount, utr_number or gateway_payment_id or payment_ref, now, payment.get("user_id")),
                    )
                    fee_payment_id = int(getattr(cur_fp, "lastrowid", 0) or 0)

            vhash = _compute_receipt_hash(receipt_no, payment_ref, gateway_payment_id or utr_number, expected_amount)
            cur_r = conn.execute(
                _adapt(
                    """INSERT INTO payment_receipts
                       (receipt_no, payment_id, transaction_id, branch_id, student_id, fee_payment_id, amount, currency, issued_to_name, issued_at, verification_hash)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?)"""
                ),
                (receipt_no, payment["id"], txn_id, payment["branch_id"], payment.get("student_id"), fee_payment_id, expected_amount, payment["payer_name"], now, vhash),
            )
            receipt_id = int(getattr(cur_r, "lastrowid", 0) or 0)

            # Notifications
            if payment.get("user_id"):
                notify_targets.append((payment["user_id"], f"Payment Verified: {receipt_no}", f"₹{expected_amount:,.2f} received for {payment['description']}", "success", f"/payments/receipt/{receipt_id}"))
            br = conn.execute(_adapt("SELECT hod_user_id FROM branches WHERE id = ?"), (payment["branch_id"],)).fetchone()
            if br and br["hod_user_id"]:
                notify_targets.append((br["hod_user_id"], f"Branch Payment Received", f"₹{expected_amount:,.2f} from {payment['payer_name']} ({receipt_no})", "success", "/payments"))
            log_info = ("PAYMENT_VERIFIED_SUCCESS", f"{payment_ref} -> SUCCESS via {verified_via} | Receipt {receipt_no} | ₹{expected_amount:,.2f}", payment["branch_id"])
        elif new_status == "FAILED":
            if payment.get("user_id"):
                notify_targets.append((payment["user_id"], f"Payment Failed: {payment_ref}", f"₹{expected_amount:,.2f} failed ({failure_reason or 'gateway declined'}).", "warning", "/payments"))
            log_info = ("PAYMENT_FAILED", f"{payment_ref} -> FAILED via {verified_via}: {failure_reason}", payment["branch_id"])

    for uid, title, msg, ntype, link in notify_targets:
        push_notification(uid, title, msg, ntype, link)
    if log_info:
        log_activity(log_info[0], "Payments", log_info[1], branch_id=log_info[2], entity_type="payment", entity_id=payment_ref)

    return {
        "ok": True,
        "status": new_status,
        "payment_ref": payment_ref,
        "receipt_id": receipt_id,
        "receipt_no": receipt_no,
    }


def verify_generic_webhook_signature(raw_body: bytes, signature_header: str) -> tuple[bool, str]:
    """HMAC-SHA256 verification using PAYMENT_WEBHOOK_SECRET (server-side only)."""
    secret = Config.PAYMENT_WEBHOOK_SECRET
    if not secret:
        return False, "PAYMENT_WEBHOOK_SECRET is not configured on the server."
    if not signature_header:
        return False, "Missing X-Payment-Signature header."
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.strip().replace("sha256=", "")
    if not hmac.compare_digest(expected, provided):
        return False, "Invalid webhook signature."
    return True, ""


def verify_razorpay_webhook_signature(raw_body: bytes, signature_header: str) -> tuple[bool, str]:
    """HMAC-SHA256 verification using RAZORPAY_WEBHOOK_SECRET."""
    secret = Config.RAZORPAY_WEBHOOK_SECRET
    if not secret:
        return False, "RAZORPAY_WEBHOOK_SECRET is not configured on the server."
    if not signature_header:
        return False, "Missing X-Razorpay-Signature header."
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header.strip()):
        return False, "Invalid Razorpay webhook signature."
    return True, ""


def server_verify_with_gateway_api(payment_ref: str) -> dict[str, Any]:
    """Query configured payment gateway API directly from the server (never trusts client)."""
    payment = query_one("SELECT * FROM payments WHERE payment_ref = ?", (payment_ref,))
    if not payment:
        return {"ok": False, "error": "Payment not found.", "status_code": 404}
    if payment["status"] == "SUCCESS":
        return _format_payment_response(payment)

    # Check expiry for pending QR payments
    if payment["status"] == "PENDING" and payment.get("expires_at") and payment["expires_at"] < now_str():
        apply_verified_gateway_outcome(
            payment_ref=payment_ref,
            new_status="FAILED",
            gateway_payment_id="",
            amount_received=None,
            verified_via="qr_expiry",
            failure_reason="QR code expired before gateway confirmation.",
        )
        refreshed = query_one("SELECT * FROM payments WHERE id = ?", (payment["id"],))
        return _format_payment_response(refreshed)

    if payment["gateway_provider"] == "razorpay" and Config.razorpay_enabled() and payment.get("gateway_order_id"):
        ok, res = _razorpay_request("GET", f"/orders/{payment['gateway_order_id']}/payments")
        if ok:
            items = res.get("items") or []
            for item in items:
                st = item.get("status")
                gpid = item.get("id", "")
                amt = float(item.get("amount", 0)) / 100.0
                if st == "captured":
                    apply_verified_gateway_outcome(
                        payment_ref=payment_ref,
                        new_status="SUCCESS",
                        gateway_payment_id=gpid,
                        amount_received=amt,
                        verified_via="server_api",
                        utr_number=(item.get("acquirer_data") or {}).get("upi_transaction_id", "") or gpid,
                        upi_app=item.get("method", "UPI"),
                        raw_payload=item,
                    )
                    break
                if st == "failed":
                    apply_verified_gateway_outcome(
                        payment_ref=payment_ref,
                        new_status="FAILED",
                        gateway_payment_id=gpid,
                        amount_received=amt,
                        verified_via="server_api",
                        failure_reason=item.get("error_description", "Payment failed at gateway"),
                        raw_payload=item,
                    )
            refreshed = query_one("SELECT * FROM payments WHERE id = ?", (payment["id"],))
            return _format_payment_response(refreshed)

    resp = _format_payment_response(payment)
    resp["verification_message"] = (
        "Awaiting server-side webhook confirmation from the payment gateway. "
        "Payments are never marked SUCCESS based on scanning alone."
        if Config.gateway_webhook_enabled() or Config.razorpay_enabled()
        else "Live gateway credentials are not yet configured on this server (PAYMENT_WEBHOOK_SECRET or RAZORPAY_*). Payment remains PENDING until verified by a gateway webhook/API."
    )
    return resp


def record_offline_payment_ledger(
    *,
    branch_id: int,
    fee_head_id: int,
    student_id: int,
    payer_name: str,
    payer_email: str,
    description: str,
    amount: float,
    mode: str,
    reference_no: str,
    receipt_no: str,
    fee_payment_id: int,
    recorded_by_user: dict[str, Any],
) -> int:
    """Mirror admin/HOD offline Cash or Bank Challan collections into payments/transactions/receipts."""
    now = now_str()
    pref = f"PAY-OFF-{uuid.uuid4().hex[:8].upper()}"
    tref = f"TXN-OFF-{uuid.uuid4().hex[:8].upper()}"
    gpid = f"offline_{fee_payment_id}_{uuid.uuid4().hex[:6]}"
    pid = execute_db(
        """INSERT INTO payments
           (payment_ref, branch_id, fee_head_id, student_id, user_id, payer_name, payer_email, description,
            amount, currency, status, payment_method, gateway_provider, gateway_order_id, qr_payload,
            idempotency_key, paid_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'INR', 'SUCCESS', ?, 'offline_counter', ?, '', ?, ?, ?, ?)""",
        (pref, branch_id, fee_head_id, student_id, recorded_by_user["id"], payer_name, payer_email, description, amount, mode.upper().replace(" ", "_"), f"ord_off_{fee_payment_id}", f"off_idem_{fee_payment_id}_{uuid.uuid4().hex[:4]}", now, now, now),
    )
    tid = execute_db(
        """INSERT INTO transactions
           (txn_ref, payment_id, branch_id, gateway_provider, gateway_order_id, gateway_payment_id, gateway_signature,
            utr_number, upi_app, amount, currency, status, verified_via, verified_at, created_at, updated_at)
           VALUES (?, ?, ?, 'offline_counter', ?, ?, 'staff-verified', ?, ?, ?, 'INR', 'SUCCESS', 'offline_counter', ?, ?, ?)""",
        (tref, pid, branch_id, f"ord_off_{fee_payment_id}", gpid, reference_no, mode, amount, now, now, now),
    )
    vhash = _compute_receipt_hash(receipt_no, pref, gpid, amount)
    return execute_db(
        """INSERT INTO payment_receipts
           (receipt_no, payment_id, transaction_id, branch_id, student_id, fee_payment_id, amount, currency, issued_to_name, issued_at, verification_hash)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?)""",
        (receipt_no, pid, tid, branch_id, student_id, fee_payment_id, amount, payer_name, now, vhash),
    )


def get_payment_metrics(branch_id: int | None = None) -> dict[str, Any]:
    """Compute real-time branch-wise or institution-wide payment KPIs."""
    today = date.today().isoformat()
    where = "WHERE branch_id = ?" if branch_id else ""
    params = (branch_id,) if branch_id else ()
    agg = query_one(
        f"""SELECT
                COUNT(*) AS total_txns,
                COALESCE(SUM(CASE WHEN status='SUCCESS' THEN amount ELSE 0 END), 0) AS total_collected,
                COALESCE(SUM(CASE WHEN status='SUCCESS' AND SUBSTR(COALESCE(paid_at, created_at), 1, 10) = ? THEN amount ELSE 0 END), 0) AS today_collected,
                COALESCE(SUM(CASE WHEN status='SUCCESS' THEN 1 ELSE 0 END), 0) AS success_count,
                COALESCE(SUM(CASE WHEN status='PENDING' THEN 1 ELSE 0 END), 0) AS pending_count,
                COALESCE(SUM(CASE WHEN status='FAILED' THEN 1 ELSE 0 END), 0) AS failed_count,
                COALESCE(SUM(CASE WHEN SUBSTR(created_at, 1, 10) = ? THEN 1 ELSE 0 END), 0) AS today_count
            FROM payments {where}""",
        (today, today) + params,
    ) or {}
    return {
        "total_txns": int(agg.get("total_txns") or 0),
        "total_collected": round(float(agg.get("total_collected") or 0), 2),
        "today_collected": round(float(agg.get("today_collected") or 0), 2),
        "success_count": int(agg.get("success_count") or 0),
        "pending_count": int(agg.get("pending_count") or 0),
        "failed_count": int(agg.get("failed_count") or 0),
        "today_count": int(agg.get("today_count") or 0),
    }


def get_branch_collection_comparison() -> list[dict[str, Any]]:
    today = date.today().isoformat()
    return query_all(
        """SELECT b.id, b.code, b.name, b.short_name, b.is_active,
                  u.username AS hod_username, u.full_name AS hod_name, u.is_active AS hod_active,
                  (SELECT COUNT(*) FROM students s WHERE s.branch_id = b.id AND s.is_active = 1) AS student_count,
                  COALESCE(SUM(CASE WHEN p.status='SUCCESS' THEN p.amount ELSE 0 END), 0) AS collected,
                  COALESCE(SUM(CASE WHEN p.status='SUCCESS' AND SUBSTR(COALESCE(p.paid_at, p.created_at), 1, 10) = ? THEN p.amount ELSE 0 END), 0) AS today_collected,
                  COALESCE(SUM(CASE WHEN p.status='SUCCESS' THEN 1 ELSE 0 END), 0) AS success_count,
                  COALESCE(SUM(CASE WHEN p.status='PENDING' THEN 1 ELSE 0 END), 0) AS pending_count,
                  COALESCE(SUM(CASE WHEN p.status='FAILED' THEN 1 ELSE 0 END), 0) AS failed_count
           FROM branches b
           LEFT JOIN users u ON u.id = b.hod_user_id
           LEFT JOIN payments p ON p.branch_id = b.id
           GROUP BY b.id
           ORDER BY b.code""",
        (today,),
    )
