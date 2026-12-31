"""Downloadable Reports Blueprint: PDF (ReportLab), Excel (OpenPyXL), and CSV."""
from __future__ import annotations

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for

from models.db import query_all
from services.attendance_service import get_shortage_students, get_threshold
from services.auth_service import get_current_user, get_hod_department_id, get_setting, log_activity, login_required, roles_required, safe_int, user_branch_scope
from services.report_service import build_csv_bytes, build_excel_bytes, build_pdf_bytes

reports_bp = Blueprint("reports", __name__, url_prefix="/reports")


def _send_report(fmt: str, base_name: str, title: str, headers: list[str], rows: list[list], subtitle: str = "", disclaimer: str = "") -> Response:
    fmt = fmt.lower()
    if fmt == "csv":
        data = build_csv_bytes(headers, rows)
        return Response(data, mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename={base_name}.csv"})
    if fmt in ("xlsx", "excel"):
        data = build_excel_bytes(title, headers, rows, subtitle=subtitle, sheet_name=base_name[:28])
        return Response(
            data,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={base_name}.xlsx"},
        )
    data = build_pdf_bytes(title, headers, rows, subtitle=subtitle, disclaimer=disclaimer)
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename={base_name}.pdf"})


@reports_bp.route("")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def index():
    departments = query_all("SELECT * FROM departments WHERE is_active = 1 ORDER BY code")
    return render_template("reports/index.html", departments=departments, threshold=get_threshold())


@reports_bp.route("/download/<report_type>")
@login_required
@roles_required("super_admin", "college_admin", "hod", "faculty")
def download(report_type: str):
    user = get_current_user()
    fmt = request.args.get("format", "pdf").lower()
    if user["role_name"] == "hod":
        # Strict isolation: HOD cannot override department/branch via query string!
        dept_id = get_hod_department_id(user) or -1
        branch_id = user_branch_scope(user) or -1
    else:
        dept_id = safe_int(request.args.get("department_id"))
        branch_id = safe_int(request.args.get("branch_id"))
    subtitle = f"Branch/Dept Filter: ID {branch_id or dept_id}" if (branch_id or dept_id) else "All Branches / Departments"
    disclaimer = ""

    if report_type == "students":
        where = "WHERE s.department_id = ?" if dept_id else ""
        params = [dept_id] if dept_id else []
        recs = query_all(
            f"""SELECT s.student_uid, s.roll_no, s.full_name, d.code, sem.number, s.section, s.phone, s.email, s.parent_phone, s.admission_category
                FROM students s JOIN departments d ON d.id = s.department_id JOIN semesters sem ON sem.id = s.semester_id {where} ORDER BY s.roll_no""",
            params,
        )
        headers = ["Student ID", "Roll No", "Full Name", "Branch", "Sem", "Sec", "Phone", "Email", "Parent Phone", "Category"]
        rows = [[r["student_uid"], r["roll_no"], r["full_name"], r["code"], r["number"], r["section"], r["phone"], r["email"], r["parent_phone"], r["admission_category"]] for r in recs]
        title = "Student Directory Report"

    elif report_type == "faculty":
        where = "WHERE f.department_id = ?" if dept_id else ""
        params = [dept_id] if dept_id else []
        recs = query_all(
            f"""SELECT f.faculty_uid, f.full_name, d.code, f.designation, f.qualification, f.phone, f.email,
                       (SELECT COUNT(*) FROM timetable t WHERE t.faculty_id = f.id) AS load_cnt
                FROM faculty f JOIN departments d ON d.id = f.department_id {where} ORDER BY d.code, f.full_name""",
            params,
        )
        headers = ["Faculty ID", "Name", "Dept", "Designation", "Qualification", "Phone", "Email", "Weekly Periods"]
        rows = [[r["faculty_uid"], r["full_name"], r["code"], r["designation"], r["qualification"], r["phone"], r["email"], r["load_cnt"]] for r in recs]
        title = "Faculty & Workload Report"

    elif report_type == "attendance":
        where = "WHERE s.department_id = ?" if dept_id else ""
        params = [dept_id] if dept_id else []
        recs = query_all(
            f"""SELECT a.class_date, a.period_no, s.roll_no, s.full_name, s.branch, sub.code, a.status, a.source, a.confidence_score
                FROM attendance a JOIN students s ON s.id = a.student_id JOIN subjects sub ON sub.id = a.subject_id {where}
                ORDER BY a.class_date DESC, a.period_no DESC LIMIT 500""",
            params,
        )
        headers = ["Date", "Period", "Roll No", "Student Name", "Branch", "Subject", "Status", "Source", "Confidence %"]
        rows = [[r["class_date"], r["period_no"], r["roll_no"], r["full_name"], r["branch"], r["code"], r["status"], r["source"], r["confidence_score"] or "-"] for r in recs]
        title = "Attendance Register Report"

    elif report_type == "shortage":
        thr = float(request.args.get("threshold", get_threshold()) or get_threshold())
        recs = get_shortage_students(dept_id or None, thr)
        headers = ["Roll No", "Student Name", "Branch", "Sem", "Attended", "Total", "Attendance %", "Shortage %", "Classes Needed"]
        rows = [[r["roll_no"], r["full_name"], r["branch"], r["semester_no"], r["attended_classes"], r["total_classes"], r["percentage"], r["deficit"], r["classes_needed"]] for r in recs]
        title = f"Attendance Shortage Report (Below {thr:g}%)"

    elif report_type == "marks":
        where = "WHERE s.department_id = ?" if dept_id else ""
        params = [dept_id] if dept_id else []
        recs = query_all(
            f"""SELECT s.roll_no, s.full_name, s.branch, sub.code, e.name AS exam_name, m.internal_score, m.assignment_score, m.practical_score, m.external_score, m.total_score, m.percentage, m.grade, m.status
                FROM internal_marks m JOIN students s ON s.id = m.student_id JOIN subjects sub ON sub.id = m.subject_id JOIN examinations e ON e.id = m.examination_id {where}
                ORDER BY e.id DESC, s.roll_no, sub.code LIMIT 500""",
            params,
        )
        headers = ["Roll No", "Student Name", "Branch", "Subject", "Exam", "Int", "Asgn", "Prac", "Ext", "Total", "%", "Grade", "Result"]
        rows = [[r["roll_no"], r["full_name"], r["branch"], r["code"], r["exam_name"], r["internal_score"], r["assignment_score"], r["practical_score"], r["external_score"], r["total_score"], r["percentage"], r["grade"], r["status"]] for r in recs]
        title = "Internal & Semester Marks Report"

    elif report_type == "sbtet":
        thr = get_threshold()
        where = "WHERE s.is_active = 1" + (" AND s.department_id = ?" if dept_id else "")
        params = [dept_id] if dept_id else []
        recs = query_all(
            f"""SELECT s.roll_no, s.full_name, s.branch, sem.number AS sem_no, s.section,
                       COUNT(DISTINCT a.id) AS total_p,
                       SUM(CASE WHEN a.status IN ('Present','Late','Excused') THEN 1 ELSE 0 END) AS pres_p,
                       (SELECT ROUND(AVG(m.percentage), 1) FROM internal_marks m WHERE m.student_id = s.id) AS avg_m
                FROM students s JOIN semesters sem ON sem.id = s.semester_id LEFT JOIN attendance a ON a.student_id = s.id {where}
                GROUP BY s.id ORDER BY s.roll_no""",
            params,
        )
        headers = ["PIN / Roll No", "Student Name", "Branch", "Sem", "Sec", "Held", "Attended", "Att %", "Avg Marks %", "Status"]
        rows = []
        for r in recs:
            tp = int(r["total_p"] or 0)
            pp = int(r["pres_p"] or 0)
            pct = round((pp / tp) * 100, 1) if tp else 0.0
            elig = "Eligible" if (tp == 0 or pct >= thr) else ("Condonation" if pct >= 65 else "Detained Risk")
            rows.append([r["roll_no"], r["full_name"], r["branch"], r["sem_no"], r["section"], tp, pp, pct, r["avg_m"] or 0, elig])
        title = "AP SBTET Institutional Compliance Summary"
        disclaimer = get_setting("affiliation_note", "Configurable template — verify format with official AP SBTET portal before submission.")

    elif report_type == "department":
        recs = query_all(
            """SELECT d.code, d.name, d.hod_name,
                      (SELECT COUNT(*) FROM students s WHERE s.department_id = d.id AND s.is_active = 1) AS st_cnt,
                      (SELECT COUNT(*) FROM faculty f WHERE f.department_id = d.id AND f.is_active = 1) AS fc_cnt,
                      (SELECT COUNT(*) FROM subjects sub WHERE sub.department_id = d.id AND sub.is_active = 1) AS sb_cnt,
                      ROUND(COALESCE((SELECT AVG(m.percentage) FROM internal_marks m JOIN students s2 ON s2.id = m.student_id WHERE s2.department_id = d.id), 0), 1) AS avg_pct
               FROM departments d WHERE d.is_active = 1 ORDER BY d.code"""
        )
        headers = ["Code", "Department Name", "HOD", "Students", "Faculty", "Subjects", "Avg Marks %"]
        rows = [[r["code"], r["name"], r["hod_name"], r["st_cnt"], r["fc_cnt"], r["sb_cnt"], r["avg_pct"]] for r in recs]
        title = "Department Performance Summary"

    elif report_type == "grievances":
        where = "WHERE g.department_id = ?" if dept_id else ""
        params = [dept_id] if dept_id else []
        recs = query_all(
            f"""SELECT g.ticket_id, g.category, g.subject, g.priority, g.status, g.is_anonymous, g.created_at, g.resolution_notes
                FROM grievances g {where} ORDER BY g.id DESC""",
            params,
        )
        headers = ["Ticket ID", "Category", "Subject", "Priority", "Status", "Anonymous", "Created At", "Resolution Notes"]
        rows = [[r["ticket_id"], r["category"], r["subject"], r["priority"], r["status"], "Yes" if r["is_anonymous"] else "No", r["created_at"], r["resolution_notes"]] for r in recs]
        title = "Grievance & Service Requests Report"

    elif report_type == "payments":
        where = "WHERE p.branch_id = ?" if branch_id else ""
        params = [branch_id] if branch_id else []
        recs = query_all(
            f"""SELECT p.payment_ref, b.code AS branch_code, p.payer_name, p.description, p.amount, p.status,
                       p.payment_method, t.gateway_payment_id, t.utr_number, t.verified_via, r.receipt_no, p.created_at, p.paid_at
                FROM payments p
                JOIN branches b ON b.id = p.branch_id
                LEFT JOIN transactions t ON t.id = (SELECT t2.id FROM transactions t2 WHERE t2.payment_id = p.id ORDER BY t2.id DESC LIMIT 1)
                LEFT JOIN payment_receipts r ON r.payment_id = p.id
                {where} ORDER BY p.id DESC""",
            params,
        )
        headers = ["Payment Ref", "Branch", "Payer", "Description", "Amount (INR)", "Status", "Method", "Gateway ID", "UTR", "Verified Via", "Receipt No", "Created", "Paid At"]
        rows = [[x["payment_ref"], x["branch_code"], x["payer_name"], x["description"], x["amount"], x["status"], x["payment_method"], x["gateway_payment_id"], x["utr_number"], x["verified_via"], x["receipt_no"], x["created_at"], x["paid_at"]] for x in recs]
        title = "Financial Collections & Payments Report"

    elif report_type == "transactions":
        where = "WHERE t.branch_id = ?" if branch_id else ""
        params = [branch_id] if branch_id else []
        recs = query_all(
            f"""SELECT t.txn_ref, b.code AS branch_code, p.payment_ref, t.gateway_provider, t.gateway_payment_id,
                       t.utr_number, t.upi_app, t.amount, t.status, t.verified_via, t.failure_reason, t.verified_at, t.created_at
                FROM transactions t
                JOIN branches b ON b.id = t.branch_id
                JOIN payments p ON p.id = t.payment_id
                {where} ORDER BY t.id DESC""",
            params,
        )
        headers = ["Txn ID", "Branch", "Payment Ref", "Gateway", "Gateway Payment ID", "UTR", "App", "Amount (INR)", "Status", "Verified Via", "Failure Reason", "Verified At", "Created"]
        rows = [[x["txn_ref"], x["branch_code"], x["payment_ref"], x["gateway_provider"], x["gateway_payment_id"], x["utr_number"], x["upi_app"], x["amount"], x["status"], x["verified_via"], x["failure_reason"], x["verified_at"], x["created_at"]] for x in recs]
        title = "Payment Gateway Transactions Audit Report"

    else:
        flash("Unknown report type.", "error")
        return redirect(url_for("reports.index"))

    log_activity("REPORT_EXPORTED", "Reports", f"Exported {report_type} as {fmt}", user, branch_id=branch_id or None)
    return _send_report(fmt, f"edunexa_{report_type}", title, headers, rows, subtitle=subtitle, disclaimer=disclaimer)
