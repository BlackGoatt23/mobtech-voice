"""Configure the Twilio number: voice webhook -> Conversation Relay on our app."""
import base64
import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error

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
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    nums = api("GET", "/IncomingPhoneNumbers.json?PageSize=50").get("incoming_phone_numbers", [])
    if not nums:
        print("no numbers")
        return
    for n in nums:
        sid = n["sid"]
        res = api("POST", f"/IncomingPhoneNumbers/{sid}.json", {
            "VoiceUrl": f"{PUBLIC_URL}/twiml",
            "VoiceMethod": "POST",
            "VoiceFallbackUrl": f"{PUBLIC_URL}/twiml",
            "VoiceFallbackMethod": "POST",
            "StatusCallback": f"{PUBLIC_URL}/api/call-status",
            "StatusCallbackMethod": "POST",
            "FriendlyName": "Chloe - Sydney Mobile Technician",
        })
        print("configured", res.get("phone_number"), "->", res.get("voice_url"), "| capabilities", res.get("capabilities"))
        # write the first (main) number into .env
        env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
        lines = open(env_path, encoding="utf-8").read().splitlines()
        out, found = [], False
        for l in lines:
            if l.startswith("TWILIO_PHONE_NUMBER="):
                out.append(f"TWILIO_PHONE_NUMBER={res.get('phone_number')}")
                found = True
            else:
                out.append(l)
        if not found:
            out.append(f"TWILIO_PHONE_NUMBER={res.get('phone_number')}")
        open(env_path, "w", encoding="utf-8", newline="\n").write("\n".join(out) + "\n")
        break


if __name__ == "__main__":
    main()
