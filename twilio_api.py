"""Thin Twilio REST helpers (send SMS, place an outbound call) using httpx.

Auth uses an API Key (SK...:secret) when present, otherwise the account auth token.
"""
import os
import httpx

ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
API_KEY_SID = os.environ.get("TWILIO_API_KEY_SID", "")
API_KEY_SECRET = os.environ.get("TWILIO_API_KEY_SECRET", "")
AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
FROM_NUMBER = os.environ.get("TWILIO_PHONE_NUMBER", "")
BASE = "https://api.twilio.com/2010-04-01/Accounts/{sid}"


def _auth():
    if API_KEY_SID and API_KEY_SECRET:
        return (API_KEY_SID, API_KEY_SECRET)
    return (ACCOUNT_SID, AUTH_TOKEN)


def configured():
    return bool(ACCOUNT_SID and FROM_NUMBER and all(_auth()))


async def send_sms(to_number, body):
    """Send an SMS from the Twilio number. Returns {"ok": bool, ...}."""
    if not (configured() and to_number):
        return {"ok": False, "error": "twilio_not_configured"}
    url = BASE.format(sid=ACCOUNT_SID) + "/Messages.json"
    data = {"To": to_number, "From": FROM_NUMBER, "Body": body[:1500]}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(url, data=data, auth=_auth())
        j = r.json() if r.content else {}
        if r.status_code >= 300:
            return {"ok": False, "error": j.get("message", str(r.status_code)), "code": j.get("code")}
        return {"ok": True, "sid": j.get("sid"), "status": j.get("status")}
    except Exception as e:  # network / parse
        return {"ok": False, "error": str(e)[:200]}


async def place_call(to_number, twiml_url, status_callback=None, timeout=25, record=False):
    """Place an outbound call that answers with our TwiML (Conversation Relay)."""
    if not configured() or not to_number:
        return {"ok": False, "error": "twilio_not_configured"}
    url = BASE.format(sid=ACCOUNT_SID) + "/Calls.json"
    data = {"To": to_number, "From": FROM_NUMBER, "Url": twiml_url, "Timeout": str(timeout)}
    if status_callback:
        data["StatusCallback"] = status_callback
        data["StatusCallbackEvent"] = "completed"
        data["StatusCallbackMethod"] = "POST"
    if record:
        data["Record"] = "true"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(url, data=data, auth=_auth())
        j = r.json() if r.content else {}
        if r.status_code >= 300:
            return {"ok": False, "error": j.get("message", str(r.status_code)), "code": j.get("code")}
        return {"ok": True, "sid": j.get("sid"), "status": j.get("status")}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
