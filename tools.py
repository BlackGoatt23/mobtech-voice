"""Tool schemas + implementations handed to the LLM during a call."""
import os
from typing import Any, Dict

import calendar_tools
import db
import twilio_api

TECH_PHONE = os.environ.get("TECH_PHONE_NUMBER", "")  # where booking / lead alerts go
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": "Look up open booking slots in the technician's real calendar (Sydney time). Call before offering any time slot.",
            "parameters": {
                "type": "object",
                "properties": {
                    "duration_minutes": {"type": "integer", "description": "60 diagnostics/battery, 90 logbook/spark plugs, 120 brakes/cooling, 150 suspension/transmission"},
                    "date": {"type": "string", "description": "Optional YYYY-MM-DD (Sydney) when the caller names a day"},
                    "window": {"type": "string", "enum": ["morning", "afternoon", "evening", "any"], "description": "Optional part of day"},
                    "days": {"type": "integer", "description": "How many days ahead to search (default 10)"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Book a slot in the calendar. Only call after the caller has picked one of the slots returned by check_availability. The customer is texted a confirmation automatically.",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_time": {"type": "string", "description": "Exact 'start' value returned by check_availability"},
                    "duration_minutes": {"type": "integer"},
                    "caller_name": {"type": "string"},
                    "callback_number": {"type": "string", "description": "Customer mobile in digits"},
                    "service": {"type": "string", "description": "Short description of the job"},
                    "address": {"type": "string", "description": "Street and suburb"},
                    "summary": {"type": "string", "description": "One or two sentences incl. car make, model, year and rego"},
                    "email": {"type": "string"},
                },
                "required": ["start_time", "duration_minutes", "caller_name", "callback_number", "service", "address"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_lead",
            "description": "Save the caller's details for the technician (urgent job, quote callback, out-of-scope enquiry, or when a booking could not be made). Call once at the end of those calls.",
            "parameters": {
                "type": "object",
                "properties": {
                    "caller_name": {"type": "string"},
                    "callback_number": {"type": "string"},
                    "service": {"type": "string", "description": "What they need, short"},
                    "address": {"type": "string", "description": "Street and suburb"},
                    "urgency": {"type": "string", "enum": ["low", "normal", "high"]},
                    "appointment": {"type": "string", "description": "Preferred day and time window if any"},
                    "email": {"type": "string"},
                    "summary": {"type": "string", "description": "One or two plain sentences incl. car make, model, year and rego. Prefix URGENT if urgent."},
                },
                "required": ["caller_name", "callback_number", "service", "summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transfer_to_technician",
            "description": "Warm-transfer the caller to the technician. Only when the caller insists on speaking to a person now, or it is a safety emergency where a callback is not good enough.",
            "parameters": {
                "type": "object",
                "properties": {"reason": {"type": "string", "description": "One-line reason for the transfer"}},
                "required": ["reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "end_call",
            "description": "Hang up politely after the caller says goodbye or after you have finished helping them.",
            "parameters": {"type": "object", "properties": {"farewell": {"type": "string", "description": "Short goodbye to say before hanging up"}}, "required": ["farewell"]},
        },
    },
]

LIST_BOOKINGS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "list_bookings",
        "description": "List the jobs booked in the calendar for a given day (owner/technician only).",
        "parameters": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "YYYY-MM-DD in Sydney time. Omit for today."}},
            "required": [],
        },
    },
}


async def run_tool(name: str, args: Dict[str, Any], ctx) -> Dict[str, Any]:
    """Execute a tool. ctx: CallSession-like object with call_sid, from_number, base_url."""
    args = args or {}
    if name == "check_availability":
        return calendar_tools.check_availability(
            days=args.get("days"),
            duration_minutes=args.get("duration_minutes"),
            date=args.get("date"),
            window=args.get("window"),
        )

    if name == "book_appointment":
        res = calendar_tools.book_appointment(
            start_time=args.get("start_time"),
            caller_name=args.get("caller_name", ""),
            callback_number=args.get("callback_number") or ctx.from_number,
            service=args.get("service", ""),
            address=args.get("address", ""),
            summary=args.get("summary", ""),
            duration_minutes=args.get("duration_minutes", 60),
            email=args.get("email", ""),
        )
        if not res.get("ok"):
            return res
        token = db.add_booking(
            call_sid=ctx.call_sid,
            event_id=res.get("event_id"),
            caller_name=args.get("caller_name", ""),
            callback_number=args.get("callback_number") or ctx.from_number,
            service=args.get("service", ""),
            address=args.get("address", ""),
            summary=args.get("summary", ""),
            start_time=res.get("start"),
            label=res.get("label"),
            duration_minutes=args.get("duration_minutes", 60),
            status="pending",
        )
        # Confirmation SMS to the customer
        label = res.get("label", "")
        sms_body = (
            f"Hi {args.get('caller_name','').split(' ')[0] or 'there'}, your {args.get('service','service')} "
            f"with Sydney Mobile Technician is requested for {label}. Our technician will confirm. "
            f"Any questions call 0415 880 668."
        )
        sms = await twilio_api.send_sms(args.get("callback_number") or ctx.from_number, sms_body)
        res["confirmation_sms"] = "sent" if sms.get("ok") else f"failed ({sms.get('error')})"
        # Alert the technician with 1-tap accept/decline
        if TECH_PHONE and PUBLIC_URL:
            alert = (
                f"NEW BOOKING: {args.get('caller_name','')} {args.get('callback_number','')} - "
                f"{args.get('service','')} {label} at {args.get('address','')}. "
                f"Accept: {PUBLIC_URL}/booking/{token}/accept | Decline: {PUBLIC_URL}/booking/{token}/decline"
            )
            await twilio_api.send_sms(TECH_PHONE, alert)
        return res

    if name == "save_lead":
        args.setdefault("callback_number", ctx.from_number)
        lead_id = db.add_lead(
            call_sid=ctx.call_sid,
            caller_name=args.get("caller_name", ""),
            callback_number=args.get("callback_number", ""),
            service=args.get("service", ""),
            address=args.get("address", ""),
            urgency=args.get("urgency", "normal"),
            appointment=args.get("appointment", ""),
            email=args.get("email", ""),
            summary=args.get("summary", ""),
        )
        if TECH_PHONE:
            await twilio_api.send_sms(
                TECH_PHONE,
                f"{'URGENT ' if args.get('urgency') == 'high' else ''}LEAD: {args.get('caller_name','')} "
                f"{args.get('callback_number','')} - {args.get('service','')} - {args.get('summary','')[:140]}",
            )
        return {"ok": True, "saved": True, "lead_id": lead_id}

    if name == "transfer_to_technician":
        ctx.transfer_reason = args.get("reason", "caller asked for a person")
        return {"ok": True, "note": "Transferring the caller now. End with a short 'connecting you now' line."}

    if name == "list_bookings":
        import datetime
        date = (args.get("date") or "").strip()
        if not date:
            date = datetime.datetime.now(calendar_tools.TZ).strftime("%Y-%m-%d")
        rows = db.bookings_on(date)
        return {"ok": True, "date": date, "count": len(rows), "bookings": rows[:12]}

    if name == "end_call":
        ctx.end_after_turn = True
        return {"ok": True, "note": "Say the farewell and the call will end."}

    return {"ok": False, "error": "unknown_tool"}
