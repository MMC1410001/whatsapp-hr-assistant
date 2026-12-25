import logging
import re
import time
import uuid
from datetime import datetime, timedelta

import requests

import config
from flow_builder import SCREEN_ID

log = logging.getLogger(__name__)


def _post(payload: dict) -> dict | None:
    url = f"{config.GRAPH_URL}/{config.PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}"}
    body = {"messaging_product": "whatsapp", **payload}
    try:
        r = requests.post(url, json=body, headers=headers, timeout=20)
        if r.status_code >= 400:
            log.error("WhatsApp API error %s: %s", r.status_code, r.text)
            return None
        return r.json()
    except requests.RequestException as e:
        log.error("WhatsApp API request failed: %s", e)
        return None


_templates: dict[str, tuple[float, dict | None]] = {}


def template_info(name: str) -> dict | None:
    """Approved template's category, language and placeholder names (cached for an hour). None if not found."""
    cached = _templates.get(name)
    if cached and time.time() - cached[0] < 3600:
        return cached[1]
    info = None
    try:
        r = requests.get(f"{config.GRAPH_URL}/{config.WABA_ID}/message_templates", timeout=20,
                         headers={"Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}"},
                         params={"name": name, "fields": "name,status,language,category,parameter_format,components"})
        for t in r.json().get("data", []):
            if t.get("name") == name and t.get("status") == "APPROVED":
                body = next((c.get("text", "") for c in t.get("components", []) if c.get("type") == "BODY"), "")
                info = {"category": t.get("category", ""), "language": t.get("language", "en"),
                        "named": t.get("parameter_format") == "NAMED",
                        "params": re.findall(r"\{\{\s*([^}\s]+)\s*\}\}", body)}
                break
    except (requests.RequestException, ValueError) as e:
        log.error("Template lookup failed for %s: %s", name, e)
        return cached[1] if cached else None
    if not info:
        log.error("Template %s not found or not approved", name)
    _templates[name] = (time.time(), info)
    return info


def send_template(to: str, name: str, value: str | dict[str, str]) -> tuple[str, str]:
    """Send an approved template. `value`: one text for every placeholder, or {placeholder name: text}.
    Returns (message id, '') or ('', error). MARKETING templates go through the Marketing Messages API."""
    info = template_info(name)
    if not info:
        return "", f"template {name} not found or not approved"
    values = value if isinstance(value, dict) else {}
    missing = [p for p in info["params"] if values and p not in values]
    if missing:
        return "", f"no value for placeholder(s) {', '.join(missing)} of template {name}"
    params = [{"type": "text", "text": values.get(p, value) if values else value,
               **({"parameter_name": p} if info["named"] else {})}
              for p in info["params"]]
    endpoint = "marketing_messages" if info["category"] == "MARKETING" else "messages"
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "template",
            "template": {"name": name, "language": {"code": info["language"]},
                         **({"components": [{"type": "body", "parameters": params}]} if params else {})}}
    try:
        r = requests.post(f"{config.GRAPH_URL}/{config.PHONE_NUMBER_ID}/{endpoint}", json=body, timeout=20,
                          headers={"Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}"})
        data = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as e:
        return "", f"request failed: {e}"
    if r.status_code >= 400:
        err = data.get("error", {})
        return "", f"{err.get('code', r.status_code)} {err.get('message', '')}".strip()
    return (data.get("messages") or [{}])[0].get("id", ""), ""


def send_text(to: str, text: str):
    return _post({"recipient_type": "individual", "to": to, "type": "text", "text": {"body": text[:4096]}})


def mark_read(message_id: str):
    return _post({"status": "read", "message_id": message_id})


def flow_data() -> dict:
    """Today's date and the current time (12-hour + AM/PM), passed into the form when it is sent."""
    now = datetime.now(config.TZ)
    today = now.date()
    data = {
        "today": today.isoformat(),
        "today_label": f"Date: Today, {today:%a} {today.day} {today:%b}",
    }
    for key, t in config.TYPES.items():
        if t["time"]:
            hhmm = f"{now:%H:%M}"
            if key == "late":  # late arrival is after 10:00; start from 10:01 if it's earlier
                hhmm = max(hhmm, (datetime.strptime(config.LATE_AFTER, "%H:%M") + timedelta(minutes=1)).strftime("%H:%M"))
            h, m = int(hhmm[:2]), hhmm[3:]
            data[f"{key}_hour"], data[f"{key}_minute"] = str(h % 12 or 12), m
            data[f"{key}_ampm"] = "AM" if h < 12 else "PM"
    return data


def send_flow(to: str, first_name: str = "", body: str = ""):
    """Send the attendance form."""
    if not config.FLOW_ID:
        log.error("FLOW_ID not set in .env")
        return send_text(to, "Sorry, the attendance form isn't available yet. Please contact HR.")
    parameters = {
        "flow_message_version": "3",
        "flow_token": f"attendance:{uuid.uuid4().hex[:12]}",
        "flow_id": config.FLOW_ID,
        "flow_cta": "Report now",
        "flow_action": "navigate",
        "flow_action_payload": {"screen": SCREEN_ID, "data": flow_data()},
    }
    if config.FLOW_MODE == "draft":
        parameters["mode"] = "draft"
    text = body or (f"Hi {first_name} 👋" if first_name else "Hi 👋") + \
        "\nNeed to report late arrival, early leave, absence, comp off or an issue? Tap below."
    return _post({
        "recipient_type": "individual",
        "to": to,
        "type": "interactive",
        "interactive": {
            "type": "flow",
            "body": {"text": text},
            "action": {"name": "flow", "parameters": parameters},
        },
    })
