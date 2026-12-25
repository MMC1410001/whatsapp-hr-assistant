"""Create / update / check / publish the attendance WhatsApp Flow via the Graph API.

Usage:
  python create_flow.py create ["name"]     # create draft flow + upload flow/attendance.json; prints FLOW_ID
                                            # (name must be unique per WABA; default "Attendance Report")
  python create_flow.py update              # re-upload JSON to the DRAFT flow in FLOW_ID (.env)
  python create_flow.py check               # status + validation errors of FLOW_ID
  python create_flow.py publish             # publish FLOW_ID (a published flow can't be edited)
  python create_flow.py delete <FLOW_ID>    # delete a DRAFT flow (e.g. old per-type flows)
"""
import json
import sys

import requests

import config
from flow_builder import FLOW_FILE, write

HEADERS = {"Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}"}


def _check(r: requests.Response) -> dict:
    data = r.json() if r.content else {}
    if r.status_code >= 400:
        sys.exit(f"Error {r.status_code}: {json.dumps(data, indent=2)}")
    return data


def _flow_id() -> str:
    if not config.FLOW_ID:
        sys.exit("FLOW_ID is not set in .env")
    return config.FLOW_ID


def upload(flow_id: str):
    r = requests.post(
        f"{config.GRAPH_URL}/{flow_id}/assets",
        headers=HEADERS,
        data={"name": "flow.json", "asset_type": "FLOW_JSON"},
        files={"file": ("flow.json", FLOW_FILE.read_bytes(), "application/json")},
        timeout=30,
    )
    errors = _check(r).get("validation_errors") or []
    print("Validation errors:\n" + json.dumps(errors, indent=2) if errors else "Uploaded, no validation errors.")


def create(name: str = "Attendance Report"):
    if not config.WABA_ID:
        sys.exit("Set WABA_ID in .env")
    r = requests.post(
        f"{config.GRAPH_URL}/{config.WABA_ID}/flows",
        headers=HEADERS,
        data={"name": name, "categories": json.dumps(["OTHER"])},
        timeout=30,
    )
    fid = _check(r)["id"]
    upload(fid)
    print(f"\nAdd to .env:\nFLOW_ID={fid}")


def check():
    r = requests.get(f"{config.GRAPH_URL}/{_flow_id()}", headers=HEADERS, timeout=30,
                     params={"fields": "id,name,status,json_version,validation_errors"})
    print(json.dumps(_check(r), indent=2))


def publish():
    _check(requests.post(f"{config.GRAPH_URL}/{_flow_id()}/publish", headers=HEADERS, timeout=30))
    print("Published.")


def delete(flow_id: str):
    _check(requests.delete(f"{config.GRAPH_URL}/{flow_id}", headers=HEADERS, timeout=30))
    print(f"Deleted {flow_id}")


if __name__ == "__main__":
    write()  # always upload what config.TYPES defines
    cmd, arg = (sys.argv[1] if len(sys.argv) > 1 else ""), (sys.argv[2] if len(sys.argv) > 2 else None)
    if cmd == "create":
        create(arg or "Attendance Report")
    elif cmd == "update":
        upload(_flow_id())
    elif cmd == "check":
        check()
    elif cmd == "publish":
        publish()
    elif cmd == "delete" and arg:
        delete(arg)
    else:
        sys.exit(__doc__)
