"""Daily Brew: every day at 9:00 AM the latest article's title is sent on WhatsApp (config.BREW_TEMPLATE,
placeholders {{name}} = first name and {{title}}) to everyone in the Employees tab with "Daily Brew" = Yes.

- Sent only if the site's latest article is published and dated today; otherwise nothing goes out.
- Each article is sent once per person: who has received it is kept in ./data/daily_brew.json, so a restart or a
  second run doesn't send again (it only sends to anyone missed, e.g. after a crash halfway).
- A summary (or the error) is emailed to config.BREW_REPORT_TO after every run.
"""
import html
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

import requests

import config
import intro
import mailer
import store
import whatsapp_client as wa

log = logging.getLogger(__name__)

STATE_FILE = Path(config.FALLBACK_LOG_FILE).parent / "daily_brew.json"
_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(config.TZ)


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(STATE_FILE)


def latest_article() -> dict:
    """{'id', 'title', 'date' (YYYY-MM-DD), 'published'} of the site's latest article. Raises on any problem."""
    r = requests.get(config.BREW_URL, timeout=30)
    r.raise_for_status()
    a = r.json()["result"]["data"]["json"]
    title = str(a.get("title") or "").strip()
    if not a.get("id") or not title:
        raise ValueError(f"article has no id or title: {str(a)[:200]}")
    return {"id": a["id"], "title": title, "date": str(a.get("publishDate") or "")[:10],
            "published": bool(a.get("isPublished"))}


def recipients() -> list[store.Employee]:
    """Everyone with Daily Brew = Yes (one per phone number)."""
    out, seen = [], set()
    for e in store.all_employees():
        p = store.last10(e.phone)
        if e.daily_brew and len(p) == 10 and p not in seen:
            seen.add(p)
            out.append(e)
    return out


def _email(subject: str, body_html: str):
    if config.BREW_REPORT_TO:
        mailer.send(config.BREW_REPORT_TO, subject, mailer.wrap(body_html))
    else:
        log.warning("BREW_REPORT_TO not set; summary not emailed: %s", subject)


def run(force: bool = False) -> dict:
    """Scheduled at 9:00 AM. force=True sends again to everyone, even if they already got this article."""
    if not config.BREW_TEMPLATE:
        return {"status": "off"}
    with _lock:
        today = _now().date().isoformat()
        try:
            art = latest_article()
        except Exception as e:
            log.exception("Daily Brew: could not read the latest article")
            _email(f"Daily Brew NOT sent | {today}: site error",
                   f"<p>Hi,</p><p>The Daily Brew was not sent: the latest article couldn't be read from "
                   f"{html.escape(config.BREW_URL)}.</p><p>Error: {html.escape(str(e)[:500])}</p>")
            return {"status": "site error", "error": str(e)}

        if not art["published"] or art["date"] != today:
            log.info("Daily Brew: no new article today (latest: %r, %s, published %s)",
                     art["title"], art["date"], art["published"])
            _email(f"Daily Brew NOT sent | {today}: no new article",
                   f"<p>Hi,</p><p>The Daily Brew was not sent: there's no published article dated today.</p>"
                   f"<p>Latest article: <b>{html.escape(art['title'])}</b> (dated {html.escape(art['date'] or '-')}, "
                   f"published: {'yes' if art['published'] else 'no'}).</p>")
            return {"status": "no new article", "latest": art}

        state = _load_state()
        if state.get("article_id") != art["id"] or force:
            state = {"article_id": art["id"], "title": art["title"], "date": today, "sent": []}
        done = set(state["sent"])
        todo = [e for e in recipients() if store.last10(e.phone) not in done]
        if not todo:
            log.info("Daily Brew: %r already sent to everyone", art["title"])
            return {"status": "already sent", "article": art, "sent_before": len(done)}

        ok, failed = 0, []
        for e in todo:
            p = store.last10(e.phone)
            mid, err = wa.send_template(intro.to_wa_number(e.phone), config.BREW_TEMPLATE,
                                        {"name": e.first_name, "title": art["title"]})
            if mid:
                ok += 1
                state["sent"].append(p)
                _save_state(state)  # after every send: a crash never causes a second send
            else:
                failed.append((e.name, p, err))
                log.error("Daily Brew to %s (%s) failed: %s", e.name, p, err)
            time.sleep(0.2)
        log.info("Daily Brew %r: %d sent, %d failed (%d had it already)", art["title"], ok, len(failed), len(done))

        body = (f"<p>Hi,</p><p>Today's Daily Brew: <b>{html.escape(art['title'])}</b></p>"
                f"<p>Sent: {ok}" + (f" (plus {len(done)} earlier)" if done else "") + f". Failed: {len(failed)}.</p>")
        if failed:
            body += mailer.table(["Name", "Phone", "Error"], [list(f) for f in failed])
        _email(f"Daily Brew sent | {today}: {ok} sent, {len(failed)} failed", body)
        return {"status": "sent", "article": art, "sent": ok, "failed": failed, "sent_before": len(done)}
