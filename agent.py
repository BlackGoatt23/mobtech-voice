"""Conversation Relay session loop: transcript -> LLM (streaming) -> TTS tokens."""
import asyncio
import json
import logging
import re
import time

import db
import llm
import prompt
import tools

log = logging.getLogger("agent")

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_MD = re.compile(r"[*_`#>|]+")

FALLBACK_LINE = "Sorry, I didn't catch that. Could you say that again?"


def clean_tts(text: str) -> str:
    """Strip markdown/emoji so TTS never reads symbols aloud."""
    t = _MD.sub(" ", text or "")
    t = _EMOJI.sub("", t)
    t = re.sub(r"\s+", " ", t)
    return t


class CallSession:
    def __init__(self, ws, setup: dict, owner_number: str = ""):
        self.ws = ws
        self.call_sid = setup.get("callSid") or setup.get("sessionId") or "unknown"
        self.session_id = setup.get("sessionId", "")
        self.from_number = setup.get("from", "")
        self.to_number = setup.get("to", "")
        self.direction = setup.get("direction", "inbound")
        self.custom = setup.get("customParameters") or {}
        self.owner_number = owner_number
        self.is_owner = bool(owner_number and self.from_number == owner_number)

        self.memory = db.caller_memory(self.from_number)
        extra = ""
        if self.is_owner:
            extra = (
                "The caller is the technician/owner of the business. Keep it brief and practical: answer "
                "his questions about the schedule and today's bookings using list_bookings, read the "
                "bookings back clearly, and note anything he asks you to pass on."
            )
        self.system_prompt = prompt.build_system_prompt(
            self.from_number, self.memory, self.direction, extra=extra
        )
        self.messages = [{"role": "system", "content": self.system_prompt}]

        self.task = None
        self.turns = 0
        self.outcome = None
        self.transfer_reason = None
        self.end_after_turn = False
        self.ended = False
        self.finalized = False
        self.started_at = time.time()
        self.last_agent_text = ""
        db.create_call(self.call_sid, self.session_id, self.direction, self.from_number, self.to_number)

    # ------------------------------------------------------------------ send
    async def send(self, payload: dict):
        try:
            await self.ws.send_text(json.dumps(payload))
        except Exception as e:  # socket closed
            log.debug("send failed: %s", e)

    async def _send_text(self, token: str, last: bool):
        await self.send({
            "type": "text",
            "token": token,
            "last": last,
            "interruptible": True,
            "preemptible": True,
        })

    # --------------------------------------------------------------- events
    def on_prompt(self, text: str):
        text = (text or "").strip()
        if not text or self.ended:
            return
        db.add_message(self.call_sid, "caller", text)
        self.messages.append({"role": "user", "content": text})
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = asyncio.create_task(self._turn())

    def on_interrupt(self, data: dict):
        """Caller barged in. Cancel the in-flight generation so they get the floor."""
        log.info("interrupt call=%s dur=%sms", self.call_sid, data.get("durationUntilInterruptMs"))
        if self.task and not self.task.done():
            self.task.cancel()

    async def on_dtmf(self, digit: str):
        log.info("dtmf %s", digit)

    # ----------------------------------------------------------------- turn
    async def _turn(self):
        if self.is_owner:
            tool_schemas = tools.TOOL_SCHEMAS + [tools.LIST_BOOKINGS_SCHEMA]
        else:
            tool_schemas = tools.TOOL_SCHEMAS
        spoke_any = False
        try:
            for step in range(4):
                pending = ""
                text_parts = []
                tool_calls = None
                errored = None

                async for ev in llm.stream_turn(self.messages, tool_schemas):
                    kind = ev["type"]
                    if kind == "text":
                        chunk = clean_tts(ev["text"])
                        if not chunk:
                            continue
                        if pending:
                            await self._send_text(pending, last=False)
                        pending = chunk
                        text_parts.append(ev["text"])
                    elif kind == "tool_calls":
                        tool_calls = ev["tool_calls"]
                    elif kind == "error":
                        errored = ev.get("error")

                spoken = "".join(text_parts).strip()
                if pending:
                    await self._send_text(pending, last=True)
                elif not spoken and not tool_calls:
                    await self._send_text(FALLBACK_LINE, last=True)
                    spoken = FALLBACK_LINE

                if errored and not spoken and not tool_calls:
                    log.warning("llm error call=%s: %s", self.call_sid, errored)
                    await self._send_text("Sorry, I'm having a bit of trouble on my end. Could you bear with me and try that again?", last=True)
                    return

                if spoken:
                    spoke_any = True
                    self.last_agent_text = spoken
                    db.add_message(self.call_sid, "agent", spoken)

                if not tool_calls:
                    break

                # commit the assistant tool-call turn, then run the tools
                self.messages.append({"role": "assistant", "content": spoken or None, "tool_calls": tool_calls})
                for call in tool_calls:
                    name = call["function"]["name"]
                    try:
                        args = json.loads(call["function"].get("arguments") or "{}")
                    except Exception:
                        args = {}
                    t0 = time.time()
                    try:
                        result = await tools.run_tool(name, args, self)
                    except Exception as e:
                        result = {"ok": False, "error": f"tool_failed: {str(e)[:160]}"}
                    log.info("tool %s %.2fs -> %s", name, time.time() - t0, str(result)[:160])
                    if name == "book_appointment" and result.get("ok"):
                        self.outcome = "booked"
                    elif name == "save_lead":
                        self.outcome = "lead"
                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": name,
                        "content": json.dumps(result)[:2500],
                    })

                # transfer / hangup requested: stop after the model's next sentence
                if self.transfer_reason:
                    break

            # end-of-turn side effects
            if self.transfer_reason:
                self.outcome = "transfer"
                self.ended = True
                await self.send({
                    "type": "end",
                    "handoffData": json.dumps({"action": "transfer", "reason": self.transfer_reason}),
                })
            elif self.end_after_turn:
                self.ended = True
                await self.send({"type": "end"})

            self.turns += 1
            db.update_call(self.call_sid, turns=self.turns)
            if not spoke_any:
                log.info("turn %s produced no speech", self.call_sid)
        except asyncio.CancelledError:
            log.info("turn cancelled (interrupted) call=%s", self.call_sid)
            return
        except Exception as e:
            log.exception("turn failed call=%s: %s", self.call_sid, e)
            await self._send_text("Sorry, could you say that once more?", last=True)

    # ------------------------------------------------------------- lifecycle
    async def finalize(self):
        if self.finalized:
            return
        self.finalized = True
        if self.task and not self.task.done():
            self.task.cancel()
        history = db.get_messages(self.call_sid)
        transcript = "\n".join(f"{'Caller' if m['role']=='caller' else 'Chloe'}: {m['text']}" for m in history)
        summary, outcome = "", self.outcome or "incomplete"
        if transcript and self.outcome:
            try:
                text = await asyncio.wait_for(
                    llm.complete([
                        {"role": "system", "content": "Summarise this phone call in ONE short sentence for the business owner: who called, what they wanted, and the outcome. No preamble."},
                        {"role": "user", "content": transcript[:6000]},
                    ], max_tokens=90),
                    timeout=20,
                )
                summary = text.strip()
            except Exception:
                summary = ""
        if not summary and transcript:
            summary = (history[-1]["text"][:180])
        db.update_call(
            self.call_sid,
            ended_at=time.time(),
            status="completed",
            summary=summary[:400],
            outcome=outcome,
            turns=self.turns,
        )
        log.info("call %s finalized outcome=%s summary=%s", self.call_sid, outcome, summary[:120])
