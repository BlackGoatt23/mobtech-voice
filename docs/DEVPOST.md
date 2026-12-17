# Devpost submission pack — Twilio Voice AI Hackathon

**Track:** Track 1 — The Voice AI Agent
**Title:** Chloe — the mechanic's receptionist that never misses a call
**Tagline:** A voice agent that answers a real Sydney mobile mechanic's phone, books jobs into the real calendar and texts both sides — built on Twilio Conversation Relay.

**Try it**
- Dial: `+12295750461` (Twilio US number; anyone can dial in)
- Dashboard + "Have Chloe call you": https://mobtech-voice-production.up.railway.app
- Code (MIT): https://github.com/BlackGoatt23/mobtech-voice
- Video: `<YouTube link>`

---

## Inspiration / the problem

Sydney Mobile Technician Automotive is a real one-van mobile mechanic business that comes to your driveway anywhere in Greater Sydney. When the technician is under a car, the phone rings out — and a missed call is a missed job. A generic answering service can't answer "do you do a logbook service on a 2019 BMW without voiding warranty?" or "can you scan an ABS light in Parramatta". They also tend to promise times nobody checked.

Chloe is the receptionist the business actually briefed: nine approved services, no prices over the phone, a roadside-safety guardrail that overrides everything, and every booking is a *request* the technician approves with one tap.

## What it does

1. **Answers every call** on the Twilio number with a natural Australian voice (ElevenLabs `en-AU` via Conversation Relay) and discloses the recording.
2. **Runs the real intake** — name, mobile (read back digit by digit), suburb and street, car make/model/year, rego, symptoms — one question at a time, in short spoken turns.
3. **Checks and books the real calendar** — `check_availability` looks at the technician's Google Calendar (Sydney time, Mon–Thu 9–5, 24h lead, no overlap), `book_appointment` writes a `[PENDING]` event.
4. **Texts the customer** a confirmation through Twilio Messaging the moment the booking lands.
5. **Texts the technician** a new-booking alert with one-tap **Accept / Decline** links that confirm (green) or release the slot and text the customer either way.
6. **Remembers callers** — caller ID lookup pulls past bookings and call summaries into the prompt, so a returning caller is greeted with "is this about the BMW again?".
7. **Escalates properly** — priority callbacks become leads (SMS to the technician); if the caller insists on a person, `transfer_to_technician` ends the Conversation Relay session with `handoffData` and the `<Connect action>` handler returns TwiML that warm-transfers the call to the technician's phone.
8. **Owner mode** — if the technician calls his own number, caller ID switches Chloe into a schedule-assistant mode: "what's on today?" via `list_bookings`.
9. **Shows everything live** — dashboard with in-call transcript streaming, bookings, callbacks, outcomes and one-line summaries.

## How Twilio powers it

- **Twilio Conversation Relay** (`<Connect><ConversationRelay>` in TwiML) owns the telephony: Deepgram `nova-3` for STT, ElevenLabs v4 for TTS, streaming `text` tokens for faster first word, `interrupt` events for barge-in, and semantic turn detection (`turnDetection=true`, tuned `eotThreshold`/`turnMinSilence`) so "Tuesday morning" isn't split into two turns.
- **Programmable Voice REST API** places the "Have Chloe call you" outbound call-backs from the dashboard (`/api/trigger-call`), including the status callback.
- **Twilio Messaging** sends booking confirmations, technician alerts, and accept/decline customer texts.
- **Handoff**: `<Connect action="/connect_action">` receives `HandoffData` from the relay session and returns `<Dial>` TwiML for warm transfer.

## How the AI backend works

- FastAPI + uvicorn on **Railway**. One WebSocket endpoint (`/ws`) speaks the Conversation Relay JSON protocol: `setup`, `prompt`, `interrupt`, `dtmf`, `text`, `end`.
- Any **OpenAI-compatible LLM** streams the reply (`llm.py`, with a model fallback list). Tool-calling loop in `agent.py`: up to 4 steps, tools executed in parallel-capable sequence, every token forwarded to Twilio as it arrives.
- **Tools**: `check_availability`, `book_appointment`, `save_lead`, `transfer_to_technician`, `end_call`, and `list_bookings` (owner mode only). Google Calendar via OAuth; SMS and outbound calls via Twilio REST; SQLite for calls, transcript, bookings, leads and caller memory.
- **Safety**: roadside-safety guardrail in the system prompt outranks every other rule; no dollar figures; booking only confirmed by the technician.

## Built with

Python, FastAPI, Twilio Conversation Relay, Twilio Programmable Voice, Twilio Messaging, ElevenLabs (Twilio TTS), Deepgram (Twilio STT), Google Calendar API, OpenAI-compatible LLM (Groq), SQLite, Railway.

## Testing instructions for judges

1. **Dial `+12295750461`** and talk to Chloe (this is the live agent). A good script:
   - "Hi, my check engine light is on in my 2019 BMW X5, I'm in Parramatta."
   - Give a name and a mobile number when asked, then "Tuesday morning?"
   - Pick one of the offered times → you'll get an SMS confirmation, and the booking shows on the dashboard.
   - Call again from the same number → Chloe recognises your number and your car.
2. **No phone?** Open https://mobtech-voice-production.up.railway.app and use **"Have Chloe call you"** (enter a non-US number in international format), or watch the live transcript on the dashboard.
3. **Text-only check without a phone:** the repo's `tests/simulate_call.py` drives the same WebSocket Twilio uses.

---

## Demo video script (< 3 min)

| Time | Shot | What is said / shown |
| --- | --- | --- |
| 0:00–0:12 | Handheld on phone dialling `+12295750461` on speaker | Live call from second 1. Chloe answers: "Hi, you've reached Sydney Mobile Technician..." — real audio, no title card first. |
| 0:12–0:50 | Same live call | Caller: "Check engine light's on in my 2019 BMW X5, I'm in Parramatta." Chloe asks name + mobile, reads the digits back. Caller **interrupts her mid-sentence** to show barge-in: "Yeah, Tuesday morning works." |
| 0:50–1:15 | Same live call + screen inset of dashboard | Chloe offers "Tuesday the twenty-second at nine, or one?" Caller picks nine. Booking lands; dashboard shows `book_appointment` + outcome `booked`. |
| 1:15–1:35 | Phone notification + technician phone | SMS confirmation arrives to the caller. Technician's phone gets "NEW BOOKING ... Accept | Decline"; tap Accept → calendar event flips to confirmed, customer gets a second SMS. |
| 1:35–1:55 | Second call (same number) | "Is this about the BMW again?" — caller-ID memory. Caller asks "how much for a transmission?" → no price given, callback logged (`save_lead`), technician gets the lead SMS. |
| 1:55–2:20 | Screen: architecture overlay | `Caller → Twilio Conversation Relay (Deepgram STT / ElevenLabs TTS / turn detection / barge-in) ↔ WebSocket ↔ LLM tool loop → Google Calendar + Twilio SMS + <Dial> handoff`. One line on why Conversation Relay: Twilio handles the entire voice pipeline; the backend stays text-based and fast. |
| 2:20–2:40 | Screen: repo + dashboard | Open-source MIT repo, Railway deploy, tools list, owner mode ("what's on today?"). |
| 2:40–2:55 | Back to phone, hang-up | "Thanks for calling Sydney Mobile Technician." Close: "A missed call is a lost job — Chloe turns it into a booked one." |

---

## Submission checklist

- [x] Working voice agent on Twilio Conversation Relay
- [x] Text description (this file, trimmed for Devpost)
- [x] Public GitHub repo with MIT license at top: https://github.com/BlackGoatt23/mobtech-voice
- [x] Live phone number: `+12295750461` + hosted call-back trigger (dashboard)
- [x] Architecture write-up (README + below)
- [ ] Demo video < 3 min on YouTube
- [ ] Submit on Devpost (account + form)
