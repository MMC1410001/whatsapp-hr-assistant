"""Generates the attendance Flow JSON: flow/attendance.json (from config.TYPES).

Two screens, no data endpoint:
  TYPE    -> employee picks what to report
  DETAILS -> only the fields for that type (Switch on the chosen type)
Every report is for today. Today's date and the current time (hour, minute, AM/PM) are passed in when the form
is sent (whatsapp_client.flow_data); "sent_on" comes back on Submit so a form from an earlier day can be caught.

Run:  python flow_builder.py
"""
import json
from pathlib import Path

import config

FLOW_FILE = Path(__file__).parent / "flow" / "attendance.json"
SCREEN_ID = "TYPE"  # first screen, used by whatsapp_client.send_flow

REASON_MAX = 300
CAPTIONS = {"late": f"After {int(config.LATE_AFTER[:2]) % 12 or 12}:{config.LATE_AFTER[3:]} AM"}


def time_keys() -> list[str]:
    return [k for k, t in config.TYPES.items() if t["time"]]


def _time_fields(key: str) -> list[dict]:
    """Hour + minute boxes and an AM/PM dropdown, pre-filled with the current time (editable)."""
    t = config.TYPES[key]
    fields = [{"type": "TextSubheading", "text": t["time"]}]
    if key in CAPTIONS:
        fields.append({"type": "TextCaption", "text": CAPTIONS[key]})
    return fields + [
        {"type": "TextInput", "name": f"{key}_hour", "label": "Hour (1-12)", "input-type": "number",
         "required": True, "max-chars": 2, "init-value": f"${{data.{key}_hour}}"},
        {"type": "TextInput", "name": f"{key}_minute", "label": "Minute", "input-type": "number",
         "required": True, "max-chars": 2, "init-value": f"${{data.{key}_minute}}"},
        {"type": "Dropdown", "name": f"{key}_ampm", "label": "AM or PM", "required": True,
         "init-value": f"${{data.{key}_ampm}}",
         "data-source": [{"id": "AM", "title": "AM"}, {"id": "PM", "title": "PM"}]},
    ]


def _case(key: str) -> list[dict]:
    t = config.TYPES[key]
    children: list[dict] = [{"type": "TextHeading", "text": t["title"]},
                            {"type": "TextBody", "text": "${data.today_label}"}]
    payload = {"type": key, "sent_on": "${data.today}"}

    if t.get("duration"):
        children.append({"type": "Dropdown", "name": f"{key}_duration", "label": "Full or half day", "required": True,
                         "init-value": "full",
                         "data-source": [{"id": k, "title": v} for k, v in config.DURATIONS.items()]})
        payload["duration"] = f"${{form.{key}_duration}}"

    if t["time"]:
        children += _time_fields(key)
        for f in ("hour", "minute", "ampm"):
            payload[f] = f"${{form.{key}_{f}}}"

    children.append({"type": "TextArea", "name": f"{key}_reason", "max-length": REASON_MAX,
                     "required": t["reason_required"],
                     "label": "Describe the issue" if key == "other" else "Reason"})  # WhatsApp adds "(optional)"
    payload["reason"] = f"${{form.{key}_reason}}"

    children.append({"type": "Footer", "label": "Submit", "on-click-action": {"name": "complete", "payload": payload}})
    return children


def build() -> dict:
    data_schema = {
        "today": {"type": "string", "__example__": "2026-12-01"},
        "today_label": {"type": "string", "__example__": "Date: Today, Tue 1 Dec"},
    }
    for k in time_keys():  # pre-filled time per type
        data_schema[f"{k}_hour"] = {"type": "string", "__example__": "11"}
        data_schema[f"{k}_minute"] = {"type": "string", "__example__": "05"}
        data_schema[f"{k}_ampm"] = {"type": "string", "__example__": "AM"}
    passthrough = {name: f"${{data.{name}}}" for name in data_schema}
    type_screen = {
        "id": SCREEN_ID,
        "title": "Report attendance",
        "data": data_schema,
        "layout": {"type": "SingleColumnLayout", "children": [
            {"type": "RadioButtonsGroup", "name": "type", "label": "What would you like to report?", "required": True,
             "data-source": [{"id": k, "title": t["title"]} for k, t in config.TYPES.items()]},
            {"type": "Footer", "label": "Next", "on-click-action": {
                "name": "navigate", "next": {"type": "screen", "name": "DETAILS"},
                "payload": {"type": "${form.type}", **passthrough}}},
        ]},
    }
    details_screen = {
        "id": "DETAILS",
        "title": "Details",
        "terminal": True,
        "success": True,
        "data": {"type": {"type": "string", "__example__": "late"}, **data_schema},
        "layout": {"type": "SingleColumnLayout", "children": [
            {"type": "Switch", "value": "${data.type}", "cases": {k: _case(k) for k in config.TYPES}},
        ]},
    }
    return {"version": "6.3", "screens": [type_screen, details_screen]}


def write():
    FLOW_FILE.parent.mkdir(exist_ok=True)
    FLOW_FILE.write_text(json.dumps(build(), indent=2), encoding="utf-8")


if __name__ == "__main__":
    write()
    print(f"Wrote {FLOW_FILE}")
