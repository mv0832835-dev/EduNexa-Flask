"""Attendance calculations, shortage detection, audit history & offline sync."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from models.db import get_db, query_all, query_one, _adapt_sql
from services.auth_service import get_setting, now_str, push_notification


def get_threshold() -> float:
    try:
        return float(get_setting("attendance_threshold", "75"))
    except ValueError:
        return 75.0


def record_attendance_entry(
    *,
    student_id: int,
    subject_id: int,
    class_date: str,
    period_no: int,
    status: str,
    marked_by_user_id: int,
    marked_by_name: str,
    faculty_id: int | None = None,
    source: str = "Manual",
    confidence_score: float | None = None,
    verification_status: str = "Verified",
    remarks: str = "",
    client_sync_id: str | None = None,
    audit_reason: str = "",
) -> dict[str, Any]:
    """Insert or update an attendance record safely with duplicate protection & audit logging."""
    if status not in ("Present", "Absent", "Late", "Excused"):
        return {"ok": False, "error": f"Invalid status: {status}"}

    now = now_str()
    with get_db() as conn:
        # Skip duplicate offline sync replays safely
        if client_sync_id:
            dup = conn.execute(
                _adapt_sql("SELECT id FROM attendance WHERE client_sync_id = ?"),
                (client_sync_id,),
            ).fetchone()
            if dup:
                return {"ok": True, "action": "skipped_duplicate", "id": dup["id"] if isinstance(dup, dict) else dup[0]}

        existing = conn.execute(
            _adapt_sql(
                """SELECT id, status FROM attendance
                   WHERE student_id = ? AND class_date = ? AND period_no = ? AND subject_id = ?"""
            ),
            (student_id, class_date, period_no, subject_id),
        ).fetchone()

        if existing:
            att_id = existing["id"] if isinstance(existing, dict) else existing[0]
            old_status = existing["status"] if isinstance(existing, dict) else existing[1]
            conn.execute(
                _adapt_sql(
                    """UPDATE attendance
                       SET status = ?, source = ?, confidence_score = ?, verification_status = ?,
                           remarks = ?, marked_by_user_id = ?, updated_at = ?
                       WHERE id = ?"""
                ),
                (status, source, confidence_score, verification_status, remarks, marked_by_user_id, now, att_id),
            )
            if old_status != status or audit_reason:
                conn.execute(
                    _adapt_sql(
                        """INSERT INTO attendance_audit
                           (attendance_id, student_id, subject_id, class_date, period_no, old_status, new_status,
                            reason, changed_by_user_id, changed_by_name, changed_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
                    ),
                    (
                        att_id,
                        student_id,
                        subject_id,
                        class_date,
                        period_no,
                        old_status,
                        status,
                        audit_reason or f"Updated via {source}",
                        marked_by_user_id,
                        marked_by_name,
                        now,
                    ),
                )
            action = "updated"
        else:
            cur = conn.execute(
                _adapt_sql(
                    """INSERT INTO attendance
                       (student_id, subject_id, faculty_id, class_date, period_no, status, source, confidence_score,
                        verification_status, remarks, marked_by_user_id, client_sync_id, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
                ),
                (
                    student_id,
                    subject_id,
                    faculty_id,
                    class_date,
                    period_no,
                    status,
                    source,
                    confidence_score,
                    verification_status,
                    remarks,
                    marked_by_user_id,
                    client_sync_id,
                    now,
                    now,
                ),
            )
            att_id = cur.lastrowid
            action = "inserted"

    # Trigger shortage alert lazily when marked Absent
    if status == "Absent":
        stats = get_student_attendance_summary(student_id)
        threshold = get_threshold()
        if stats["total"] >= 5 and stats["percentage"] < threshold:
            st = query_one("SELECT user_id, full_name FROM students WHERE id = ?", (student_id,))
            if st and st.get("user_id"):
                push_notification(
                    st["user_id"],
                    "Attendance Shortage Alert",
                    f"Your overall attendance is {stats['percentage']}% (below the {threshold:g}% requirement).",
                    "warning",
                    "/attendance/history",
                )

    return {"ok": True, "action": action, "id": att_id}


def get_student_attendance_summary(student_id: int) -> dict[str, Any]:
    row = query_one(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS attended,
                  SUM(CASE WHEN status = 'Absent' THEN 1 ELSE 0 END) AS absent,
                  SUM(CASE WHEN status = 'Late' THEN 1 ELSE 0 END) AS late
           FROM attendance
           WHERE student_id = ?""",
        (student_id,),
    )
    total = int(row["total"] or 0) if row else 0
    attended = int(row["attended"] or 0) if row else 0
    absent = int(row["absent"] or 0) if row else 0
    late = int(row["late"] or 0) if row else 0
    pct = round((attended / total) * 100, 1) if total > 0 else 0.0
    return {"total": total, "attended": attended, "absent": absent, "late": late, "percentage": pct}


def get_student_subject_breakdown(student_id: int) -> list[dict[str, Any]]:
    rows = query_all(
        """SELECT sub.code, sub.name, sub.subject_type,
                  COUNT(a.id) AS total,
                  SUM(CASE WHEN a.status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS attended,
                  SUM(CASE WHEN a.status = 'Absent' THEN 1 ELSE 0 END) AS absent
           FROM attendance a
           JOIN subjects sub ON sub.id = a.subject_id
           WHERE a.student_id = ?
           GROUP BY sub.id, sub.code, sub.name, sub.subject_type
           ORDER BY sub.code""",
        (student_id,),
    )
    threshold = get_threshold()
    for r in rows:
        t = int(r["total"] or 0)
        att = int(r["attended"] or 0)
        pct = round((att / t) * 100, 1) if t > 0 else 0.0
        r["percentage"] = pct
        r["is_shortage"] = t > 0 and pct < threshold
    return rows


def get_shortage_students(department_id: int | None = None, threshold: float | None = None) -> list[dict[str, Any]]:
    thr = threshold if threshold is not None else get_threshold()
    params: list[Any] = []
    where = "WHERE s.is_active = 1"
    if department_id:
        where += " AND s.department_id = ?"
        params.append(department_id)
    rows = query_all(
        f"""SELECT s.id, s.roll_no, s.full_name, s.branch, s.section, s.phone, s.parent_phone,
                   d.name AS department_name, sem.number AS semester_no,
                   COUNT(a.id) AS total_classes,
                   SUM(CASE WHEN a.status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS attended_classes,
                   SUM(CASE WHEN a.status = 'Absent' THEN 1 ELSE 0 END) AS absent_classes
            FROM students s
            JOIN departments d ON d.id = s.department_id
            JOIN semesters sem ON sem.id = s.semester_id
            LEFT JOIN attendance a ON a.student_id = s.id
            {where}
            GROUP BY s.id
            HAVING total_classes > 0
            ORDER BY (CAST(attended_classes AS FLOAT) / total_classes) ASC""",
        params,
    )
    out = []
    for r in rows:
        total = int(r["total_classes"] or 0)
        att = int(r["attended_classes"] or 0)
        pct = round((att / total) * 100, 1) if total else 0.0
        if pct < thr:
            # Classes needed consecutively to reach threshold: (att + x)/(total + x) >= thr/100
            if thr < 100:
                needed = max(0, int(((thr / 100.0) * total - att) / (1.0 - thr / 100.0) + 0.9999))
            else:
                needed = 0
            r["percentage"] = pct
            r["deficit"] = round(thr - pct, 1)
            r["classes_needed"] = needed
            out.append(r)
    return out


def get_monthly_attendance_trend(department_id: int | None = None, days: int = 12) -> dict[str, list]:
    params: list[Any] = []
    join_s = ""
    where = ""
    if department_id:
        join_s = "JOIN students s ON s.id = a.student_id"
        where = "WHERE s.department_id = ?"
        params.append(department_id)
    params.append(days)
    rows = query_all(
        f"""SELECT a.class_date,
                   COUNT(*) AS total,
                   SUM(CASE WHEN a.status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS present_cnt
            FROM attendance a
            {join_s}
            {where}
            GROUP BY a.class_date
            ORDER BY a.class_date DESC
            LIMIT ?""",
        params,
    )
    rows.reverse()
    labels = []
    percentages = []
    counts = []
    for r in rows:
        try:
            d_obj = datetime.strptime(r["class_date"], "%Y-%m-%d")
            labels.append(d_obj.strftime("%d %b"))
        except Exception:
            labels.append(str(r["class_date"]))
        tot = int(r["total"] or 0)
        prs = int(r["present_cnt"] or 0)
        percentages.append(round((prs / tot) * 100, 1) if tot else 0)
        counts.append(prs)
    return {"labels": labels, "percentages": percentages, "present": counts}


def get_department_attendance_summary() -> list[dict[str, Any]]:
    return query_all(
        """SELECT d.id, d.code, d.short_name, d.name,
                  COUNT(DISTINCT s.id) AS student_count,
                  COUNT(a.id) AS total_records,
                  SUM(CASE WHEN a.status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS present_records
           FROM departments d
           LEFT JOIN students s ON s.department_id = d.id AND s.is_active = 1
           LEFT JOIN attendance a ON a.student_id = s.id
           WHERE d.is_active = 1
           GROUP BY d.id
           ORDER BY d.code"""
    )


def get_today_attendance_metrics(department_id: int | None = None) -> dict[str, Any]:
    today = date.today().isoformat()
    params: list[Any] = [today]
    join_s = ""
    where_extra = ""
    if department_id:
        join_s = "JOIN students s ON s.id = a.student_id"
        where_extra = " AND s.department_id = ?"
        params.append(department_id)
    row = query_one(
        f"""SELECT COUNT(*) AS total,
                   SUM(CASE WHEN a.status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS present_cnt
            FROM attendance a
            {join_s}
            WHERE a.class_date = ? {where_extra}""",
        params,
    )
    total = int(row["total"] or 0) if row else 0
    present = int(row["present_cnt"] or 0) if row else 0
    # Fallback to most recent recorded day if today has zero entries yet
    label_date = today
    if total == 0:
        latest = query_one("SELECT MAX(class_date) AS d FROM attendance")
        if latest and latest["d"]:
            label_date = latest["d"]
            p2: list[Any] = [label_date]
            if department_id:
                p2.append(department_id)
            row = query_one(
                f"""SELECT COUNT(*) AS total,
                           SUM(CASE WHEN a.status IN ('Present', 'Late', 'Excused') THEN 1 ELSE 0 END) AS present_cnt
                    FROM attendance a
                    {join_s}
                    WHERE a.class_date = ? {where_extra}""",
                p2,
            )
            total = int(row["total"] or 0) if row else 0
            present = int(row["present_cnt"] or 0) if row else 0
    pct = round((present / total) * 100, 1) if total > 0 else 0.0
    return {"total": total, "present": present, "percentage": pct, "date": label_date}
