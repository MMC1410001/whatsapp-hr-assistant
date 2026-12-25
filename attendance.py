"""Business logic: validate + log a submission, work out the employee's day (month tab), instant alerts,
daily / weekly / monthly reports."""
import html
import logging
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

import config
import mailer
import store

log = logging.getLogger(__name__)

T = config.TYPES
C, M = store.COL, store.MCOL
LABEL_TO_KEY = {t["label"]: k for k, t in T.items()}

# Words used in the month tab "Type" column (a day can combine several, e.g. "Half day, Late arrival")
ABSENT, HALF, LATE, EARLY, COMP, OTHER = ("Absent", "Half day", T["late"]["title"], T["early_leave"]["title"],
                                          T["comp_off"]["title"], T["other"]["title"])
COUNT_COLS = [ABSENT, HALF, LATE, EARLY, COMP, OTHER]


def now() -> datetime:
    return datetime.now(config.TZ)


# ---------------- formatting / parsing ----------------
def resolve_type(value: str) -> str | None:
    v = str(value or "").strip().lower()
    v = config.TYPE_ALIASES.get(v, v)
    if v in T:
        return v
    return next((k for k, t in T.items() if v in (t["label"].lower(), t["title"].lower())), None)


def to_24h(hour, minute, ampm) -> str:
    """Form fields (hour 1-12, minute, AM/PM) -> 'HH:MM'. '' if not valid."""
    h, m, ap = str(hour or "").strip(), str(minute or "").strip() or "0", str(ampm or "").strip().upper()
    if not (h.isdigit() and m.isdigit()) or ap not in ("AM", "PM"):
        return ""
    h, m = int(h), int(m)
    if not (1 <= h <= 12 and 0 <= m <= 59):
        return ""
    return f"{h % 12 + (12 if ap == 'PM' else 0):02d}:{m:02d}"


def fmt_time(hhmm: str) -> str:
    """'16:30' -> '4:30 PM'. Anything else is returned unchanged."""
    if not re.fullmatch(r"\d{2}:\d{2}", hhmm or ""):
        return hhmm
    h, m = int(hhmm[:2]), hhmm[3:]
    return f"{h % 12 or 12}:{m} {'AM' if h < 12 else 'PM'}"


def fmt_date(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b %Y}"


def fmt_minutes(mins: int) -> str:
    h, m = divmod(mins, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def parse_iso(value) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


def _row_date(value: str) -> date | None:
    """Month-tab Date cell -> date (the bot writes YYYY-MM-DD; HR edits may use DD/MM/YYYY)."""
    v = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            pass
    return None


# ---------------- working out the day ----------------
def _day_entries(log_rows, emp: store.Employee, d: date) -> list[list[str]]:
    """This employee's Log rows for day d, oldest first (Other issue left out: it has its own month-tab row)."""
    iso = d.isoformat()
    return [r for _, r in log_rows if r[C["Date"]] == iso and r[C["Type"]] != T["other"]["label"]
            and store.same_person(r[C["Emp ID"]], r[C["Name"]], emp)]


def _latest(entries) -> dict[str, list[str]]:
    """Type key -> the latest Log row of that type (a newer Late / Early leave / Absent replaces the older one)."""
    out = {}
    for r in entries:
        k = LABEL_TO_KEY.get(r[C["Type"]])
        if k:
            out[k] = r
    return out


def work_out_day(entries) -> dict:
    """{type, time, reason, note} for the month tab, from an employee's Log rows for one day.
    note: None, ("hours", arrival, leaving, minutes) or ("before"|"between", leaving)."""
    latest = _latest(entries)
    reasons = []
    for k in ("absent", "comp_off", "late", "early_leave"):
        rs = latest[k][C["Reason"]].strip() if k in latest else ""
        if rs and rs not in reasons:
            reasons.append(rs)
    day = {"type": "", "time": "", "reason": "; ".join(reasons), "note": None}

    absent = latest.get("absent")
    if "comp_off" in latest:
        day["type"] = COMP
        return day
    if absent and absent[C["Time"]] != config.DURATIONS["half"]:
        day.update(type=ABSENT, time=config.DURATIONS["full"])
        return day

    half = absent is not None
    arr = latest["late"][C["Time"]] if "late" in latest else ""
    lv = latest["early_leave"][C["Time"]] if "early_leave" in latest else ""
    parts = ([HALF] if half else []) + ([f"In {fmt_time(arr)}"] if arr else []) + ([f"Out {fmt_time(lv)}"] if lv else [])
    day["time"] = ", ".join(parts)

    if arr and lv:
        mins = _minutes(lv) - _minutes(arr)
        day["time"] += f" ({fmt_minutes(mins)})"
        if mins < config.ABSENT_BELOW_MINUTES:
            kind = ABSENT
        elif half:
            kind = f"{HALF}, {LATE}, {EARLY}"
        elif mins < config.HALF_DAY_BELOW_MINUTES:
            kind = HALF
        elif mins < config.FULL_DAY_MINUTES:
            kind = f"{LATE}, {EARLY}"
        else:
            kind = LATE
        if mins < config.FULL_DAY_MINUTES:
            day["note"] = ("hours", arr, lv, mins)
    elif lv:  # no Late entry: judged by the leaving time
        if lv < config.EARLY_ABSENT_BEFORE:
            kind, day["note"] = ABSENT, ("before", lv)
        elif lv <= config.EARLY_HALF_UNTIL:
            kind, day["note"] = f"{HALF}, {EARLY}", ("between", lv)
        else:
            kind = f"{HALF}, {EARLY}" if half else EARLY
    elif arr:
        kind = f"{HALF}, {LATE}" if half else LATE
    else:
        kind = HALF
    day["type"] = kind
    return day


def _where(note) -> str:
    """'before 2:00 PM' / 'between 2:00 PM and 3:30 PM' for an Early leave without Late."""
    if note[0] == "before":
        return f"before {fmt_time(config.EARLY_ABSENT_BEFORE)}"
    return f"between {fmt_time(config.EARLY_ABSENT_BEFORE)} and {fmt_time(config.EARLY_HALF_UNTIL)}"


def note_text(day: dict) -> str:
    """The 'marked as' line in the employee's WhatsApp confirmation ('' if no rule changed the day)."""
    note = day.get("note")
    if not note:
        return ""
    if note[0] == "hours":
        _, arr, lv, mins = note
        s = (f"You arrived at {fmt_time(arr)} and left at {fmt_time(lv)} ({fmt_minutes(mins)}), "
             "less than the required 8 hours.")
    else:
        s = f"You are leaving at {fmt_time(note[1])}, {_where(note)}."
    return f"{s} Today is marked as *{day['type']}*."


def email_text(key: str, row: list, emp: store.Employee, day: dict | None) -> str:
    """Opening line(s) of the instant email (HTML), without pronouns; includes the 'marked as' line if any."""
    b = lambda s: f"<b>{html.escape(s)}</b>"  # noqa: E731
    who, t = b(emp.name), fmt_time(row[C["Time"]])
    note = (day or {}).get("note")
    marked = f" Today is marked as {b(day['type'])}." if note else ""
    if key == "late":
        if note and note[0] == "hours":
            _, _, lv, mins = note
            return (f"{who} arrived late today at {b(t)} and left at {fmt_time(lv)}, so {fmt_minutes(mins)} worked, "
                    f"short of the required 8 hours.{marked}")
        return f"{who} arrived late today at {b(t)}."
    if key == "early_leave":
        if note and note[0] == "hours":
            _, arr, _, mins = note
            return (f"{who} left early today at {b(t)}. Arrived at {fmt_time(arr)}, so {fmt_minutes(mins)} worked, "
                    f"short of the required 8 hours.{marked}")
        if note:
            return f"{who} is leaving early today at {b(t)}, {_where(note)}.{marked}"
        return f"{who} is leaving early today at {b(t)}."
    if key == "absent":
        return f"{who} is absent today ({b(row[C['Time']].lower())})."
    if key == "other":
        return f"{who} has reported an issue today: {html.escape(row[C['Reason']])}"
    if key == "comp_off":
        return f"{who} is on comp off today."
    return f"{who} has reported: {b(T[key]['title'])}."


def _blocked(entries, key: str, duration: str, time_str: str) -> tuple[str, bool] | None:
    """(message, reopen form) if this report can't be added to today's entries."""
    latest = _latest(entries)
    absent = latest.get("absent")
    full_absent = absent is not None and absent[C["Time"]] == config.DURATIONS["full"]
    tail = "To make a change, please contact your HOD or HR."
    if full_absent or "comp_off" in latest:
        what = "Absent (full day)" if full_absent else COMP
        return f"You have already reported {what} for today, so another report can't be added. {tail}", False
    if key == "comp_off" or (key == "absent" and duration == "full"):
        done = ([LATE] if "late" in latest else []) + ([EARLY] if "early_leave" in latest else []) \
            + (["Absent (half day)"] if absent else [])
        if done:
            new = COMP if key == "comp_off" else "Absent (full day)"
            return f"You have already reported {' and '.join(done)} for today, so {new} can't be added. {tail}", False
    if key == "early_leave" and "late" in latest and time_str <= latest["late"][C["Time"]]:
        return f"Leaving time must be after your arrival time today ({fmt_time(latest['late'][C['Time']])}).", True
    if key == "late" and "early_leave" in latest and time_str >= latest["early_leave"][C["Time"]]:
        return f"Arrival time must be before your leaving time today ({fmt_time(latest['early_leave'][C['Time']])}).", True
    return None


# ---------------- submission ----------------
def submit(*, phone: str, type_: str, time_value: str = "", reason: str = "", duration: str = "",
           wa_name: str = "", source: str = "WhatsApp") -> dict:
    """Log a report for today. Returns {"ok", "message" (sent to the employee as-is), "reopen" (send the form
    again), "_instant" (args for send_instant_alert, sent by the caller in the background)}."""
    def fail(message, reopen=True):
        return {"ok": False, "message": message, "reopen": reopen, "_instant": None}

    emp = store.find_employee(phone, wa_name)
    if not emp or not emp.active:
        return fail(config.UNREGISTERED_MSG, reopen=False)
    key = resolve_type(type_)
    if not key:
        return fail("Sorry, that report type isn't recognised. Choose Late arrival, Early leave, Absent, "
                    "Comp off or Other issue.")
    t = T[key]
    today = now().date()
    reason = (reason or "").strip()

    time_str, dur = "", ""
    if t["time"]:
        time_str = time_value or ""
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time_str):
            return fail(f"Please enter a valid {t['time'].lower()}: hour 1 to 12, minute 0 to 59, and AM or PM.")
        if key == "late" and time_str <= config.LATE_AFTER:
            return fail(f"Arrival time must be after {fmt_time(config.LATE_AFTER)}. "
                        f"If you arrive by {fmt_time(config.LATE_AFTER)}, you don't need to report it.")
    if t.get("duration"):
        dur = str(duration or "full").strip().lower()
        dur = {"full day": "full", "half day": "half"}.get(dur, dur)
        if dur not in config.DURATIONS:
            return fail("Please choose Full day or Half day.")
        time_str = config.DURATIONS[dur]
    if t["reason_required"] and not reason:
        return fail(f"A reason is required for {t['title']}.")

    row = [""] * len(store.LOG_HEADERS)
    row[C["Logged at"]] = now().strftime("%Y-%m-%d %H:%M:%S")
    row[C["Date"]] = today.isoformat()
    row[C["Emp ID"]] = emp.emp_id or (f"WA:{phone}" if not store.ENABLED else "")
    row[C["Name"]] = emp.name
    row[C["Department"]] = emp.department
    row[C["Type"]] = t["label"]
    row[C["Time"]] = time_str
    row[C["Reason"]] = reason
    row[C["Source"]] = source
    row[C["HOD Email"]] = ", ".join(emp.hod_emails)
    if not emp.hod_emails:
        row[C["HOD notified"]] = "No HOD email"

    day = None
    with store.lock:  # read today's entries, check, log and update the month tab as one step
        entries = _day_entries(store.read_log(), emp, today) if key != "other" else []
        if key != "other":
            block = _blocked(entries, key, dur, time_str)
            if block:
                log.info("Report blocked for %s (%s): %s", emp.name, key, block[0])
                return fail(*block)
        row_no = store.append_log(row)
        if key == "other":
            month_row = [today.isoformat(), emp.emp_id, emp.name, emp.department, OTHER, "", reason]
        else:
            day = work_out_day(entries + [row])
            month_row = [today.isoformat(), emp.emp_id, emp.name, emp.department, day["type"], day["time"],
                         day["reason"]]
        try:
            store.upsert_month_row(month_row, emp, other_issue=key == "other")
        except Exception:
            log.exception("Month tab update failed for %s (Log row %s)", emp.name, row_no)
    log.info("Logged %s for %s (%s) | %s | reason %r | Log row %s | day: %s",
             t["label"], emp.name, emp.emp_id, time_str or "-", reason, row_no, day and day["type"])

    many = len(emp.hod_emails) > 1
    hod = ("Your HODs" if many else "Your HOD") + (f", {emp.hods_label}," if emp.hods_label else "")
    if not emp.hod_emails:
        tail = "Your report has been recorded with HR."
    elif t["instant"]:
        tail = f"{hod} {'have' if many else 'has'} been informed."
    else:
        tail = f"{hod} will be informed about it."

    lines = [f"Thanks, {emp.first_name}. Your report has been recorded.", "", f"*Type:* {t['title']}",
             f"*Date:* Today, {fmt_date(today)}"]
    if t["time"]:
        lines.append(f"*{t['time']}:* {fmt_time(time_str)}")
    if dur:
        lines.append(f"*Duration:* {time_str}")
    if reason:
        lines.append(f"*Reason:* {reason}")
    note = note_text(day) if day else ""
    if note:
        lines += ["", note]
    lines += ["", tail]

    instant = (row_no, row, emp, day) if t["instant"] else None
    return {"ok": True, "message": "\n".join(lines), "reopen": False, "_instant": instant}


# ---------------- instant email (HODs + HR) ----------------
def send_instant_alert(row_no: int, row: list, emp: store.Employee, day: dict | None):
    key = LABEL_TO_KEY.get(row[C["Type"]], "")
    t = T.get(key, {})
    short = t.get("subject", t.get("title", row[C["Type"]]))  # "Issue" for Other issue
    d = date.fromisoformat(row[C["Date"]])
    marked = f" (marked {day['type']})" if day and day.get("note") else ""
    subject = f"{short}{marked}: {emp.name} ({emp.department}) | {d.day} {d:%b %Y}"
    table = mailer.table(["Name", "Emp ID", "Department", "Date", "Time", "Reason", "Logged at"],
                         [[emp.name, emp.emp_id, emp.department, row[C["Date"]], fmt_time(row[C["Time"]]) or "-",
                           row[C["Reason"]] or "-", row[C["Logged at"]]]])
    text = f"<p>{email_text(key, row, emp, day)}</p><p><b>Following are the details:</b></p>{table}"
    names = emp.hod_names
    oks = []
    for i, email in enumerate(emp.hod_emails):  # a separate email per HOD, each with their own greeting
        name = (names[i] if i < len(names) else "").split(" ")[0]  # first name
        log.info("Instant alert: %s for %s -> %s (%s)", short, emp.name, email, name or "-")
        oks.append(mailer.send(email, subject, mailer.wrap(f"<p>Hi {html.escape(name or 'there')},</p>" + text)))
    if config.HR_EMAILS:
        log.info("Instant alert: %s for %s -> HR", short, emp.name)
        oks.append(mailer.send(config.HR_EMAILS, subject, mailer.wrap("<p>Hi,</p>" + text)))
    if oks and all(oks) and emp.hod_emails:
        with store.lock:
            store.stamp_rows([row_no], f"Instant {now():%Y-%m-%d %H:%M}")


# ---------------- HOD team status (WhatsApp) ----------------
def team_status(team: list[store.Employee], company: bool = False) -> str:
    """Today's team status for an HOD from the month tab: one line per row, 'Name : Type'
    (Other issue: 'Name : Other issue - reason')."""
    today = now().date()
    lines = set()
    for r in store.read_month(store.month_title(today)):
        if _row_date(r[M["Date"]]) != today or not r[M["Type"]]:
            continue
        if any(store.same_person(r[M["Emp ID"]], r[M["Name"]], e) for e in team):
            status = r[M["Type"]]
            if status == OTHER and r[M["Reason"]].strip():
                status = f"{OTHER} - {r[M['Reason']].strip()[:150]}"
            lines.add((r[M["Name"]], status))
    log.info("Team status: %d team members, %d entries today", len(team), len(lines))
    head = f"*{'Company' if company else 'Team'} status | {today:%a} {today.day} {today:%b}*"
    if not lines:
        return f"{head}\n\nNo one {'' if company else 'in your team '}has reported late arrival, early leave, absence, comp off or an issue today."
    return head + "\n\n" + "\n".join(f"{name} : {status}" for name, status in sorted(lines))


# ---------------- reports (read from the month tabs) ----------------
def _rows_between(start: date, end: date) -> list[list[str]]:
    """Month-tab rows dated start..end (reads every month tab in the range)."""
    out, d = [], start.replace(day=1)
    while d <= end:
        for r in store.read_month(store.month_title(d)):
            rd = _row_date(r[M["Date"]])
            if rd is None:
                log.warning("Month tab %s: date %r not understood, row skipped", store.month_title(d), r[M["Date"]])
            elif start <= rd <= end:
                out.append(r)
        d = (d + timedelta(days=32)).replace(day=1)
    return sorted(out, key=lambda r: (_row_date(r[M["Date"]]), r[M["Name"]]))


def counts(rows: list[list[str]]) -> tuple[list[str], list[list]]:
    """Per employee: number of days per type, plus days off (Absent = 1, Comp off = 1, Half day = 0.5).
    Old "Work from home" rows aren't counted."""
    per = {}
    for r in rows:
        k = r[M["Emp ID"]] or r[M["Name"]].strip().lower()
        e = per.setdefault(k, {"Emp ID": r[M["Emp ID"]], "Name": r[M["Name"]], "Department": r[M["Department"]],
                               **{c: 0 for c in COUNT_COLS}})
        for word in {w.strip() for w in r[M["Type"]].split(",")}:
            if word in e:
                e[word] += 1
    headers = ["Emp ID", "Name", "Department"] + COUNT_COLS + ["Days off"]
    num = lambda x: int(x) if x == int(x) else x  # noqa: E731  2.0 -> 2, 1.5 stays 1.5
    out = [[e["Emp ID"], e["Name"], e["Department"]] + [e[c] for c in COUNT_COLS] + [num(e[ABSENT] + e[COMP] + e[HALF] * 0.5)]
           for e in sorted(per.values(), key=lambda x: (x["Department"], x["Name"]))]
    return headers, out


def _send_report(to, greeting: str, intro: str, subject: str, filename: str, rows, with_counts: bool) -> bool:
    entries = [[r[M[c]] or "-" for c in store.MONTH_HEADERS] for r in rows]
    body = f"<p>{html.escape(greeting)}</p><p>{intro}</p>"
    sheets = {}
    if with_counts:  # weekly / monthly: summary in the email, every entry in the Excel file
        h, c = counts(rows)
        body += mailer.table(h, c) + "<p>The Excel file attached has the summary and every entry.</p>"
        sheets["Summary"] = (h, c)
    else:  # daily: every entry in the email
        body += mailer.table(store.MONTH_HEADERS, entries)
    sheets["Entries"] = (store.MONTH_HEADERS, entries)
    return mailer.send(to, subject, mailer.wrap(body), attachments=[(filename, mailer.xlsx(sheets))])


def _by_hod(rows) -> dict[str, list]:
    out = defaultdict(list)
    for r in rows:
        emp = store.employee_for(r[M["Emp ID"]], r[M["Name"]])
        if not emp:
            log.warning("Report: %s (%s) is not in the Employees tab; only HR gets this row",
                        r[M["Name"]], r[M["Emp ID"]] or "no Emp ID")
        for e in emp.hod_emails if emp else []:
            out[e].append(r)
    return out


def _run_report(kind: str, start: date, end: date, only_hods: set[str] | None = None) -> dict:
    """kind: daily | weekly | monthly. only_hods (preview): email just these HODs; no HR / employee emails."""
    label = {"daily": fmt_date(start), "weekly": f"{start.day} {start:%b} to {fmt_date(end)}",
             "monthly": f"{start:%B %Y}"}[kind]
    subject = {"daily": "Attendance Report", "weekly": "Weekly Attendance Report",
               "monthly": "Monthly Attendance Report"}[kind] + f" | {label}"
    file_label = start.isoformat() if kind == "daily" else f"{start:%Y-%m}" if kind == "monthly" else \
        f"{start.isoformat()} to {end.isoformat()}"
    with_counts = kind != "daily"
    rows = _rows_between(start, end)
    log.info("%s report %s: %d rows", kind.capitalize(), label, len(rows))

    hods = _by_hod(rows)
    sent = []
    for hod_email, team_rows in hods.items():
        if only_hods is not None and hod_email not in only_hods:
            continue
        name = store.hod_name(hod_email)
        ok = _send_report(hod_email, f"Hi {name or 'there'},", f"Your team's attendance entries for {label}.",
                          subject, f"Attendance {kind.capitalize()} {file_label}.xlsx", team_rows, with_counts)
        if ok:
            sent.append(hod_email)

    hr_sent = False
    if only_hods is None and config.HR_EMAILS and rows:
        people = len({r[M["Emp ID"]] or r[M["Name"]] for r in rows})
        title = store.month_title(start)
        hr_sent = _send_report(config.HR_EMAILS, "Hi,",
                               f"Company attendance entries for {html.escape(label)}: {len(rows)} entries, "
                               f"{people} employees. Month tab: "
                               f'<a href="{store.sheet_url(title)}">{html.escape(title)}</a>.',
                               f"Company {subject}", f"Company Attendance {kind.capitalize()} {file_label}.xlsx",
                               rows, with_counts)

    emp_sent = 0
    if kind == "monthly" and only_hods is None:  # each employee gets their own month
        per = defaultdict(list)
        for r in rows:
            if r[M["Type"]]:
                per[(r[M["Emp ID"]], r[M["Name"]])].append(r)
        for (emp_id, name), own in per.items():
            emp = store.employee_for(emp_id, name)
            if not emp or not emp.email:
                log.warning("Monthly: no email for %s, employee report not sent", name)
                continue
            emp_sent += _send_report(emp.email, f"Hi {emp.first_name},",
                                     f"Your attendance entries for {label}.", f"Your {subject}",
                                     f"My Attendance {file_label}.xlsx", own, True)
    log.info("%s report %s done: %d HODs, HR %s, %d employees", kind, label, len(sent), hr_sent, emp_sent)
    return {"report": kind, "period": label, "rows": len(rows), "hods_emailed": sent, "hr_emailed": hr_sent,
            "employees_emailed": emp_sent}


def run_daily(day: date | None = None, only_hods: set[str] | None = None) -> dict:
    d = day or now().date()
    return _run_report("daily", d, d, only_hods)


def run_weekly(day: date | None = None, only_hods: set[str] | None = None) -> dict:
    """Monday to Saturday of the week that contains `day` (default: today)."""
    d = day or now().date()
    monday = d - timedelta(days=d.weekday())
    return _run_report("weekly", monday, monday + timedelta(days=5), only_hods)


def run_monthly(month: str | None = None, only_hods: set[str] | None = None) -> dict:
    """month 'YYYY-MM' (default: this month; the scheduled run is on the last day of the month)."""
    first = date.fromisoformat(month + "-01") if month else now().date().replace(day=1)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    return _run_report("monthly", first, last, only_hods)
