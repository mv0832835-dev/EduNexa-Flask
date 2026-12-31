"""Comprehensive End-to-End Automated Test Suite for EduNexa."""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Isolate test database in a temporary file so demo DB stays spotless
_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["EDUNEXA_DB_PATH"] = str(Path(_TMP_DIR.name) / "test_edunexa.db")

from config import Config
Config.SQLITE_PATH = Path(os.environ["EDUNEXA_DB_PATH"])
Config.BACKUP_DIR = Path(_TMP_DIR.name) / "backups"
Config.BIOMETRIC_DIR = Path(_TMP_DIR.name) / "biometrics"

from app import create_app
from ai_engine.face_service import decrypt_bytes, encrypt_bytes, enroll_student_faces, get_ai_status
from models.db import query_one


def extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if m:
        return m.group(1)
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
    return m.group(1) if m else ""


class EduNexaTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app(seed_db=True)
        cls.app.config["TESTING"] = True

    def new_client(self):
        return self.app.test_client()

    def login_as(self, client, username: str, password: str):
        r = client.get("/login")
        tok = extract_csrf(r.get_data(as_text=True))
        return client.post(
            "/login",
            data={"username": username, "password": password, "csrf_token": tok},
            follow_redirects=True,
        )

    def test_01_health_and_login_page(self):
        c = self.new_client()
        self.assertEqual(c.get("/health").status_code, 200)
        page = c.get("/login")
        self.assertEqual(page.status_code, 200)
        self.assertIn("EduNexa", page.get_data(as_text=True))

    def test_02_csrf_protection_blocks_missing_token(self):
        c = self.new_client()
        resp = c.post("/login", data={"username": "admin", "password": "Admin@123"})
        self.assertEqual(resp.status_code, 403)

    def test_03_all_five_roles_can_login_and_view_dashboard(self):
        creds = [
            ("superadmin", "SuperAdmin@123"),
            ("admin", "Admin@123"),
            ("hod_ai", "Hod@123"),
            ("faculty", "Faculty@123"),
            ("student", "Student@123"),
        ]
        for uname, pwd in creds:
            c = self.new_client()
            resp = self.login_as(c, uname, pwd)
            self.assertEqual(resp.status_code, 200, f"Failed for {uname}")
            body = resp.get_data(as_text=True)
            self.assertIn("Welcome,", body, f"Dashboard not rendered for {uname}")
            self.assertEqual(c.get("/api/analytics/overview").status_code, 200)

    def test_04_student_rbac_and_privacy_isolation(self):
        c = self.new_client()
        self.login_as(c, "student", "Student@123")
        # Blocked from admin/staff pages (redirected to dashboard with error flash)
        for path in ("/students", "/faculty", "/admin/users", "/admin/backups", "/reports", "/ai-attendance"):
            r = c.get(path, follow_redirects=False)
            self.assertEqual(r.status_code, 302, f"Student should be redirected from {path}")
        # Cannot view another student's profile!
        other = query_one("SELECT id FROM students WHERE roll_no = '25001-AI-002'")
        r = c.get(f"/students/{other['id']}", follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        # Can view own profile
        own = query_one("SELECT id FROM students WHERE roll_no = '25001-AI-001'")
        self.assertEqual(c.get(f"/students/{own['id']}").status_code, 200)
        # Can view own attendance history, results, timetable, notices, grievances
        for path in ("/attendance/history", "/academics/results", "/timetable", "/notices", "/grievances"):
            self.assertEqual(c.get(path).status_code, 200, f"Student failed {path}")

    def test_05_admin_pages_and_crud(self):
        c = self.new_client()
        self.login_as(c, "superadmin", "SuperAdmin@123")
        for path in (
            "/students",
            "/faculty",
            "/departments",
            "/attendance",
            "/attendance/mark",
            "/attendance/shortage",
            "/attendance/audit",
            "/ai-attendance",
            "/ai-attendance/enroll",
            "/ai-attendance/camera",
            "/academics",
            "/academics/marks",
            "/academics/results",
            "/sbtet",
            "/timetable",
            "/notices",
            "/grievances",
            "/reports",
            "/admin/users",
            "/admin/backups",
            "/admin/logs",
            "/admin/settings",
            "/admin/search?q=Aarav",
        ):
            r = c.get(path)
            self.assertEqual(r.status_code, 200, f"Route {path} returned {r.status_code}")

    def test_06_student_create_and_marks_auto_calc(self):
        c = self.new_client()
        self.login_as(c, "admin", "Admin@123")
        tok = extract_csrf(c.get("/students").get_data(as_text=True))
        dept = query_one("SELECT id FROM departments WHERE code = 'AI'")
        sem = query_one("SELECT id FROM semesters WHERE number = 3")
        ay = query_one("SELECT id FROM academic_years WHERE is_current = 1")
        r = c.post(
            "/students/add",
            data={
                "csrf_token": tok,
                "roll_no": "25001-AI-999",
                "full_name": "Test Student AP",
                "department_id": dept["id"],
                "semester_id": sem["id"],
                "academic_year_id": ay["id"],
                "section": "A",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        st = query_one("SELECT * FROM students WHERE roll_no = '25001-AI-999'")
        self.assertIsNotNone(st)

        # Auto-calc marks
        subj = query_one("SELECT id FROM subjects WHERE code = 'AI-301'")
        exam = query_one("SELECT id FROM examinations LIMIT 1")
        r2 = c.post(
            "/academics/marks",
            data={
                "csrf_token": tok,
                "student_id": st["id"],
                "subject_id": subj["id"],
                "examination_id": exam["id"],
                "internal_score": "18",
                "assignment_score": "9",
                "practical_score": "9",
                "lab_record_score": "9",
                "external_score": "46",
                "max_total": "100",
            },
            follow_redirects=True,
        )
        self.assertEqual(r2.status_code, 200)
        m = query_one("SELECT * FROM internal_marks WHERE student_id = ? AND subject_id = ? AND examination_id = ?", (st["id"], subj["id"], exam["id"]))
        self.assertAlmostEqual(float(m["total_score"]), 91.0)
        self.assertEqual(m["grade"], "O")

    def test_07_timetable_conflict_detection(self):
        c = self.new_client()
        self.login_as(c, "admin", "Admin@123")
        tok = extract_csrf(c.get("/timetable").get_data(as_text=True))
        cme = query_one("SELECT id FROM departments WHERE code = 'CME'")
        sem = query_one("SELECT id FROM semesters WHERE number = 3")
        subj = query_one("SELECT id FROM subjects WHERE code = 'CME-301'")
        # AI already uses Room 201 on Monday Period 1!
        r = c.post(
            "/timetable/save",
            data={
                "csrf_token": tok,
                "department_id": cme["id"],
                "semester_id": sem["id"],
                "section": "B",
                "day_of_week": "Monday",
                "period_no": "1",
                "subject_id": subj["id"],
                "room_no": "Room 201",
                "session_type": "Lecture",
            },
            follow_redirects=True,
        )
        self.assertIn("Conflict", r.get_data(as_text=True))

    def test_08_offline_sync_deduplication(self):
        c = self.new_client()
        self.login_as(c, "faculty", "Faculty@123")
        tok = extract_csrf(c.get("/attendance/mark").get_data(as_text=True))
        st = query_one("SELECT id FROM students WHERE roll_no = '25001-AI-001'")
        subj = query_one("SELECT id FROM subjects WHERE code = 'AI-301'")
        payload = {
            "csrf_token": tok,
            "entries": [
                {
                    "student_id": st["id"],
                    "subject_id": subj["id"],
                    "class_date": "2026-12-20",
                    "period_no": 5,
                    "status": "Present",
                    "client_sync_id": "test_sync_unique_001",
                }
            ],
        }
        r1 = c.post("/attendance/api/offline-sync", json=payload, headers={"X-CSRF-Token": tok}).get_json()
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["synced"], 1)
        # Replay exact same offline entry -> must skip duplicate
        r2 = c.post("/attendance/api/offline-sync", json=payload, headers={"X-CSRF-Token": tok}).get_json()
        self.assertEqual(r2["duplicates"], 1)

    def test_09_reports_pdf_excel_csv(self):
        c = self.new_client()
        self.login_as(c, "admin", "Admin@123")
        for rtype in ("students", "faculty", "attendance", "shortage", "marks", "sbtet", "department", "grievances"):
            for fmt, prefix in (("pdf", b"%PDF"), ("xlsx", b"PK"), ("csv", None)):
                r = c.get(f"/reports/download/{rtype}?format={fmt}")
                self.assertEqual(r.status_code, 200, f"Failed {rtype}.{fmt}")
                if prefix:
                    self.assertTrue(r.data.startswith(prefix), f"Bad header for {rtype}.{fmt}")
                else:
                    self.assertGreater(len(r.data), 20)

    def test_10_ai_engine_privacy_and_encryption(self):
        status = get_ai_status()
        self.assertTrue(status["opencv_available"])
        self.assertTrue(status["haar_cascade_ready"])
        self.assertTrue(status["lbph_available"])

        # Encrypt/decrypt roundtrip
        secret = b"biometric-face-sample-bytes"
        blob = encrypt_bytes(secret)
        self.assertNotIn(secret, blob)
        self.assertEqual(decrypt_bytes(blob), secret)

        # Reject enrollment without consent!
        st = query_one("SELECT id FROM students LIMIT 1")
        res = enroll_student_faces(st["id"], [], consent_given=False, consent_by="Test")
        self.assertFalse(res["ok"])
        self.assertIn("consent", res["error"].lower())

        # Reject auto-marking uncertain AI match without manual verify
        c = self.new_client()
        self.login_as(c, "faculty", "Faculty@123")
        tok = extract_csrf(c.get("/ai-attendance").get_data(as_text=True))
        subj = query_one("SELECT id FROM subjects LIMIT 1")
        bad = c.post(
            "/ai-attendance/api/record",
            json={"student_id": st["id"], "subject_id": subj["id"], "class_date": "2026-12-21", "period_no": 1, "source": "AI-Face", "confidence": 32.0, "manually_verified": False},
            headers={"X-CSRF-Token": tok},
        )
        self.assertEqual(bad.status_code, 400)

    def test_11_firebase_email_password_endpoint(self):
        from unittest.mock import patch
        c = self.new_client()
        tok = extract_csrf(c.get("/login").get_data(as_text=True))
        # Unconfigured -> returns 503 cleanly
        with patch.object(Config, "FIREBASE_API_KEY", ""), \
             patch.object(Config, "FIREBASE_AUTH_DOMAIN", ""), \
             patch.object(Config, "FIREBASE_PROJECT_ID", ""), \
             patch.object(Config, "FIREBASE_APP_ID", ""):
            r = c.post("/api/auth/firebase-login", json={"idToken": "abc"}, headers={"X-CSRF-Token": tok})
            self.assertEqual(r.status_code, 503)

        # Configured + mocked valid token for existing seeded email -> logs in!
        with patch.object(Config, "FIREBASE_API_KEY", "test-key"), \
             patch.object(Config, "FIREBASE_AUTH_DOMAIN", "test.firebaseapp.com"), \
             patch.object(Config, "FIREBASE_PROJECT_ID", "test-proj"), \
             patch.object(Config, "FIREBASE_APP_ID", "1:123:web:abc"), \
             patch("routes.auth.verify_firebase_id_token", return_value={"email": "admin@edunexa.edu.in", "displayName": "Admin"}):
            ok = c.post("/api/auth/firebase-login", json={"idToken": "valid-mock-token"}, headers={"X-CSRF-Token": tok})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.get_json()["ok"])

    def test_12_parent_portal_fees_and_holidays(self):
        # Parent logs in and redirects straight to /parent
        cp = self.new_client()
        r = self.login_as(cp, "parent", "Parent@123")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Parent / Guardian Portal", r.get_data(as_text=True))
        self.assertEqual(cp.get("/fees").status_code, 200)
        self.assertEqual(cp.get("/holidays").status_code, 200)
        # Parent blocked from admin pages
        self.assertEqual(cp.get("/admin/users", follow_redirects=False).status_code, 302)

        # Admin can download fee statement PDF/CSV and payment receipt PDF
        ca = self.new_client()
        self.login_as(ca, "admin", "Admin@123")
        st = query_one("SELECT id FROM students ORDER BY id LIMIT 1")
        self.assertTrue(ca.get(f"/fees/statement/{st['id']}.pdf").data.startswith(b"%PDF"))
        self.assertGreater(len(ca.get(f"/fees/statement/{st['id']}.csv").data), 20)
        pmt = query_one("SELECT id FROM fee_payments LIMIT 1")
        self.assertTrue(ca.get(f"/fees/receipt/{pmt['id']}.pdf").data.startswith(b"%PDF"))

    def test_13_multibranch_schema_and_seeded_hods(self):
        from models.db import query_all
        for tbl in ("branches", "users", "roles", "payments", "transactions", "payment_receipts", "audit_logs"):
            row = query_one("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (tbl,))
            self.assertIsNotNone(row, f"Missing required table: {tbl}")
        branches = query_all("SELECT * FROM branches WHERE is_active = 1")
        self.assertGreaterEqual(len(branches), 5)
        for b in branches:
            self.assertIsNotNone(b["hod_user_id"], f"Branch {b['code']} missing HOD assignment")
            hod = query_one("SELECT username, branch_id FROM users WHERE id = ?", (b["hod_user_id"],))
            self.assertEqual(hod["branch_id"], b["id"])
        # Confirm every branch-related table has branch_id populated
        for tbl in ("users", "students", "faculty", "fee_heads", "fee_payments"):
            cnt = query_one(f"SELECT COUNT(*) AS c FROM {tbl} WHERE branch_id IS NOT NULL")["c"]
            self.assertGreater(int(cnt), 0, f"{tbl}.branch_id not backfilled")

    def test_14_dynamic_qr_payment_and_webhook_verification(self):
        import hashlib, hmac, json
        from unittest.mock import patch
        from models.db import query_all

        cs = self.new_client()
        self.login_as(cs, "student", "Student@123")
        tok = extract_csrf(cs.get("/fees").get_data(as_text=True))
        st = query_one("SELECT id FROM students WHERE roll_no = '25001-AI-001'")
        fh = query_one("SELECT * FROM fee_heads WHERE student_id = ? AND status != 'Paid' ORDER BY id LIMIT 1", (st["id"],))
        self.assertIsNotNone(fh)
        due = round(float(fh["total_amount"]) - float(fh["paid_amount"]), 2)

        with patch.object(Config, "PAYMENT_WEBHOOK_SECRET", "top-secret-webhook-key-xyz"), \
             patch.object(Config, "RAZORPAY_KEY_SECRET", "rzp-super-secret-never-leak"):
            # 1. Initiate dynamic QR payment
            r1 = cs.post(
                "/payments/api/initiate",
                json={"fee_head_id": fh["id"], "amount": due, "idempotency_key": "test-idem-qr-001"},
                headers={"X-CSRF-Token": tok, "Idempotency-Key": "test-idem-qr-001"},
            )
            self.assertEqual(r1.status_code, 200)
            p1 = r1.get_json()
            self.assertTrue(p1["ok"])
            self.assertEqual(p1["status"], "PENDING")
            self.assertIn("upi://pay?", p1["upi_links"]["upi"])
            self.assertIn(p1["payment_ref"], p1["upi_links"]["upi"])

            # 2. Duplicate click returns exact same payment (no duplicate pending order!)
            r2 = cs.post(
                "/payments/api/initiate",
                json={"fee_head_id": fh["id"], "amount": due, "idempotency_key": "test-idem-qr-001"},
                headers={"X-CSRF-Token": tok, "Idempotency-Key": "test-idem-qr-001"},
            ).get_json()
            self.assertTrue(r2["reused"])
            self.assertEqual(r2["payment_ref"], p1["payment_ref"])

            # 3. Dynamic QR endpoint serves a real PNG
            qr_resp = cs.get(p1["qr_url"])
            self.assertEqual(qr_resp.status_code, 200)
            self.assertEqual(qr_resp.mimetype, "image/png")
            self.assertTrue(qr_resp.data.startswith(b"\x89PNG"))

            # 4. Verify button without gateway confirmation MUST remain PENDING!
            vr = cs.post(f"/payments/api/verify/{p1['payment_ref']}", headers={"X-CSRF-Token": tok}).get_json()
            self.assertEqual(vr["status"], "PENDING")

            # 5. Unsigned / bad HMAC webhook rejected with 401
            bad_body = json.dumps({"payment_ref": p1["payment_ref"], "status": "SUCCESS", "gateway_payment_id": "gp_bad", "amount": due}).encode()
            wb_bad = cs.post("/api/payments/webhook", data=bad_body, content_type="application/json", headers={"X-Payment-Signature": "bad-sig"})
            self.assertEqual(wb_bad.status_code, 401)
            self.assertEqual(query_one("SELECT status FROM payments WHERE payment_ref=?", (p1["payment_ref"],))["status"], "PENDING")

            # 6. Tampered amount webhook rejected on separate custom payment
            tamper_init = cs.post(
                "/payments/api/initiate",
                json={"branch_id": p1["branch_id"], "amount": 500.0, "description": "Tamper test", "idempotency_key": "test-idem-tamper"},
                headers={"X-CSRF-Token": tok},
            ).get_json()
            t_body = json.dumps({"payment_ref": tamper_init["payment_ref"], "status": "SUCCESS", "gateway_payment_id": "gp_tamper_1", "amount": 1.0}).encode()
            t_sig = hmac.new(b"top-secret-webhook-key-xyz", t_body, hashlib.sha256).hexdigest()
            self.assertEqual(cs.post("/api/payments/webhook", data=t_body, content_type="application/json", headers={"X-Payment-Signature": t_sig}).status_code, 400)
            self.assertEqual(query_one("SELECT status FROM payments WHERE payment_ref=?", (tamper_init["payment_ref"],))["status"], "FAILED")

            # 7. Valid HMAC webhook transitions payment -> SUCCESS and generates receipt
            good_body = json.dumps({
                "payment_ref": p1["payment_ref"],
                "status": "SUCCESS",
                "gateway_payment_id": "gp_valid_001",
                "utr_number": "UTR61234567890",
                "upi_app": "PhonePe",
                "amount": due,
            }).encode()
            good_sig = hmac.new(b"top-secret-webhook-key-xyz", good_body, hashlib.sha256).hexdigest()
            wb_ok = cs.post("/api/payments/webhook", data=good_body, content_type="application/json", headers={"X-Payment-Signature": good_sig})
            self.assertEqual(wb_ok.status_code, 200)
            self.assertEqual(wb_ok.get_json()["status"], "SUCCESS")

            # 8. Replay exact same webhook -> idempotently ignored (no duplicate receipt!)
            wb_dup = cs.post("/api/payments/webhook", data=good_body, content_type="application/json", headers={"X-Payment-Signature": good_sig})
            self.assertEqual(wb_dup.status_code, 200)
            self.assertTrue(wb_dup.get_json().get("duplicate_ignored"))
            receipts = query_all("SELECT * FROM payment_receipts WHERE payment_id = ?", (p1["payment_id"],))
            self.assertEqual(len(receipts), 1)
            rec = receipts[0]
            self.assertEqual(cs.get(f"/payments/receipt/{rec['id']}").status_code, 200)
            self.assertTrue(cs.get(f"/payments/receipt/{rec['id']}.pdf").data.startswith(b"%PDF"))

            # 9. Paying an already-paid fee head is blocked with 409!
            r_paid_dup = cs.post(
                "/payments/api/initiate",
                json={"fee_head_id": fh["id"], "amount": due},
                headers={"X-CSRF-Token": tok},
            )
            self.assertEqual(r_paid_dup.status_code, 409)

            # 10. Secrets never leak in any frontend/API response
            for resp_text in (
                cs.get("/payments").get_data(as_text=True),
                cs.get("/fees").get_data(as_text=True),
                cs.get(f"/payments/api/status/{p1['payment_ref']}").get_data(as_text=True),
            ):
                self.assertNotIn("top-secret-webhook-key-xyz", resp_text)
                self.assertNotIn("rzp-super-secret-never-leak", resp_text)

    def test_15_razorpay_webhook_hmac_verification(self):
        import hashlib, hmac, json
        from unittest.mock import patch

        cs = self.new_client()
        self.login_as(cs, "student", "Student@123")
        tok = extract_csrf(cs.get("/payments").get_data(as_text=True))
        br = query_one("SELECT id FROM branches WHERE code = 'AI'")
        p = cs.post(
            "/payments/api/initiate",
            json={"branch_id": br["id"], "amount": 250.0, "description": "Lab Manual", "idempotency_key": "rzp-test-001"},
            headers={"X-CSRF-Token": tok},
        ).get_json()
        with patch.object(Config, "RAZORPAY_WEBHOOK_SECRET", "rzp-wh-secret-999"):
            payload = {
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_rzp_mock_123",
                            "amount": 25000,
                            "method": "upi",
                            "acquirer_data": {"upi_transaction_id": "UTR99887766"},
                            "notes": {"payment_ref": p["payment_ref"]},
                        }
                    }
                },
            }
            raw = json.dumps(payload).encode()
            self.assertEqual(cs.post("/api/payments/webhook/razorpay", data=raw, content_type="application/json", headers={"X-Razorpay-Signature": "wrong"}).status_code, 401)
            sig = hmac.new(b"rzp-wh-secret-999", raw, hashlib.sha256).hexdigest()
            ok = cs.post("/api/payments/webhook/razorpay", data=raw, content_type="application/json", headers={"X-Razorpay-Signature": sig})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.get_json()["status"], "SUCCESS")

    def test_16_hod_strict_branch_isolation(self):
        c = self.new_client()
        self.login_as(c, "hod_ai", "Hod@123")
        ai_br = query_one("SELECT id FROM branches WHERE code = 'AI'")
        cme_br = query_one("SELECT id FROM branches WHERE code = 'CME'")
        cme_st = query_one("SELECT id FROM students WHERE branch = 'CME' LIMIT 1")
        cme_pay = query_one("SELECT id, payment_ref FROM payments WHERE branch_id = ? LIMIT 1", (cme_br["id"],))
        cme_rec = query_one("SELECT id FROM payment_receipts WHERE branch_id = ? LIMIT 1", (cme_br["id"],))

        # Blocked from Super Admin routes
        for path in ("/branches", "/admin/users", "/admin/settings", "/admin/backups"):
            self.assertEqual(c.get(path, follow_redirects=False).status_code, 302, f"HOD must be blocked from {path}")

        # Blocked from cross-branch dashboard, students, payments, receipts
        self.assertEqual(c.get(f"/branches/{cme_br['id']}/dashboard", follow_redirects=False).status_code, 302)
        self.assertEqual(c.get(f"/dashboard?branch_id={cme_br['id']}", follow_redirects=False).status_code, 302)
        self.assertEqual(c.get(f"/payments?branch_id={cme_br['id']}", follow_redirects=False).status_code, 302)
        self.assertEqual(c.get(f"/students/{cme_st['id']}", follow_redirects=False).status_code, 302)
        self.assertEqual(c.get(f"/payments/api/status/{cme_pay['payment_ref']}").status_code, 403)
        self.assertEqual(c.get(f"/payments/receipt/{cme_rec['id']}.pdf", follow_redirects=False).status_code, 302)

        # Own branch dashboard & payments work, and audit log recorded denials
        self.assertEqual(c.get("/payments").status_code, 200)
        self.assertEqual(c.get("/admin/logs").status_code, 200)
        csv_data = c.get(f"/payments/export.csv?branch_id={cme_br['id']}").get_data(as_text=True)
        self.assertNotIn("CME,", csv_data)
        self.assertIn("AI", csv_data)
        denied = query_one("SELECT COUNT(*) AS c FROM audit_logs WHERE action='BRANCH_ACCESS_DENIED' AND branch_id=?", (ai_br["id"],))
        self.assertGreater(int(denied["c"]), 0)

    def test_17_super_admin_branch_hod_crud_and_reports(self):
        c = self.new_client()
        self.login_as(c, "superadmin", "SuperAdmin@123")
        page = c.get("/branches")
        self.assertEqual(page.status_code, 200)
        tok = extract_csrf(page.get_data(as_text=True))

        # Create CIV branch + HOD login
        c.post(
            "/branches/add",
            data={
                "csrf_token": tok,
                "code": "CIV",
                "name": "Civil Engineering",
                "short_name": "CIVIL",
                "email": "hod.civ@edunexa.edu.in",
                "hod_username": "hod_civ",
                "hod_full_name": "Dr. S. Narayana",
                "hod_password": "CivHod@2026",
            },
            follow_redirects=True,
        )
        civ = query_one("SELECT * FROM branches WHERE code = 'CIV'")
        self.assertIsNotNone(civ)
        hod_civ = query_one("SELECT * FROM users WHERE username = 'hod_civ'")
        self.assertIsNotNone(hod_civ)
        self.assertEqual(hod_civ["branch_id"], civ["id"])

        # Edit, deactivate, reactivate branch
        c.post(f"/branches/{civ['id']}/edit", data={"csrf_token": tok, "name": "Civil & Structural Engg", "short_name": "CIVIL"})
        self.assertEqual(query_one("SELECT name FROM branches WHERE id = ?", (civ["id"],))["name"], "Civil & Structural Engg")
        c.post(f"/branches/{civ['id']}/toggle", data={"csrf_token": tok})
        self.assertEqual(query_one("SELECT is_active FROM branches WHERE id = ?", (civ["id"],))["is_active"], 0)
        c.post(f"/branches/{civ['id']}/toggle", data={"csrf_token": tok})
        self.assertEqual(query_one("SELECT is_active FROM branches WHERE id = ?", (civ["id"],))["is_active"], 1)

        # Reset HOD password and sign in as hod_civ
        c.post(f"/branches/hod/{hod_civ['id']}/reset-password", data={"csrf_token": tok, "new_password": "CivReset@2027"})
        ch = self.new_client()
        r_hod = self.login_as(ch, "hod_civ", "CivReset@2027")
        self.assertEqual(r_hod.status_code, 200)
        hod_html = r_hod.get_data(as_text=True)
        self.assertIn("Dedicated Branch Dashboard (CIV)", hod_html)
        self.assertIn("Civil &amp; Structural Engg", hod_html)

        # Overall financial reports in PDF, Excel, CSV
        for rtype in ("payments", "transactions"):
            for fmt, prefix in (("pdf", b"%PDF"), ("xlsx", b"PK"), ("csv", None)):
                rr = c.get(f"/reports/download/{rtype}?format={fmt}")
                self.assertEqual(rr.status_code, 200)
                if prefix:
                    self.assertTrue(rr.data.startswith(prefix))
                else:
                    self.assertGreater(len(rr.data), 20)

    def test_18_student_cannot_self_mark_fee_paid(self):
        c = self.new_client()
        self.login_as(c, "student", "Student@123")
        tok = extract_csrf(c.get("/fees").get_data(as_text=True))
        fh = query_one("SELECT * FROM fee_heads WHERE status != 'Paid' LIMIT 1")
        r = c.post(f"/fees/pay/{fh['id']}", data={"csrf_token": tok, "amount": "100", "payment_mode": "Cash"}, follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        after = query_one("SELECT paid_amount FROM fee_heads WHERE id = ?", (fh["id"],))
        self.assertAlmostEqual(float(after["paid_amount"]), float(fh["paid_amount"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
