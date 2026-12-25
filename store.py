"""Google Sheet access: Employees (HR-maintained), Log (every submission), month tabs like "Dec 26"
(one worked-out row per employee per day; HR/HODs may edit them, all reports read from them)."""
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import date

import gspread

import config

log = logging.getLogger(__name__)

INTRO_COL = "Intro sent"  # written by the bot (intro.py); clear a cell to send the intro again
BREW_COL = "Daily Brew"   # Yes = gets the Daily Brew WhatsApp every morning (daily_brew.py), even if Active = No
EMPLOYEE_HEADERS = ["Phone", "Emp ID", "Name", "Email", "Department", "HOD Name", "HOD Email", "HOD Phone", "Active",
                    INTRO_COL, BREW_COL]
LOG_HEADERS = ["Logged at", "Date", "Emp ID", "Name", "Department", "Type", "Time", "Reason",
               "Source", "HOD Email", "HOD notified"]
COL = {h: i for i, h in enumerate(LOG_HEADERS)}  # 0-based index into a Log row
HOD_NOTIFIED_COL = COL["HOD notified"] + 1      # 1-based for gspread
MONTH_HEADERS = ["Date", "Emp ID", "Name", "Department", "Type", "Time", "Reason"]
MCOL = {h: i for i, h in enumerate(MONTH_HEADERS)}
OTHER_ISSUE = config.TYPES["other"]["title"]  # gets its own month-tab row, not part of the day row

# One lock for all Log / month-tab writes (submissions, stamping) -> no lost/overwritten rows
lock = threading.RLock()


@dataclass
class Employee:
    phone: str
    emp_id: str
    name: str
    email: str
    department: str
    hod_name: str
    hod_email: str
    active: bool
    hod_phone: str = ""
    row_no: int = 0        # row in the Employees tab (when it was read)
    intro_sent: str = ""   # "Intro sent" cell
    daily_brew: bool = False  # "Daily Brew" cell is Yes

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name else "there"

    # An employee can report to more than one HOD: "HOD Name", "HOD Email" and "HOD Phone" then hold
    # comma-separated values in the same order, e.g. "Keval Bhanushali, Hindavi Pardeshi".
    @property
    def hod_names(self) -> list[str]:
        return split_multi(self.hod_name)

    @property
    def hod_emails(self) -> list[str]:
        return [e.lower() for e in split_multi(self.hod_email)]

    @property
    def hod_phones(self) -> list[str]:
        return split_multi(self.hod_phone)

    @property
    def hods_label(self) -> str:
        """'Priya Shah' / 'Alex Rivera and Sam Taylor'."""
        n = self.hod_names
        return " and ".join([", ".join(n[:-1]), n[-1]]) if len(n) > 1 else (n[0] if n else "")


def split_multi(value: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,;]", value or "") if x.strip()]


import csv  # noqa: E402
from pathlib import Path  # noqa: E402

# Without GOOGLE_SHEET_ID the bot runs in "no-sheet" mode: no employee registry, rows go to a local CSV.
ENABLED = bool(config.GOOGLE_SHEET_ID)
FALLBACK_CSV = Path(config.FALLBACK_LOG_FILE)


def last10(phone: str) -> str:
    return re.sub(r"\D", "", str(phone or ""))[-10:]


_sh = None
_ws: dict[str, gspread.Worksheet] = {}
_emp_cache: tuple[float, list, dict] = (0.0, [], {})


def spreadsheet():
    global _sh
    if _sh is None:
        gc = gspread.service_account(filename=config.GOOGLE_SERVICE_ACCOUNT_FILE)
        _sh = gc.open_by_key(config.GOOGLE_SHEET_ID)
    return _sh


def worksheet(title: str, headers: list[str] | None = None) -> gspread.Worksheet:
    if title in _ws:
        return _ws[title]
    sh = spreadsheet()
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=title, rows=1000, cols=max(len(headers or []), 10))
        log.info("Created tab %s", title)
    if headers and not ws.row_values(1):
        ws.update([headers], "A1", value_input_option="RAW")
        ws.freeze(rows=1)
    _ws[title] = ws
    return ws


def ensure_tabs():
    if not ENABLED:
        log.warning("GOOGLE_SHEET_ID not set: no-sheet mode, logging to %s", FALLBACK_CSV)
        return
    worksheet("Employees", EMPLOYEE_HEADERS)
    worksheet("Log", LOG_HEADERS)
    ensure_intro_column()


def ensure_intro_column():
    """Add the "Intro sent" column to the Employees tab if it's missing. Everyone already in the tab at that
    moment is marked "Already introduced (<phone>)", so only people added afterwards get the intro."""
    ws = worksheet("Employees", EMPLOYEE_HEADERS)
    rows = ws.get_all_values()
    header = [h.strip() for h in (rows[0] if rows else [])]
    if INTRO_COL in header:
        return
    col = max((i for i, h in enumerate(header) if h), default=-1) + 2  # first column after the last header
    if ws.col_count < col:
        ws.add_cols(col - ws.col_count)
    p = header.index("Phone") if "Phone" in header else None
    values = [[INTRO_COL]] + [[f"Already introduced ({last10(r[p])})" if p is not None and p < len(r) and last10(r[p])
                               else ""] for r in rows[1:]]
    ws.update(values, gspread.utils.rowcol_to_a1(1, col), value_input_option="RAW")
    log.info("Added '%s' column; %d existing employees marked as already introduced",
             INTRO_COL, sum(1 for v in values[1:] if v[0]))


def set_intro(row_no: int, phone10: str, value: str) -> bool:
    """Write an employee's "Intro sent" cell, only if that row still has the same phone (rows may have moved)."""
    ws = worksheet("Employees", EMPLOYEE_HEADERS)
    idx = {h.strip(): i + 1 for i, h in enumerate(ws.row_values(1))}
    pc, ic = idx.get("Phone"), idx.get(INTRO_COL)
    if not pc or not ic:
        return False
    if last10(ws.cell(row_no, pc).value) != phone10:
        log.warning("Employees row %s no longer has phone %s; Intro sent not written", row_no, phone10)
        return False
    ws.update_cell(row_no, ic, value)
    return True


# ---------------- Employees ----------------
def _load_employees() -> tuple[list, dict]:
    rows = worksheet("Employees", EMPLOYEE_HEADERS).get_all_values()
    if not rows:
        return [], {}
    idx = {h.strip(): i for i, h in enumerate(rows[0])}

    def g(r, h):
        i = idx.get(h)
        return r[i].strip() if i is not None and i < len(r) else ""

    emps, by_phone = [], {}
    for n, r in enumerate(rows[1:], start=2):
        if not any(x.strip() for x in r):
            continue
        emp = Employee(
            phone=g(r, "Phone"), emp_id=g(r, "Emp ID"), name=g(r, "Name"), email=g(r, "Email").lower(),
            department=g(r, "Department"), hod_name=g(r, "HOD Name"), hod_email=g(r, "HOD Email"),
            active=g(r, "Active").lower() not in ("no", "n", "false", "inactive"),
            hod_phone=g(r, "HOD Phone"), row_no=n, intro_sent=g(r, INTRO_COL),
            daily_brew=g(r, BREW_COL).lower() in ("yes", "y", "true"),
        )
        emps.append(emp)
        if last10(emp.phone):
            by_phone[last10(emp.phone)] = emp
    return emps, by_phone


def _employees(force: bool = False) -> tuple[list, dict]:
    global _emp_cache
    ts, emps, by_phone = _emp_cache
    if force or time.time() - ts > config.EMPLOYEE_CACHE_SECONDS:
        emps, by_phone = _load_employees()
        _emp_cache = (time.time(), emps, by_phone)
    return emps, by_phone


def find_employee(phone: str, wa_name: str = "") -> Employee | None:
    """Lookup by last 10 digits of phone. Re-reads the sheet once on a miss (new joiners)."""
    if not ENABLED:  # no registry yet: accept everyone, use WhatsApp profile name
        return Employee(phone=phone, emp_id="", name=wa_name or "", email="", department="",
                        hod_name="", hod_email="", active=True)
    for force in (False, True):
        emp = _employees(force)[1].get(last10(phone))
        if emp:
            return emp
    return None


def same_person(emp_id: str, name: str, emp: Employee) -> bool:
    """Does a sheet row (Emp ID, Name) belong to this employee? Emp ID when the employee has one, else the name."""
    if emp.emp_id:
        return emp_id.strip() == emp.emp_id
    return not emp_id.strip() and name.strip().lower() == emp.name.strip().lower()


def employee_for(emp_id: str, name: str) -> Employee | None:
    """Employee for a sheet row (used to route reports to the current HODs)."""
    return next((e for e in all_employees() if same_person(emp_id, name, e)), None)


def hod_name(hod_email: str) -> str:
    """HOD name for an HOD email, from the Employees tab ('' if unknown)."""
    if not ENABLED or not hod_email:
        return ""
    e = hod_email.strip().lower()
    for emp in all_employees():
        names = emp.hod_names
        for i, em in enumerate(emp.hod_emails):
            if em == e and i < len(names):
                return names[i]
    return ""


def all_employees() -> list[Employee]:
    return list(_employees()[0]) if ENABLED else []


def hod_team(phone: str) -> tuple[str, list[Employee]]:
    """(HOD name, active team members) for an HOD phone number, matched on the 'HOD Phone' column
    (any of its comma-separated numbers). Empty list = this number is not an HOD."""
    p = last10(phone)
    if not ENABLED or not p:
        return "", []
    team, name = [], ""
    for e in all_employees():
        phones = [last10(x) for x in e.hod_phones]
        if e.active and p in phones:
            team.append(e)
            i = phones.index(p)
            name = name or (e.hod_names[i] if i < len(e.hod_names) else "")
    return name, sorted(team, key=lambda e: e.name)


# ---------------- Log ----------------
def append_log(row: list) -> int:
    """Append a Log row; returns its 1-based row number."""
    if not ENABLED:
        FALLBACK_CSV.parent.mkdir(parents=True, exist_ok=True)
        new = not FALLBACK_CSV.exists()
        with FALLBACK_CSV.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(LOG_HEADERS)
            w.writerow(row)
        log.info("Logged to CSV: %s", row)
        return 0
    ws = worksheet("Log", LOG_HEADERS)
    resp = ws.append_row([str(v) for v in row], value_input_option="RAW", insert_data_option="INSERT_ROWS")
    rng = resp.get("updates", {}).get("updatedRange", "")  # e.g. "Log!A12:K12"
    m = re.search(r"![A-Z]+(\d+)", rng)
    return int(m.group(1)) if m else 0


def stamp_rows(row_numbers: list[int], value: str):
    if not row_numbers or not ENABLED:
        return
    ws = worksheet("Log", LOG_HEADERS)
    cells = [gspread.Cell(r, HOD_NOTIFIED_COL, value) for r in row_numbers]
    ws.update_cells(cells, value_input_option="RAW")


def read_log() -> list[tuple[int, list[str]]]:
    """All Log rows as (row_number, padded values)."""
    if not ENABLED:
        return []
    rows = worksheet("Log", LOG_HEADERS).get_all_values()
    out = []
    for i, r in enumerate(rows[1:], start=2):
        out.append((i, (r + [""] * len(LOG_HEADERS))[: len(LOG_HEADERS)]))
    return out


# ---------------- Month tabs ("Dec 26") ----------------
def month_title(d) -> str:
    return f"{d:%b %y}"


def read_month(title: str) -> list[list[str]]:
    """Rows of a month tab (padded), [] if the tab doesn't exist. Doesn't create the tab."""
    if not ENABLED:
        return []
    try:
        ws = _ws.get(title) or spreadsheet().worksheet(title)
    except gspread.WorksheetNotFound:
        return []
    _ws[title] = ws
    return [(r + [""] * len(MONTH_HEADERS))[: len(MONTH_HEADERS)] for r in ws.get_all_values()[1:]
            if any(x.strip() for x in r)]


def upsert_month_row(values: list[str], emp: Employee, other_issue: bool):
    """Write an employee's day row in the month tab (created on first use). The day row (everything except
    Other issue) is replaced if it exists; an Other issue row is always added as a new row."""
    if not ENABLED:
        return
    title = month_title(date.fromisoformat(values[MCOL["Date"]]))
    ws = worksheet(title, MONTH_HEADERS)
    row_no = None
    if not other_issue:
        for n, r in enumerate(ws.get_all_values()[1:], start=2):
            r = (r + [""] * len(MONTH_HEADERS))[: len(MONTH_HEADERS)]
            if (r[MCOL["Date"]] == values[MCOL["Date"]] and r[MCOL["Type"]] != OTHER_ISSUE
                    and same_person(r[MCOL["Emp ID"]], r[MCOL["Name"]], emp)):
                row_no = n
                break
    if row_no:
        ws.update([values], f"A{row_no}", value_input_option="RAW")
    else:
        ws.append_row(values, value_input_option="RAW", insert_data_option="INSERT_ROWS")


def sheet_url(title: str = "") -> str:
    base = f"https://docs.google.com/spreadsheets/d/{config.GOOGLE_SHEET_ID}/edit"
    ws = _ws.get(title)
    return f"{base}#gid={ws.id}" if ws else base
