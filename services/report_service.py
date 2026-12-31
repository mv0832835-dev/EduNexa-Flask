"""Report Generation Service: PDF (ReportLab), Excel (OpenPyXL/Pandas), CSV."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.auth_service import get_setting

NAVY = colors.HexColor("#0B1F44")
ROYAL = colors.HexColor("#1D4ED8")
LIGHT_BG = colors.HexColor("#F1F5F9")
BORDER_COL = colors.HexColor("#CBD5E1")
MUTED = colors.HexColor("#64748B")


def build_csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return buf.getvalue().encode("utf-8-sig")


def build_excel_bytes(
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    subtitle: str = "",
    sheet_name: str = "Report",
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]

    inst_name = get_setting("institution_name", "Government Polytechnic, Vijayawada")
    num_cols = max(1, len(headers))

    # Title banner
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=num_cols)
    t_cell = ws.cell(row=1, column=1, value=f"EduNexa — {inst_name}")
    t_cell.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    t_cell.fill = PatternFill("solid", fgColor="0B1F44")
    t_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=num_cols)
    sub_text = title + (f"  |  {subtitle}" if subtitle else "") + f"  |  Generated: {datetime.now().strftime('%d-%m-%Y %H:%M')}"
    s_cell = ws.cell(row=2, column=1, value=sub_text)
    s_cell.font = Font(name="Calibri", size=10, italic=True, color="1E3A8A")
    s_cell.fill = PatternFill("solid", fgColor="DBEAFE")
    s_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    # Header row
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_row = 4
    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=str(h))
        cell.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1D4ED8")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[header_row].height = 22

    # Data rows
    for r_idx, row_vals in enumerate(rows, start=header_row + 1):
        stripe = "F8FAFC" if r_idx % 2 == 0 else "FFFFFF"
        for c_idx, val in enumerate(row_vals, start=1):
            c = ws.cell(row=r_idx, column=c_idx, value=val)
            c.font = Font(name="Calibri", size=10, color="0F172A")
            c.fill = PatternFill("solid", fgColor=stripe)
            c.border = border
            c.alignment = Alignment(vertical="center", wrap_text=True)

    # Auto-width
    for col_idx in range(1, num_cols + 1):
        col_letter = get_column_letter(col_idx)
        max_len = len(str(headers[col_idx - 1]))
        for r in rows[:200]:
            if col_idx - 1 < len(r) and r[col_idx - 1] is not None:
                max_len = max(max_len, min(42, len(str(r[col_idx - 1]))))
        ws.column_dimensions[col_letter].width = max(12, max_len + 4)

    ws.freeze_panes = f"A{header_row + 1}"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_pdf_bytes(
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    subtitle: str = "",
    disclaimer: str = "",
    use_landscape: bool = True,
) -> bytes:
    buf = io.BytesIO()
    pagesize = landscape(A4) if use_landscape else A4
    doc = SimpleDocTemplate(
        buf,
        pagesize=pagesize,
        leftMargin=1.2 * cm,
        rightMargin=1.2 * cm,
        topMargin=1.2 * cm,
        bottomMargin=1.2 * cm,
        title=title,
        author="EduNexa Smart Institution Management System",
    )
    styles = getSampleStyleSheet()
    inst_name = get_setting("institution_name", "Government Polytechnic, Vijayawada")
    inst_code = get_setting("institution_code", "AP-POLY-001")

    title_style = ParagraphStyle(
        "EduTitle", parent=styles["Heading1"], fontSize=16, textColor=NAVY, spaceAfter=2, leading=20
    )
    sub_style = ParagraphStyle(
        "EduSub", parent=styles["Normal"], fontSize=9.5, textColor=ROYAL, spaceAfter=8
    )
    cell_style = ParagraphStyle("EduCell", parent=styles["Normal"], fontSize=7.8, leading=10, textColor=colors.HexColor("#0F172A"))
    head_style = ParagraphStyle("EduHead", parent=styles["Normal"], fontSize=8, leading=10, textColor=colors.white, fontName="Helvetica-Bold")
    foot_style = ParagraphStyle("EduFoot", parent=styles["Normal"], fontSize=7.5, textColor=MUTED, spaceBefore=8)

    story = [
        Paragraph(f"EduNexa  |  {inst_name} ({inst_code})", title_style),
        Paragraph(
            f"<b>{title}</b>" + (f" &nbsp;&bull;&nbsp; {subtitle}" if subtitle else "")
            + f" &nbsp;&bull;&nbsp; Generated: {datetime.now().strftime('%d-%m-%Y %H:%M')}",
            sub_style,
        ),
    ]

    # Build table data with Paragraphs so text wraps gracefully
    table_data = [[Paragraph(str(h), head_style) for h in headers]]
    if rows:
        for row in rows:
            table_data.append([Paragraph("" if v is None else str(v), cell_style) for v in row])
    else:
        table_data.append([Paragraph("No records found for the selected criteria.", cell_style)] + [Paragraph("", cell_style)] * (len(headers) - 1))

    avail_w = pagesize[0] - 2.4 * cm
    col_w = avail_w / max(1, len(headers))
    tbl = Table(table_data, colWidths=[col_w] * len(headers), repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_BG]),
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER_COL),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(tbl)
    if disclaimer:
        story.append(Spacer(1, 0.3 * cm))
        story.append(Paragraph(f"<i>Note: {disclaimer}</i>", foot_style))
    story.append(Paragraph("EduNexa — Education for Next Generation  |  Smart Institution Management System", foot_style))

    doc.build(story)
    return buf.getvalue()
