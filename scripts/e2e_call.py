"""Real end-to-end PSTN test: a scripted Twilio caller phones the agent number.

  python scripts/e2e_call.py [--script "line1|line2|line3"] [--pause 12] [--no-record]

Uses CALLER_BOT_NUMBER (second Twilio number) to dial TWILIO_PHONE_NUMBER (the
agent). The caller bot reads scripted lines from /test-caller/twiml, waits, then
hangs up. The call is recorded; the recording URL is printed when ready.
Inspect the agent transcript at /api/calls/<CallSid> or the dashboard.
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import envload  # noqa: F401

PUBLIC_URL = (os.environ.get("PUBLIC_URL") or "https://mobtech-voice-production.up.railway.app").rstrip("/")


def api(method, path, data=None):
    sid = os.environ["TWILIO_ACCOUNT_SID"]
    auth = base64.b64encode(f"{os.environ['TWILIO_API_KEY_SID']}:{os.environ['TWILIO_API_KEY_SECRET']}".encode()).decode()
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}{path}", data=body, method=method)
    req.add_header("Authorization", "Basic " + auth)
    if body:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", default="")
    ap.add_argument("--pause", default="12")
    ap.add_argument("--to", default="")
    ap.add_argument("--no-record", action="store_true")
    a = ap.parse_args()

    to = a.to or os.environ["TWILIO_PHONE_NUMBER"]
    frm = os.environ["CALLER_BOT_NUMBER"]
    q = {"p": a.pause}
    if a.script:
        q["s"] = a.script
    url = f"{PUBLIC_URL}/test-caller/twiml?" + urllib.parse.urlencode(q)
    body = {
        "To": to, "From": frm, "Url": url, "Timeout": "25",
        "StatusCallback": f"{PUBLIC_URL}/api/call-status", "StatusCallbackMethod": "POST",
    }
    if not a.no_record:
        body["Record"] = "true"
    try:
        call = api("POST", "/Calls.json", body)
    except Exception as e:
        print("ERR", e, getattr(e, "read", lambda: b"")().decode()[:500]); return
    sid = call["sid"]
    print("call placed", sid, call.get("status"))

    # wait for completion (max 3.5 min)
    deadline = time.time() + 210
    while time.time() < deadline:
        time.sleep(6)
        c = api("GET", f"/Calls/{sid}.json")
        print("  status:", c.get("status"), "dur:", c.get("duration"))
        if c.get("status") in ("completed", "busy", "no-answer", "failed", "canceled"):
            break
    try:
        recs = api("GET", f"/Recordings.json?CallSid={sid}").get("recordings", [])
    except Exception as e:
        recs = []
        print("recordings error", e)
    for r in recs:
        print("recording:", f"https://api.twilio.com/2010-04-01/Accounts/{os.environ['TWILIO_ACCOUNT_SID']}/Recordings/{r['sid']}.mp3")
    print("CallSid:", sid)


if __name__ == "__main__":
    main()
