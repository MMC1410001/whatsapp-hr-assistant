import html
import io
import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr

import config

log = logging.getLogger(__name__)


XLSX_TYPE = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def xlsx(sheets: dict[str, tuple[list, list]]) -> bytes:
    """{sheet name: (headers, rows)} -> .xlsx bytes (bold header, frozen first row, sized columns)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    wb.remove(wb.active)
    for name, (headers, rows) in sheets.items():
        ws = wb.create_sheet(name[:31])
        ws.append(headers)
        for r in rows:
            ws.append(list(r))
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="F3F3F3")
        ws.freeze_panes = "A2"
        for i, h in enumerate(headers, start=1):
            width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows if i - 1 < len(r)])
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(width + 2, 50)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def send(to: list[str] | str, subject: str, html_body: str,
         attachments: list[tuple[str, bytes]] | None = None) -> bool:
    """attachments: [(filename.xlsx, bytes)]"""
    to = [to] if isinstance(to, str) else [t for t in to if t]
    if not to:
        return False
    if not config.SMTP_USER:
        log.warning("SMTP not configured; skipped email to %s: %s", to, subject)
        return False
    msg = EmailMessage()
    msg["From"] = formataddr((config.MAIL_FROM_NAME, config.MAIL_FROM))
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content("This email requires an HTML-capable client.")
    msg.add_alternative(html_body, subtype="html")
    for filename, data in attachments or []:
        msg.add_attachment(data, maintype=XLSX_TYPE[0], subtype=XLSX_TYPE[1], filename=filename)
    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
            s.starttls()
            if config.SMTP_USER:
                s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)
        log.info("Email sent to %s: %s", to, subject)
        return True
    except Exception:
        log.exception("Email to %s failed: %s", to, subject)
        return False


def table(headers: list[str], rows: list[list]) -> str:
    th = "".join(f'<th style="border:1px solid #ccc;padding:6px;background:#f3f3f3;text-align:left">{html.escape(str(h))}</th>' for h in headers)
    trs = "".join(
        "<tr>" + "".join(f'<td style="border:1px solid #ccc;padding:6px">{html.escape(str(c))}</td>' for c in r) + "</tr>"
        for r in rows
    )
    return f'<table style="border-collapse:collapse;font-family:Arial,sans-serif;font-size:13px"><tr>{th}</tr>{trs}</table>'


def wrap(body: str) -> str:
    return f'<div style="font-family:Arial,sans-serif;font-size:14px">{body}<p style="color:#888;font-size:12px">Sent automatically by HR bot.</p></div>'
