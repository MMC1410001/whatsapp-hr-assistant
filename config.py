"""All settings. Every value can be overridden from .env (single-line settings, per spec)."""
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _csv(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


# --- WhatsApp Cloud API ---
GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v21.0")
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
WHATSAPP_ACCESS_TOKEN = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "")
WABA_ID = os.getenv("WABA_ID", "")
WEBHOOK_VERIFY_TOKEN = os.getenv("WEBHOOK_VERIFY_TOKEN", "")
APP_SECRET = os.getenv("APP_SECRET", "")
FLOW_ID = os.getenv("FLOW_ID", "").strip()  # single-screen attendance form (flow/attendance.json)
FLOW_MODE = os.getenv("FLOW_MODE", "published").strip().lower()  # "draft" to test before publishing

# --- Intro message to new employees (intro.py) ---
# Approved template, sent 5 minutes after a new employee appears in the Employees tab. Its placeholder is filled
# with the first name. MARKETING templates go through the Marketing Messages API, others through the normal API.
# Empty = feature off.
INTRO_TEMPLATE = os.getenv("INTRO_TEMPLATE", "employee_intro").strip()
INTRO_DELAY_MINUTES = int(os.getenv("INTRO_DELAY_MINUTES", "5"))

# --- Shared secret for /admin/* ---
API_SECRET = os.getenv("API_SECRET", "")

# --- Google Sheet ---
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "./service_account.json")
GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "")
EMPLOYEE_CACHE_SECONDS = int(os.getenv("EMPLOYEE_CACHE_SECONDS", "300"))
FALLBACK_LOG_FILE = os.getenv("FALLBACK_LOG_FILE", "./data/submissions.csv")  # used when no GOOGLE_SHEET_ID

# --- Email (Google Workspace SMTP: smtp.gmail.com + app password, or smtp-relay.gmail.com) ---
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
MAIL_FROM = os.getenv("MAIL_FROM", SMTP_USER)
MAIL_FROM_NAME = os.getenv("MAIL_FROM_NAME", "Attendance Bot")
HR_EMAILS = _csv("HR_EMAILS")

# --- Daily Brew: every day at 9:00 AM the latest article's title is sent to everyone with "Daily Brew" = Yes ---
BREW_TEMPLATE = os.getenv("BREW_TEMPLATE", "daily_brew")   # empty = off; placeholders {{name}} and {{title}}
BREW_URL = os.getenv("BREW_URL", "https://api.example.com/api/trpc/article.latest")
BREW_REPORT_TO = _csv("BREW_REPORT_TO")                     # summary / error email after each run
BREW_TIME = (9, 0)

# Numbers that get the whole company's status (not just their team) when they send "status" (last 10 digits used)
STATUS_ALL_PHONES = _csv("STATUS_ALL_PHONES")

# --- Schedule (IST) ---
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))
ENABLE_SCHEDULER = os.getenv("ENABLE_SCHEDULER", "true").lower() == "true"
DAILY_REPORT = (21, 0)      # every day 9:00 PM: today's entries
WEEKLY_REPORT = (21, 5)     # Saturday 9:05 PM (after the daily report): Monday to Saturday
MONTHLY_REPORT = (21, 30)   # last day of the month 9:30 PM: the whole month

# --- Report types ---
# All reports are for today only.
# label: stored in the Log "Type" column
# title: shown in the WhatsApp form, confirmation and month tab
# time: label of the time field (None = no time)
# instant: HODs and HR are emailed as soon as it is reported (otherwise only in the 9 PM report)
TYPES = {
    "late": {"label": "Late", "title": "Late arrival", "time": "Arrival time",
             "reason_required": False, "instant": True},
    "early_leave": {"label": "Early leave", "title": "Early leave", "time": "Leaving time",
                    "reason_required": False, "instant": True},
    "absent": {"label": "Absent", "title": "Absent", "time": None,
               "reason_required": True, "instant": True, "duration": True},
    "comp_off": {"label": "Comp off", "title": "Comp off", "time": None,
                 "reason_required": False, "instant": True},
    "other": {"label": "Other issue", "title": "Other issue", "subject": "Issue", "time": None,
              "reason_required": True, "instant": True},
}

# Old form values still accepted (a form sent earlier today that still shows "Work from home")
TYPE_ALIASES = {"wfh": "comp_off"}

# Absent: full or half day (stored in the Log "Time" column, which Absent doesn't otherwise use)
DURATIONS = {"full": "Full day", "half": "Half day"}

# --- Working-day rules ---
LATE_AFTER = "10:00"        # late arrival = arriving after this (10:01 onwards)
FULL_DAY_MINUTES = 8 * 60   # Late + Early leave: hours from arrival to leaving
ABSENT_BELOW_MINUTES = 4 * 60 + 30   #   under 4.5 h -> Absent
HALF_DAY_BELOW_MINUTES = 6 * 60      #   4.5 to under 6 h -> Half day; 6 to under 8 h -> Late arrival, Early leave
EARLY_ABSENT_BEFORE = "14:00"   # Early leave without Late: before 2:00 PM -> Absent
EARLY_HALF_UNTIL = "15:30"      #   2:00 to 3:30 PM -> Half day, Early leave; after 3:30 PM -> Early leave

# --- Privacy policy page (/privacy) ---
COMPANY_NAME = os.getenv("COMPANY_NAME", "acmefinance")
PRIVACY_CONTACT_EMAIL = os.getenv("PRIVACY_CONTACT_EMAIL", "")
PRIVACY_RETENTION = os.getenv("PRIVACY_RETENTION", "the period set by HR policy")
PRIVACY_UPDATED = os.getenv("PRIVACY_UPDATED", "17 November 2026")
WHATSAPP_DISPLAY_NUMBER = os.getenv("WHATSAPP_DISPLAY_NUMBER", "+91 90000 00000")

UNREGISTERED_MSG = "Your number isn't registered with the acmefinance HR bot. Please contact HR."
