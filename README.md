# Chloe — a voice AI receptionist that books real jobs

**Twilio Voice AI Hackathon — Track 1: The Voice AI Agent**

Chloe answers the phone for **Sydney Mobile Technician Automotive**, a real mobile mechanic business in Sydney, Australia. She talks like a local, takes the caller's details, checks the technician's real Google Calendar, books the job, texts the customer a confirmation, texts the technician with one-tap accept/decline links, and hands over to a human when needed.

📞 **Call Chloe: `+12295750461`**
🌐 **Live dashboard: https://mobtech-voice-production.up.railway.app**

> Built on **Twilio Conversation Relay** (Programmable Voice) with **Twilio Messaging** for SMS. Any OpenAI-compatible LLM can drive it — the LLM only writes what Chloe says; Twilio handles the phone call: speech-to-text (Deepgram), text-to-speech (ElevenLabs, Australian voice), barge-in and turn detection.

---

## Why it's not "another support bot"

The client is real and so are the constraints: nine approved services only, no prices over the phone, a roadside-safety guardrail that outranks everything, and a technician who needs to approve every job. Chloe runs the client-approved operations prompt (17 KB of rules) through a live tool loop:

| What Chloe does | How |
| --- | --- |
| Books real slots | `check_availability` / `book_appointment` read and write the technician's Google Calendar (Sydney time, Mon–Thu 9–5, 24h lead time, overlap checks) |
| Texts the customer | Twilio SMS confirmation the moment a booking is created |
| Texts the technician | New-booking alert with **1-tap Accept / Decline** links (`/booking/{token}/accept`) that confirm or release the calendar event and text the customer |
| Remembers callers | Caller ID lookup: past bookings and call summaries are injected into the prompt, so returning callers get "is this about the BMW again?" |
| Escalates properly | `transfer_to_technician` ends the relay session with `handoffData`, and the `<Connect action>` handler returns TwiML that warm-transfers the call. Ordinary callbacks become leads instead of blind transfers |
| Knows the owner | The technician calling the same number is recognised by caller ID and gets a different mode: "what's on today?" via `list_bookings` |
| Logs everything | Every call: transcript, outcome (booked / lead / transfer), an LLM-written one-line summary, and a live dashboard |

### Real-time details that make it feel like a phone call, not a chatbot

- **Token streaming**: every LLM delta is forwarded to Conversation Relay as a `text` token; speech starts before the sentence is finished.
- **Barge-in**: Twilio sends `interrupt` on caller speech; the in-flight LLM request is cancelled and the caller gets the floor instantly.
- **Semantics-aware turn detection**: `<ConversationRelay turnDetection="true" eotThreshold="0.7" turnMinSilence="450">` so "Tuesday morning" is one turn, not two.
- **Latency**: one tool loop step per action, parallel tool-capable, `max_tokens` capped for spoken replies, model fallback list.
- **Graceful failure**: calendar down → callback flow; LLM error → short apology prompt; no tool → nothing invented. Markdown/emoji are stripped before TTS.

---

## Architecture

```
Caller ──PSTN──▶ Twilio number (+1 229 ...)
                    │  POST /twiml
                    ▼
            FastAPI (Railway) ── TwiML ──▶ <Connect><ConversationRelay url="wss://…/ws">
                                                   │
        STT: Deepgram nova-3  ◀── audio ──▶  TTS: ElevenLabs (en-AU)
                                                   │  prompt / interrupt / dtmf  (JSON)
                                                   ▼
                                   CallSession (agent.py)
                                  ┌──────────────────────────┐
                                  │ LLM tool loop (streaming)│
                                  │  · check_availability    │──▶ Google Calendar API
                                  │  · book_appointment      │──▶ SMS via Twilio Messaging
                                  │  · save_lead             │──▶ SMS to technician
                                  │  · transfer_to_technician│──▶ handoffData → <Dial>
                                  │  · list_bookings (owner) │──▶ SQLite
                                  └──────────────────────────┘
                                                   │ text tokens
                                                   ▼
                                     Twilio speaks them to the caller
```

**Back-call trigger** — the dashboard has a *"Have Chloe call you"* box. `POST /api/trigger-call` uses Twilio Voice to ring the visitor and connects them to the same Conversation Relay session with an outbound greeting variant. (`scripts/` also contains an automated PSTN caller bot used as an end-to-end test: a second Twilio number reads scripted lines into the agent.)

**Files**

| File | Purpose |
| --- | --- |
| `app.py` | FastAPI: `/twiml`, WS `/ws`, `/connect_action`, `/api/trigger-call`, booking accept/decline, dashboard |
| `agent.py` | Conversation Relay session: transcript → LLM stream → TTS tokens, interrupts, handoff |
| `llm.py` | OpenAI-compatible streaming client with model fallback list |
| `tools.py` | Tool schemas + execution (calendar, leads, SMS, transfer, owner mode) |
| `prompt.py` | Chloe's system prompt (business rules, safety guardrail, intake flow) |
| `calendar_tools.py` | Google Calendar availability / booking / confirm / cancel |
| `db.py` | SQLite: calls, transcript lines, bookings, leads, caller memory |
| `twilio_api.py` | Twilio REST: SMS + outbound calls |
| `static/dashboard.html` | Live dashboard (active call transcript, bookings, leads, call-backs) |
| `tests/simulate_call.py` | Drive the websocket like Twilio does — no phone needed |
| `scripts/e2e_call.py` | Real PSTN test: scripted caller bot phones Chloe |

---

## Run it locally

```bash
python -m venv .venv && source .venv/Scripts/activate    # Windows bash
pip install -r requirements.txt
cp .env.example .env      # fill in Twilio + LLM + Google Calendar values
uvicorn app:app --host 127.0.0.1 --port 8795
```

Open http://127.0.0.1:8795. Talk to the agent without a phone:

```bash
python tests/simulate_call.py "Hi, my check engine light is on in a 2019 BMW X5, Parramatta." \
    "Syed Naqvi, mobile zero four one two three four five six seven, Tuesday morning?"
```

Or expose it with `cloudflared tunnel --url http://localhost:8795` and point a Twilio number's voice webhook at `https://<tunnel>/twiml`.

### Environment variables

| Variable | Notes |
| --- | --- |
| `TWILIO_ACCOUNT_SID`, `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET` | Twilio REST auth (API key recommended) |
| `TWILIO_PHONE_NUMBER` | The number callers dial; also the SMS sender |
| `PUBLIC_URL` | Public https base (TwiML `action`, trigger calls, SMS links) |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODELS` | Any OpenAI-compatible endpoint; `LLM_MODELS` is a comma-separated fallback list |
| `VOICE_TTS_PROVIDER`, `VOICE_ID`, `VOICE_LANGUAGE` | Conversation Relay TTS (defaults: ElevenLabs, `9Ft9sm9dzvprPILZmLJl-v4`, `en-AU`) |
| `GOOGLE_CALENDAR_ID`, `GOOGLE_OAUTH_TOKEN_JSON` (or `GOOGLE_SA_FILE`, `GOOGLE_TOKEN_FILE`) | Optional; without it bookings fall back to callbacks |
| `TECH_PHONE_NUMBER`, `OWNER_PHONE_NUMBER` | Technician alerts + owner-mode caller ID |
| `DB_PATH` | SQLite path (default `./mobtech_voice.db`) |

Deploy: `railway up` (Procfile + `railway.json` included). Any host that runs uvicorn with WebSocket support works.

---

## Judging criteria, mapped

- **Technological implementation** — Twilio Conversation Relay over WebSocket with streaming tokens, interrupt/barge-in handling, turn detection, tool loop with real Google Calendar + Twilio SMS, handoff via `handoffData` + `<Connect action>`, outbound call trigger, owner mode, tests that exercise the protocol over real PSTN audio.
- **Design** — client-approved receptionist persona (casual Australian English, no call-centre script), short spoken turns, digit-by-digit readback, roadside-safety guardrail, graceful fallbacks, warm transfer, post-call summary.
- **Potential impact** — a real Sydney mobile mechanic (sydneymobtech.com.au) misses calls while under a car; this turns missed calls into booked jobs and texts both sides. No hardware, no phone system change: just forward the number.
- **Innovation** — caller-ID memory across calls, the technician's 1-tap accept/decline workflow wired into the same number as the customer line, owner-mode schedule Q&A, and an explicitly human-in-the-loop booking model.
- **Presentation** — the dashboard shows the live transcript, bookings and leads; the demo video is a real phone call in the first 10 seconds.

## License

MIT — see [LICENSE](LICENSE).
