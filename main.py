import hashlib
import hmac
import html
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse

import attendance
import config
import daily_brew
import intro
import store
import whatsapp_client as wa

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("attendance-bot")

scheduler = BackgroundScheduler(timezone=config.TZ)


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.ensure_tabs()
    if config.ENABLE_SCHEDULER and store.ENABLED:
        h, m = config.DAILY_REPORT
        scheduler.add_job(attendance.run_daily, CronTrigger(hour=h, minute=m, timezone=config.TZ),
                          id="daily", misfire_grace_time=2 * 3600, coalesce=True)
        h, m = config.WEEKLY_REPORT
        scheduler.add_job(attendance.run_weekly, CronTrigger(day_of_week="sat", hour=h, minute=m, timezone=config.TZ),
                          id="weekly", misfire_grace_time=2 * 3600, coalesce=True)
        h, m = config.MONTHLY_REPORT
        scheduler.add_job(attendance.run_monthly, CronTrigger(day="last", hour=h, minute=m, timezone=config.TZ),
                          id="monthly", misfire_grace_time=2 * 3600, coalesce=True)
        if config.INTRO_TEMPLATE:
            scheduler.add_job(intro.run, IntervalTrigger(minutes=1), id="intro", max_instances=1, coalesce=True)
        if config.BREW_TEMPLATE:
            h, m = config.BREW_TIME
            scheduler.add_job(daily_brew.run, CronTrigger(hour=h, minute=m, timezone=config.TZ),
                              id="daily_brew", misfire_grace_time=2 * 3600, coalesce=True)
        scheduler.start()
        log.info("Scheduler started: %s", [str(j.next_run_time) for j in scheduler.get_jobs()])
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Attendance Bot", lifespan=lifespan)

# Meta can redeliver webhooks (also after a container restart); skip message IDs already handled.
# Stored in ./data (a mounted volume) so the list survives restarts.
_SEEN_DB = Path(config.FALLBACK_LOG_FILE).parent / "seen_messages.db"
_seen_lock = threading.Lock()
STALE_SECONDS = 120  # a "Hi" older than this is not answered with a new form
STATUS_WORDS = {"status", "team status"}  # typed by an HOD -> today's team status


def _seen_conn() -> sqlite3.Connection:
    _SEEN_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_SEEN_DB)
    conn.execute("CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY, at REAL)")
    return conn


def _already_seen(msg_id: str) -> bool:
    with _seen_lock:
        conn = _seen_conn()
        try:
            with conn:
                if conn.execute("SELECT 1 FROM seen WHERE id = ?", (msg_id,)).fetchone():
                    return True
                conn.execute("INSERT INTO seen VALUES (?, ?)", (msg_id, time.time()))
                conn.execute("DELETE FROM seen WHERE at < ?", (time.time() - 7 * 86400,))
            return False
        finally:
            conn.close()


def _check_key(request: Request):
    key = request.query_params.get("key", "")
    if not config.API_SECRET or not hmac.compare_digest(key, config.API_SECRET):
        raise HTTPException(status_code=403, detail="Forbidden")


def _split(text: str, limit: int = 4000) -> list[str]:
    """Split a long reply on line breaks into WhatsApp-sized messages (max 4096 characters each)."""
    parts, cur = [], ""
    for line in text.split("\n"):
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line[:limit]
        else:
            cur = f"{cur}\n{line}" if cur else line[:limit]
    return parts + [cur] if cur else parts


def _finish_submission(result: dict):
    """Send the instant HOD email (if any) after the employee reply has gone out."""
    instant = result.pop("_instant", None)
    if instant:
        attendance.send_instant_alert(*instant)


# ---------------- WhatsApp ----------------
def handle_message(msg: dict, wa_name: str = ""):
    wa_id, msg_id = msg.get("from", ""), msg.get("id", "")
    if _already_seen(msg_id):
        return
    wa.mark_read(msg_id)

    emp = store.find_employee(phone=wa_id, wa_name=wa_name)
    is_emp = bool(emp and emp.active)
    _, team = store.hod_team(wa_id)  # non-empty = this number is in someone's "HOD Phone"
    company = store.last10(wa_id) in {store.last10(p) for p in config.STATUS_ALL_PHONES}
    if company:  # whole-company status
        team = [e for e in store.all_employees() if e.active]
    if not is_emp and not team:
        wa.send_text(wa_id, config.UNREGISTERED_MSG)
        return

    inter = msg.get("interactive", {}) if msg.get("type") == "interactive" else {}

    if inter.get("type") == "nfm_reply":  # Form submitted
        try:
            data = json.loads(inter["nfm_reply"].get("response_json") or "{}")
        except json.JSONDecodeError:
            wa.send_text(wa_id, "Sorry, the form couldn't be read. Please send Hi and try again.")
            return
        # A form sent on an earlier day (or an old version of the form): send today's form instead
        today = attendance.now().date()
        sent_on = attendance.parse_iso(data.get("sent_on"))
        if sent_on != today:
            log.info("Old form (%s, sent on %s) submitted by %s: sending today's form", data.get("type"), sent_on, wa_id)
            when = f"from {sent_on:%a} {sent_on.day} {sent_on:%b}" if sent_on else "out of date"
            wa.send_flow(wa_id, body=f"That form was {when}. Here's today's form.")
            return
        time_value = attendance.to_24h(data.get("hour"), data.get("minute"), data.get("ampm"))
        try:
            result = attendance.submit(phone=wa_id, type_=data.get("type", ""), time_value=time_value,
                                       reason=data.get("reason", ""), duration=data.get("duration", ""),
                                       wa_name=wa_name)
        except Exception:
            log.exception("Submission failed for %s", wa_id)
            wa.send_text(wa_id, "Sorry, we couldn't record that right now. Please try again in a few minutes.")
            return
        if result["ok"]:
            wa.send_text(wa_id, result["message"])
            _finish_submission(result)
        elif result["reopen"]:  # validation error: explain and reopen the form
            log.info("Form rejected for %s (%s): %s", wa_id, data.get("type"), result["message"])
            wa.send_flow(wa_id, body=f"{result['message']} Please fill the form again.")
        else:  # not registered / already reported today
            wa.send_text(wa_id, result["message"])
        return

    # Any other message -> open the form (unless it is an old message delivered late)
    age = time.time() - int(msg.get("timestamp") or time.time())
    if age > STALE_SECONDS:
        log.info("Not sending form for message %s: %d s old (late redelivery)", msg_id, age)
        return

    # HODs: "status" -> today's team status. Anything else -> the normal form (HODs are employees too).
    text = (msg.get("text") or {}).get("body", "").strip().lower() if msg.get("type") == "text" else ""
    if team and text in STATUS_WORDS:
        for part in _split(attendance.team_status(team, company=company)):
            wa.send_text(wa_id, part)
    elif is_emp:
        wa.send_flow(wa_id, emp.first_name)
    else:  # HOD who isn't in the Employees list: no form for them
        wa.send_text(wa_id, "Send *status* to get today's team status.")


def handle_message_safe(msg: dict, wa_name: str = ""):
    try:
        handle_message(msg, wa_name)
    except Exception:
        log.exception("Failed to handle message %s from %s", msg.get("id"), msg.get("from"))
        wa.send_text(msg.get("from", ""), "Sorry, something went wrong. Please try again in a few minutes.")


@app.get("/health")
def health():
    return {"status": "ok"}


_PRIVACY_TEMPLATE = (Path(__file__).parent / "privacy.html").read_text(encoding="utf-8")


@app.get("/privacy", response_class=HTMLResponse)
def privacy():
    e = html.escape
    return _PRIVACY_TEMPLATE.format(
        company=e(config.COMPANY_NAME), contact=e(config.PRIVACY_CONTACT_EMAIL or "hr@" + "yourcompany.com"),
        retention=e(config.PRIVACY_RETENTION), updated=e(config.PRIVACY_UPDATED),
        whatsapp_number=e(config.WHATSAPP_DISPLAY_NUMBER),
    )


@app.get("/webhook")
def verify_webhook(request: Request):
    p = request.query_params
    if p.get("hub.mode") == "subscribe" and p.get("hub.verify_token") == config.WEBHOOK_VERIFY_TOKEN:
        return PlainTextResponse(p.get("hub.challenge", ""))
    raise HTTPException(status_code=403, detail="Verification failed")


@app.post("/webhook")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    raw = await request.body()
    if config.APP_SECRET:
        expected = "sha256=" + hmac.new(config.APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "")):
            log.warning("Invalid webhook signature")
            raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        body = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            pnid = value.get("metadata", {}).get("phone_number_id")
            if pnid != config.PHONE_NUMBER_ID:
                log.warning("Skipping webhook for phone_number_id=%s (PHONE_NUMBER_ID in .env is %r)",
                            pnid, config.PHONE_NUMBER_ID)
                continue
            names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for msg in value.get("messages", []):
                log.info("Incoming %s message %s from %s", msg.get("type"), msg.get("id"), msg.get("from"))
                background_tasks.add_task(handle_message_safe, msg, names.get(msg.get("from"), ""))
            for st in value.get("statuses", []):  # delivery reports: only failed intros are recorded
                if st.get("status") == "failed":
                    background_tasks.add_task(intro.handle_status, st)
    return {"status": "received"}  # ACK fast; Meta retries on non-200


# ---------------- Admin (manual runs / re-sends) ----------------
@app.post("/admin/daily")
async def admin_daily(request: Request):
    """?date=YYYY-MM-DD (default: today)"""
    _check_key(request)
    return await run_in_threadpool(attendance.run_daily, attendance.parse_iso(request.query_params.get("date")))


@app.post("/admin/weekly")
async def admin_weekly(request: Request):
    """?date=YYYY-MM-DD: any day in the week (default: this week, Monday to Saturday)"""
    _check_key(request)
    return await run_in_threadpool(attendance.run_weekly, attendance.parse_iso(request.query_params.get("date")))


@app.post("/admin/monthly")
async def admin_monthly(request: Request):
    """?month=YYYY-MM (default: this month)"""
    _check_key(request)
    return await run_in_threadpool(attendance.run_monthly, request.query_params.get("month"))


@app.post("/admin/brew")
async def admin_brew(request: Request):
    """Send today's Daily Brew now (only to people who haven't had it). ?force=1: send to everyone again."""
    _check_key(request)
    return await run_in_threadpool(daily_brew.run, request.query_params.get("force") == "1")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", 8010)))
