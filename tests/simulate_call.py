"""Simulate a Twilio Conversation Relay caller against a running server.

Usage:
  python tests/simulate_call.py --url ws://127.0.0.1:8795/ws --caller +61412345678 \
      "Hi, my brake light is on" "It's a 2019 BMW X5" ...

Speaks the lines one at a time, prints Chloe's spoken reply tokens (the exact
messages Conversation Relay would turn into speech). No phone/Twilio needed.
"""
import argparse
import asyncio
import json
import time
import uuid

import websockets


async def collect_reply(ws, timeout=45):
    buf, end = [], ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        msg = json.loads(raw)
        t = msg.get("type")
        if t == "text":
            buf.append(msg.get("token", ""))
            if msg.get("last"):
                break
        elif t == "end":
            end = f" [session end: {msg.get('handoffData','')}]"
            break
        elif t == "error":
            end += f" [relay error: {msg}]"
            break
    return "".join(buf).strip() + end


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8795/ws")
    ap.add_argument("--caller", default="+61412345678")
    ap.add_argument("--direction", default="inbound")
    ap.add_argument("lines", nargs="+")
    a = ap.parse_args()

    sid = "CA_sim_" + uuid.uuid4().hex[:8]
    async with websockets.connect(a.url, max_size=2 ** 22) as ws:
        await ws.send(json.dumps({
            "type": "setup", "sessionId": "VX" + sid, "accountSid": "ACsim",
            "callSid": sid, "from": a.caller, "to": "+15550000000",
            "direction": a.direction, "callStatus": "IN_PROGRESS",
        }))
        for line in a.lines:
            t0 = time.time()
            await ws.send(json.dumps({"type": "prompt", "voicePrompt": line, "lang": "en-AU", "last": True}))
            reply = await collect_reply(ws)
            print(f"CALLER: {line}\nCHLOE : {reply}\n        ({time.time() - t0:.1f}s)\n")
        await ws.send(json.dumps({"type": "prompt", "voicePrompt": "", "last": True}))
        await asyncio.sleep(1.0)


if __name__ == "__main__":
    asyncio.run(main())
