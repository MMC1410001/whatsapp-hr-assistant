"""Intro WhatsApp message to new employees.

Every minute the Employees tab is read. An active employee whose "Intro sent" cell is empty, or holds a different
phone number (number changed), gets config.INTRO_TEMPLATE once they have been in the tab for INTRO_DELAY_MINUTES.
The cell then says "Sent <time> (<phone>)". If Meta later reports the message as failed, or sending fails 3 times,
it says "Failed <reason> <time> (<phone>)". HR can clear the cell to send it again.
"""
import logging
import re
import threading
import time
from datetime import datetime

import config
import store
import whatsapp_client as wa

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
_lock = threading.Lock()
_first_seen: dict[str, float] = {}           # phone (last 10) -> when first seen without an intro
_attempts: dict[str, int] = {}               # phone -> failed send attempts
_sent: dict[str, tuple[str, float]] = {}     # message id -> (phone, sent at), to match Meta's failed statuses
_unwritten: dict[str, str] = {}              # phone -> "Intro sent" value not yet written (never send twice)


def _write(emp: store.Employee, phone: str, value: str):
    """Write the cell; if that fails, keep the value and retry next run instead of sending again."""
    try:
        ok = store.set_intro(emp.row_no, phone, value)
    except Exception:
        log.exception("Writing Intro sent for %s failed", phone)
        ok = False
    if ok:
        _unwritten.pop(phone, None)
    else:
        _unwritten[phone] = value


def _stamp(text: str, phone10: str) -> str:
    return f"{text} {datetime.now(config.TZ):%Y-%m-%d %H:%M} ({phone10})"


def _cell_phone(value: str) -> str:
    m = re.search(r"\((\d{10})\)\s*$", value or "")
    return m.group(1) if m else ""


def needs_intro(emp: store.Employee) -> bool:
    phone = store.last10(emp.phone)
    if not emp.active or len(phone) != 10:
        return False
    v = emp.intro_sent.strip()
    if not v:
        return True
    cell_phone = _cell_phone(v)
    return bool(cell_phone) and cell_phone != phone  # number changed since the last intro


def to_wa_number(phone: str) -> str:
    """Sheet phone -> WhatsApp number (10-digit Indian numbers get 91)."""
    digits = re.sub(r"\D", "", phone)
    return "91" + digits if len(digits) == 10 else digits


def run():
    """Scheduled every minute."""
    if not config.INTRO_TEMPLATE or not store.ENABLED:
        return
    with _lock:
        emps = store._employees(force=True)[0]
        waiting = set()
        for emp in emps:
            phone = store.last10(emp.phone)
            if phone in _unwritten:  # already sent / failed; only the cell is missing
                _write(emp, phone, _unwritten[phone])
                continue
            if not needs_intro(emp):
                continue
            waiting.add(phone)
            first = _first_seen.setdefault(phone, time.time())
            if time.time() - first < config.INTRO_DELAY_MINUTES * 60:
                continue
            msg_id, err = wa.send_template(to_wa_number(emp.phone), config.INTRO_TEMPLATE, emp.first_name)
            if msg_id:
                log.info("Intro sent to %s (%s), row %s, message %s", emp.name, phone, emp.row_no, msg_id)
                _sent[msg_id] = (phone, time.time())
                _write(emp, phone, _stamp("Sent", phone))
                _first_seen.pop(phone, None)
                _attempts.pop(phone, None)
                continue
            _attempts[phone] = _attempts.get(phone, 0) + 1
            log.error("Intro to %s (%s) failed, attempt %d: %s", emp.name, phone, _attempts[phone], err)
            if _attempts[phone] >= MAX_ATTEMPTS:
                _write(emp, phone, _stamp(f"Failed: {err[:80]}", phone))
                _first_seen.pop(phone, None)
                _attempts.pop(phone, None)
        for phone in set(_first_seen) - waiting:  # removed / deactivated / handled by HR meanwhile
            _first_seen.pop(phone, None)
        for mid, (_, at) in list(_sent.items()):  # failed statuses arrive within minutes; keep a day
            if time.time() - at > 86400:
                _sent.pop(mid, None)


def handle_status(status: dict):
    """Webhook status for a message. Only a 'failed' status for an intro we sent is recorded."""
    if status.get("status") != "failed" or status.get("id") not in _sent:
        return
    with _lock:
        phone, _ = _sent.pop(status["id"])
        err = (status.get("errors") or [{}])[0]
        reason = f"{err.get('code', '')} {err.get('title', '')}".strip() or "unknown"
        log.error("Intro to %s was not delivered: %s", phone, reason)
        value = _stamp(f"Failed: {reason[:80]}", phone)
        emp = next((e for e in store._employees(force=True)[0] if store.last10(e.phone) == phone), None)
        if emp:
            _write(emp, phone, value)
        else:
            _unwritten[phone] = value
