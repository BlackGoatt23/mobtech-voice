"""Syd MobTech voice agent — Twilio Conversation Relay + LLM backend.

Endpoints
  POST /twiml            TwiML for an incoming (or triggered outbound) call
  WS   /ws               Conversation Relay websocket (STT text in, TTS text out)
  POST /connect_action   called by Twilio when the relay session ends (transfer / hangup)
  POST /api/trigger-call {"phone": "+61..."} -> we phone the person back with Chloe
  GET  /booking/{token}/accept|decline   technician 1-tap on a pending booking
  GET  /                 live dashboard
  GET  /api/state        dashboard data
  GET  /health
"""
import envload  # noqa: F401  (must be first: loads .env before other imports)

import asyncio
import datetime
import html
import json
import logging
import os
import re
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

import agent
import calendar_tools
import db
import llm
import prompt
import twilio_api
import tools

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("app")

PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
OWNER_PHONE = os.environ.get("OWNER_PHONE_NUMBER", "")
TECH_PHONE = os.environ.get("TECH_PHONE_NUMBER", "")

app = FastAPI(title="Sydney Mobile Technician - Chloe voice agent")
db.init()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ helpers
def public_base(request: Request) -> str:
    if PUBLIC_URL:
        return PUBLIC_URL
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or str(request.url.netloc)
    scheme = request.headers.get("x-forwarded-proto") or "https"
    return f"{scheme}://{host}"


def public_host(request: Request) -> str:
    return public_base(request).split("://", 1)[-1].rstrip("/")


def twiml_for_call(direction: str, base: str) -> str:
    host = base.split("://", 1)[-1].rstrip("/")
    ws_url = f"wss://{host}/ws"
    outbound = "outbound" in (direction or "").lower()
    greeting = prompt.GREETING_OUTBOUND if outbound else prompt.GREETING_INBOUND
    tts_provider = os.environ.get("VOICE_TTS_PROVIDER", "ElevenLabs")
    voice = os.environ.get("VOICE_ID", "9Ft9sm9dzvprPILZmLJl-v4")
    lang = os.environ.get("VOICE_LANGUAGE", "en-AU")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Response>\n<Connect action="{html.escape(base)}/connect_action">\n'
        f'<ConversationRelay url="{html.escape(ws_url)}" '
        f'welcomeGreeting="{html.escape(greeting, quote=True)}" '
        f'ttsProvider="{tts_provider}" voice="{voice}" language="{lang}" '
        f'transcriptionProvider="Deepgram" speechModel="nova-3-general" '
        f'turnDetection="true" eotThreshold="0.7" turnMinSilence="450" '
        f'interruptible="any" welcomeGreetingInterruptible="any" />\n'
        f'</Connect>\n</Response>'
    )
    return xml


def norm_phone(raw: str) -> str:
    digits = re.sub(r"[^\d+]", "", raw or "")
    if digits.startswith("+"):
        return digits
    if digits.startswith("0") and len(digits) == 10:  # AU mobile/local
        return "+61" + digits[1:]
    if digits.startswith("61"):
        return "+" + digits
    if len(digits) == 10:  # US
        return "+1" + digits
    return digits


# ------------------------------------------------------------------ routes
@app.get("/", response_class=HTMLResponse)
def dashboard():
    path = os.path.join(BASE_DIR, "static", "dashboard.html")
    return HTMLResponse(open(path, encoding="utf-8").read())


@app.get("/health")
def health():
    return {
        "ok": True,
        "now_sydney": prompt.now_sydney().isoformat(timespec="seconds"),
        "calendar": calendar_tools.status(),
        "llm_models": llm.models(),
        "twilio_configured": twilio_api.configured(),
        "public_url": PUBLIC_URL or "(from request host)",
    }


@app.post("/twiml")
async def twiml(request: Request):
    form = await request.form()
    direction = form.get("Direction", "inbound")
    base = public_base(request)
    body = twiml_for_call(direction, base)
    log.info("twiml direction=%s call=%s", direction, form.get("CallSid"))
    return Response(content=body, media_type="text/xml")


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    await websocket.accept()
    session = None
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            kind = msg.get("type")
            if kind == "setup":
                session = agent.CallSession(websocket, msg, owner_number=OWNER_PHONE)
                log.info("setup call=%s from=%s direction=%s", session.call_sid, session.from_number, session.direction)
            elif kind == "prompt":
                if session and msg.get("last"):
                    session.on_prompt(msg.get("voicePrompt", ""))
            elif kind == "interrupt":
                if session:
                    session.on_interrupt(msg)
            elif kind == "dtmf":
                if session:
                    await session.on_dtmf(str(msg.get("digit", "")))
            elif kind in ("error", "info"):
                log.warning("relay %s: %s", kind, json.dumps(msg)[:300])
    except WebSocketDisconnect:
        log.info("ws disconnected call=%s", session.call_sid if session else "?")
    except Exception as e:
        log.exception("ws error: %s", e)
    finally:
        if session:
            asyncio.create_task(session.finalize())


@app.post("/connect_action")
async def connect_action(request: Request):
    """Twilio calls this when <Connect><ConversationRelay> finishes (hangup or our 'end')."""
    form = await request.form()
    handoff_raw = form.get("HandoffData") or form.get("handoffdata") or ""
    handoff = {}
    if handoff_raw:
        try:
            handoff = json.loads(handoff_raw) if handoff_raw.startswith("{") else {"action": handoff_raw}
        except Exception:
            handoff = {"action": str(handoff_raw)[:100]}
    log.info("connect_action call=%s handoff=%s", form.get("CallSid"), str(handoff)[:200])

    if handoff.get("action") == "transfer" and TECH_PHONE:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?><Response>'
            '<Say voice="Polly.Nicole">No worries, connecting you to our technician now. One moment.</Say>'
            f'<Dial timeout="25" answerOnBridge="true">{html.escape(TECH_PHONE)}</Dial>'
            '<Say voice="Polly.Nicole">Sorry, our technician could not pick up right now. '
            'Chloe will pass on your details and they will call you straight back. Thanks for calling Sydney Mobile Technician.</Say>'
            '</Response>'
        )
    elif handoff.get("action") == "transfer":
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?><Response>'
            '<Say voice="Polly.Nicole">Our technician is under a car right now. I have your details and they will call you straight back. '
            'Thanks for calling Sydney Mobile Technician.</Say><Hangup/></Response>'
        )
    else:
        xml = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'
    return Response(content=xml, media_type="text/xml")


# ------------------------------------------------------------- trigger call
_trigger_hits = defaultdict(deque)


@app.post("/api/trigger-call")
async def trigger_call(request: Request):
    """Public 'Call me back' trigger: we ring the visitor and Chloe answers."""
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    phone = norm_phone(str(payload.get("phone", "")))
    if not re.match(r"^\+\d{8,15}$", phone):
        return JSONResponse({"ok": False, "error": "Enter a phone number in international format, e.g. +61412345678"}, status_code=400)

    # basic abuse guard: 4 call-backs per IP per hour
    ip = request.client.host if request.client else "?"
    now = time.time()
    hits = _trigger_hits[ip]
    while hits and now - hits[0] > 3600:
        hits.popleft()
    if len(hits) >= 4:
        return JSONResponse({"ok": False, "error": "Too many call-back requests from this network. Try again later."}, status_code=429)
    if not twilio_api.configured():
        return JSONResponse({"ok": False, "error": "Call-backs are not configured on this deployment."}, status_code=503)
    base = public_base(request)
    res = await twilio_api.place_call(phone, f"{base}/twiml", status_callback=f"{base}/api/call-status")
    if not res.get("ok"):
        log.warning("trigger call failed: %s", res)
        return JSONResponse({"ok": False, "error": f"Twilio: {res.get('error')}"}, status_code=502)
    hits.append(now)
    log.info("trigger call to=%s sid=%s", phone, res.get("sid"))
    return {"ok": True, "sid": res.get("sid"), "message": "Calling you now. Answer your phone and say hello to Chloe."}


@app.post("/api/call-status")
async def call_status(request: Request):
    form = await request.form()
    call_sid = form.get("CallSid", "")
    status = form.get("CallStatus", "")
    log.info("status call=%s %s dur=%s", call_sid, status, form.get("CallDuration"))
    if call_sid and status in ("completed", "busy", "no-answer", "failed", "canceled"):
        row = db.get_call(call_sid)
        if row and row.get("status") == "completed":
            return {"ok": True}
    return {"ok": True}


DEFAULT_TEST_CALLER = (
    "Hi, my check engine light is on in my 2019 BMW X5, and I'm in Parramatta."
    "|My name's Syed Naqvi, my mobile is zero four one two, three four five, six seven eight. Tuesday morning works."
    "|Yes, nine am is perfect, thank you."
)


@app.api_route("/test-caller/twiml", methods=["GET", "POST"])
async def test_caller_twiml(request: Request):
    """TwiML for the automated test caller (a scripted voice that phones the agent).

    Used by scripts/e2e_call.py: a second Twilio number calls the agent number and
    speaks these lines with pauses, so the whole pipeline runs on real PSTN audio.
    """
    q = dict(request.query_params)
    script = q.get("s") or DEFAULT_TEST_CALLER
    pause = str(int(q.get("p", "12")))
    parts = [
        f'<Say voice="Polly.Joanna-Neural">{html.escape(line.strip())}</Say><Pause length="{pause}"/>'
        for line in script.split("|")
        if line.strip()
    ]
    xml = '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(parts) + "<Hangup/></Response>"
    return Response(content=xml, media_type="text/xml")


# ------------------------------------------------------------------ booking
@app.get("/booking/{token}/{decision}", response_class=HTMLResponse)
async def booking_decision(token: str, decision: str):
    rows = {b["token"]: b for b in db.get_bookings(limit=200)}
    b = rows.get(token)
    if not b:
        return HTMLResponse("<h1>Booking not found</h1>", status_code=404)
    if decision == "accept":
        cal = calendar_tools.confirm_event(b.get("event_id"))
        db.set_booking_status(token, "accepted" if cal.get("ok") else "accepted_calendar_failed")
        title, colour, note = "Job accepted", "#16a34a", "The calendar event is now confirmed and green."
        if b.get("callback_number"):
            await twilio_api.send_sms(
                b["callback_number"],
                f"Hi {str(b.get('caller_name','')).split(' ')[0] or 'there'}, Sydney Mobile Technician has confirmed your "
                f"{b.get('service','')} for {b.get('label','')}. See you then! Any questions call 0415 880 668.",
            )
    elif decision == "decline":
        cal = calendar_tools.cancel_event(b.get("event_id"))
        db.set_booking_status(token, "declined")
        title, colour, note = "Job declined", "#dc2626", "The calendar slot has been released."
        if b.get("callback_number"):
            await twilio_api.send_sms(
                b["callback_number"],
                f"Hi {str(b.get('caller_name','')).split(' ')[0] or 'there'}, Sydney Mobile Technician can't lock in "
                f"{b.get('label','')} for your {b.get('service','')}. Call 0415 880 668 and we'll find another time.",
            )
    else:
        return HTMLResponse("<h1>Unknown action</h1>", status_code=404)
    return HTMLResponse(
        f"<html><body style='font-family:system-ui;background:{colour};color:#fff;padding:48px'>"
        f"<h1>{title}</h1><p>{html.escape(str(b.get('caller_name','')))} - {html.escape(str(b.get('service','')))} - "
        f"{html.escape(str(b.get('label','')))}</p><p>{note}</p><p><a style='color:#fff' href='/'>Open dashboard</a></p></body></html>"
    )


# -------------------------------------------------------------------- state
@app.get("/api/state")
def state():
    calls = db.recent_calls(limit=12)
    active = []
    for c in calls:
        if c.get("status") == "in_progress" and time.time() - (c.get("started_at") or 0) < 3 * 3600:
            msgs = db.get_messages(c["call_sid"])
            active.append({"call_sid": c["call_sid"], "from_number": c.get("from_number"), "direction": c.get("direction"),
                           "messages": msgs[-40:]})
    return {
        "phone_number": os.environ.get("TWILIO_PHONE_NUMBER", ""),
        "now_sydney": prompt.now_sydney().isoformat(timespec="seconds"),
        "stats": db.stats(),
        "active": active,
        "calls": calls,
        "bookings": db.get_bookings(limit=12),
        "leads": db.get_leads(limit=12),
        "calendar": calendar_tools.status(),
    }


@app.get("/api/calls/{call_sid}")
def call_detail(call_sid: str):
    row = db.get_call(call_sid)
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    row["messages"] = db.get_messages(call_sid)
    return row
