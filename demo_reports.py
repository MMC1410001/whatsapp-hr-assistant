"""Send the daily / weekly / monthly report now, to chosen HODs only (to check the format / for a demo).
HR and employees are not emailed.

  python demo_reports.py --hod Manan --hod Ehsaas                     # daily + weekly + monthly
  python demo_reports.py --hod Manan --report daily --date 2026-12-01
  python demo_reports.py --hod Manan --report monthly --month 2026-12

On the server:
  sudo docker compose exec attendance-bot python demo_reports.py --hod Manan

--hod matches the "HOD Name" column (full name or first name, any case); mail goes to that HOD's "HOD Email".
Reports read the month tab ("Dec 26"), exactly like the scheduled ones.
"""
import argparse
import logging
import os
import sys

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

import attendance  # noqa: E402
import store  # noqa: E402


def find_hods(names: list[str]) -> dict[str, str]:
    """{hod email: hod name} for the given names."""
    store._employees(force=True)
    pairs = {(email, name) for e in store.all_employees() for name, email in zip(e.hod_names, e.hod_emails)}
    found = {}
    for want in names:
        w = want.strip().lower()
        hits = {email: name for email, name in pairs if w in (name.lower(), name.split()[0].lower())}
        if not hits:
            print(f"No HOD named '{want}' in the Employees tab (HOD Name column).")
        elif len(hits) > 1:
            print(f"'{want}' matches more than one HOD: {hits}. Use the full name.")
        else:
            found.update(hits)
    return found


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--hod", action="append", required=True, help="HOD name, repeat for more HODs")
    p.add_argument("--report", choices=["daily", "weekly", "monthly", "all"], default="all")
    p.add_argument("--date", help="YYYY-MM-DD for daily / weekly (default: today)")
    p.add_argument("--month", help="YYYY-MM for monthly (default: this month)")
    a = p.parse_args()
    if not store.ENABLED:
        sys.exit("GOOGLE_SHEET_ID is not set.")
    hods = find_hods(a.hod)
    if not hods:
        sys.exit(1)
    day, only = attendance.parse_iso(a.date), set(hods)
    runs = {"daily": lambda: attendance.run_daily(day, only), "weekly": lambda: attendance.run_weekly(day, only),
            "monthly": lambda: attendance.run_monthly(a.month, only)}
    for name, run in runs.items():
        if a.report in (name, "all"):
            res = run()
            for email, hod in hods.items():
                state = "sent" if email in res["hods_emailed"] else "no entries for their team, nothing sent"
                print(f"{name:8}| {hod} <{email}> {res['period']}: {state}")
