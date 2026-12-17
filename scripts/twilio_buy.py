"""Buy the Twilio number for the voice agent (tries AU local first, then US).

Usage: python scripts/twilio_buy.py [--us-only] [--area 218]
"""
import argparse
import base64
import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import envload  # noqa: F401


def api(method, path, data=None):
    sid = os.environ["TWILIO_ACCOUNT_SID"]
    key = os.environ.get("TWILIO_API_KEY_SID")
    sec = os.environ.get("TWILIO_API_KEY_SECRET")
    auth = base64.b64encode(f"{key}:{sec}".encode()).decode()
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}{path}", data=body, method=method)
    req.add_header("Authorization", "Basic " + auth)
    if body:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"raw": e.read().decode()[:300]}
    except Exception as e:
        return 0, {"error": str(e)}


def search(country, area=None):
    q = "VoiceEnabled=true&SmsEnabled=true&PageSize=20"
    if area:
        q += f"&AreaCode={area}"
    st, j = api("GET", f"/AvailablePhoneNumbers/{country}/Local.json?{q}")
    return j.get("available_phone_numbers", []) if st == 200 else []


def buy(number, friendly="Chloe - Sydney Mobile Technician"):
    return api("POST", "/IncomingPhoneNumbers.json", {
        "PhoneNumber": number, "FriendlyName": friendly,
        "VoiceUrl": "", "VoiceMethod": "POST",
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--us-only", action="store_true")
    ap.add_argument("--area", default="")
    a = ap.parse_args()

    if not a.us_only:
        for area in ["2"]:
            au = search("AU", area)
            print(f"AU (+61 {area}...) options: {len(au)}")
            for n in au[:8]:
                print("  ", n["phone_number"], n.get("locality"), n.get("region"))
            for n in au[:5]:
                st, j = buy(n["phone_number"])
                print("buy AU", n["phone_number"], "->", st, str(j)[:300])
                if st in (200, 201):
                    print("BOUGHT", j.get("phone_number"), j.get("sid"))
                    return
    us = search("US", a.area or None)
    print(f"US options: {len(us)}")
    for n in us[:8]:
        print("  ", n["phone_number"], n.get("locality"), n.get("region"))
    for n in us[:6]:
        st, j = buy(n["phone_number"])
        print("buy US", n["phone_number"], "->", st, str(j)[:300])
        if st in (200, 201):
            print("BOUGHT", j.get("phone_number"), j.get("sid"))
            return


if __name__ == "__main__":
    main()
