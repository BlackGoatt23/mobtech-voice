"""Google Calendar tools for the front-desk webhook (check_availability / book_appointment).

Credential options (first one found wins):
  1. GOOGLE_SA_FILE = path to a Google service-account JSON key, plus GOOGLE_CALENDAR_ID
     (the calendar owner's email, e.g. the client's gmail, shared with the service account
     with "Make changes to events").
  2. GOOGLE_TOKEN_FILE = path to an OAuth token JSON (user consent flow), plus GOOGLE_CALENDAR_ID.

If neither is configured every call returns {"ok": False, "error": "calendar_not_connected"}
so the assistant can fall back to "our technician will confirm the time".
"""
import datetime
import json
import os
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Australia/Sydney")
WORKDAYS = {0, 1, 2, 3}  # Mon to Thu standard (Friday sometimes by technician confirmation)
OPEN_MIN = 9 * 60        # 9:00 am
CLOSE_MIN = 17 * 60      # 5:00 pm
SESSION_HOURS = 10       # look this many days ahead
LEAD_TIME_MIN = 90       # don't offer a slot that starts sooner than this from now

# Part-of-day windows (minutes from midnight) used when a caller names a window.
WINDOWS = {
    "morning":   (OPEN_MIN, 12 * 60),
    "afternoon": (12 * 60, CLOSE_MIN),
    "evening":   (15 * 60, CLOSE_MIN),
    "any":       (OPEN_MIN, CLOSE_MIN),
}

SCOPES = ["https://www.googleapis.com/auth/calendar"]


def _service():
    """Return (service, calendar_id) or (None, None) if not connected."""
    cal = (os.environ.get("GOOGLE_CALENDAR_ID") or "").strip()
    sa = (os.environ.get("GOOGLE_SA_FILE") or "").strip()
    tok = (os.environ.get("GOOGLE_TOKEN_FILE") or "").strip()
    tok_json = (os.environ.get("GOOGLE_OAUTH_TOKEN_JSON") or "").strip()
    if tok_json:
        cal = cal or "primary"
        try:
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
            creds = Credentials.from_authorized_user_info(json.loads(tok_json), SCOPES)
            svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
            return svc, cal
        except Exception:
            pass
    if not cal or not ((sa and os.path.exists(sa)) or (tok and os.path.exists(tok))):
        state_path = os.environ.get("GOOGLE_CALENDAR_STATE_FILE", r"C:\Users\Syedn\my ai projects\clients\mobtech\calendar.json")
        if os.path.exists(state_path):
            try:
                st = json.load(open(state_path, encoding="utf-8"))
                cal = cal or st.get("calendar_id", "")
                tok = tok or st.get("token_file", "")
                sa = sa or st.get("sa_file", "")
            except Exception:
                pass
    if not cal or not ((sa and os.path.exists(sa)) or (tok and os.path.exists(tok))):
        return None, None
    try:
        from google.oauth2 import service_account
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        if sa and os.path.exists(sa):
            creds = service_account.Credentials.from_service_account_file(sa, scopes=SCOPES)
        else:
            creds = Credentials.from_authorized_user_file(tok, SCOPES)
        svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
        return svc, cal
    except Exception:
        return None, None


def status():
    svc, cal = _service()
    return {"connected": bool(svc), "calendar_id_present": bool(cal)}


def _parse_dt(value):
    """Accept ISO datetime (with or without tz); naive means Australia/Sydney."""
    s = str(value).strip().replace("Z", "+00:00")
    d = datetime.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=TZ)
    return d.astimezone(TZ)


def _overlaps(a0, a1, busy):
    for b0, b1 in busy:
        if a0 < b1 and b0 < a1:
            return True
    return False


def _busy_intervals(svc, cal, start, end):
    body = {
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "timeZone": "Australia/Sydney",
        "items": [{"id": cal}],
    }
    res = svc.freebusy().query(body=body).execute()
    items = (res.get("calendars") or {}).get(cal, {}).get("busy", [])
    out = []
    for it in items:
        try:
            out.append((_parse_dt(it["start"]), _parse_dt(it["end"])))
        except Exception:
            pass
    return out


def _slots_in_range(start, end, busy, duration_min, limit, open_min=OPEN_MIN, close_min=CLOSE_MIN):
    """Step through working hours in 30-min increments and collect free booking starts."""
    slots = []
    day = start.date()
    last = end.date()
    step = 30
    while day <= last and len(slots) < limit:
        wd = day.weekday()
        if wd in WORKDAYS:
            t = datetime.datetime(day.year, day.month, day.day, tzinfo=TZ) + datetime.timedelta(minutes=open_min)
            day_close = datetime.datetime(day.year, day.month, day.day, tzinfo=TZ) + datetime.timedelta(minutes=close_min)
            while t + datetime.timedelta(minutes=duration_min) <= day_close and len(slots) < limit:
                s0 = t
                s1 = t + datetime.timedelta(minutes=duration_min)
                too_soon = s0 < datetime.datetime.now(TZ) + datetime.timedelta(minutes=LEAD_TIME_MIN)
                if not too_soon and s0 >= start and s1 <= end and not _overlaps(s0, s1, busy):
                    slots.append(s0)
                    t += datetime.timedelta(minutes=step)
                else:
                    t += datetime.timedelta(minutes=step)
        day += datetime.timedelta(days=1)
    return slots


def _label(dt):
    # e.g. "Tuesday 16 December, 9:00 am"
    return dt.strftime("%A %-d %B, %-I:%M %p").replace("AM", "am").replace("PM", "pm")


def _label_fallback(dt):
    try:
        return _label(dt)
    except Exception:  # Windows strftime has no %-d
        return dt.strftime("%A %d %B, %I:%M %p").replace("AM", "am").replace("PM", "pm")


def _open_days_summary(start, end, busy, duration_min, max_days=5, open_min=OPEN_MIN, close_min=CLOSE_MIN):
    """Return up to max_days distinct open working days with their earliest free slot."""
    out = []
    now = datetime.datetime.now(TZ)
    day = start.date()
    last = end.date()
    while day <= last and len(out) < max_days:
        if day.weekday() in WORKDAYS:
            t = datetime.datetime(day.year, day.month, day.day, tzinfo=TZ) + datetime.timedelta(minutes=open_min)
            day_close = datetime.datetime(day.year, day.month, day.day, tzinfo=TZ) + datetime.timedelta(minutes=close_min)
            while t + datetime.timedelta(minutes=duration_min) <= day_close:
                s0 = t
                s1 = t + datetime.timedelta(minutes=duration_min)
                too_soon = s0 < now + datetime.timedelta(minutes=LEAD_TIME_MIN)
                if not too_soon and s0 >= start and s1 <= end and not _overlaps(s0, s1, busy):
                    tag = " (today)" if day == now.date() else ""
                    out.append({"date": day.isoformat(), "first_slot": s0.isoformat(),
                                "label": f"{_label_fallback(s0)}{tag}"})
                    break
                t += datetime.timedelta(minutes=30)
        day += datetime.timedelta(days=1)
    return out


def check_availability(days=None, duration_minutes=None, limit=4, date=None, window=None):
    """Return up to `limit` open slots. Optional `date` (YYYY-MM-DD, Sydney) and
    `window` (morning/afternoon/evening/any) narrow the search to that day/window."""
    svc, cal = _service()
    if not svc:
        return {"ok": False, "error": "calendar_not_connected"}
    try:
        dur = int(duration_minutes or 60)
        lim = int(limit or 4)
        now = datetime.datetime.now(TZ)
        today_str = now.strftime("%A %d %B %Y").replace(" 0", " ")
        now_time = now.strftime("%I:%M %p").lstrip("0").replace("AM", "am").replace("PM", "pm")
        win = (window or "any").strip().lower()
        o, c = WINDOWS.get(win, WINDOWS["any"])
        if date:
            d = datetime.date.fromisoformat(str(date)[:10])
            if d.weekday() == 4:
                return {"ok": True, "timezone": "Australia/Sydney", "today": today_str, "current_time": now_time,
                        "date": d.isoformat(), "window": win, "slots": [],
                        "note": "Fridays are only available sometimes by technician confirmation. Take the caller's details and log a callback via save_lead, or offer Monday to Thursday 9 am to 5 pm."}
            start = datetime.datetime(d.year, d.month, d.day, tzinfo=TZ)
            end = start + datetime.timedelta(days=1)
            busy = _busy_intervals(svc, cal, start, end)
            slots = _slots_in_range(start, end, busy, dur, lim, o, c)
            out = {"ok": True, "timezone": "Australia/Sydney", "today": today_str, "current_time": now_time,
                   "duration_minutes": dur, "date": d.isoformat(), "window": win,
                   "slots": [{"start": s.isoformat(), "label": _label_fallback(s)} for s in slots]}
            if not slots:
                out["note"] = "No free slots in that window. Standard hours are Monday to Thursday 9 am to 5 pm (Fridays sometimes by confirmation). Try another day or ask for the next open days."
            return out
        look = max(int(days or SESSION_HOURS), 7)
        end = now + datetime.timedelta(days=look)
        busy = _busy_intervals(svc, cal, now, end)
        slots = _slots_in_range(now, end, busy, dur, lim, o, c)
        open_days = _open_days_summary(now, end, busy, dur, max_days=5, open_min=o, close_min=c)
        if not slots and look < 14:
            end = now + datetime.timedelta(days=14)
            busy = _busy_intervals(svc, cal, now, end)
            slots = _slots_in_range(now, end, busy, dur, lim, o, c)
            open_days = _open_days_summary(now, end, busy, dur, max_days=5, open_min=o, close_min=c)
        return {"ok": True, "timezone": "Australia/Sydney", "today": today_str, "current_time": now_time,
                "hours": "Monday to Thursday 9 am to 5 pm (Friday sometimes by confirmation)",
                "duration_minutes": dur,
                "open_days": open_days,
                "slots": [{"start": s.isoformat(), "label": _label_fallback(s)} for s in slots]}
    except ValueError:
        return {"ok": False, "error": "bad_date", "hint": "date must be YYYY-MM-DD"}
    except Exception as e:
        return {"ok": False, "error": "calendar_error", "detail": str(e)[:200]}


def book_appointment(start_time, caller_name, callback_number, service, address="", summary="",
                     duration_minutes=60, email="", approval_token="", base_url=""):
    """Create a [PENDING] event in the client's calendar with 1-tap Accept/Decline links."""
    svc, cal = _service()
    if not svc:
        return {"ok": False, "error": "calendar_not_connected"}
    try:
        dur = int(duration_minutes or 60)
        start = _parse_dt(start_time)
        end = start + datetime.timedelta(minutes=dur)
        # sanity: inside working hours and not in the past
        minutes = start.hour * 60 + start.minute
        if start.weekday() not in WORKDAYS or minutes < OPEN_MIN or (minutes + dur) > CLOSE_MIN:
            return {"ok": False, "error": "outside_hours", "hint": "Mon-Thu 9am-5pm Sydney (Friday sometimes by confirmation)"}
        if start < datetime.datetime.now(TZ):
            return {"ok": False, "error": "slot_in_past"}
        busy = _busy_intervals(svc, cal, start, end)
        if _overlaps(start, end, busy):
            return {"ok": False, "error": "slot_taken"}
        lines = [
            f"Status: PENDING TRADIE APPROVAL",
            f"Customer: {caller_name}",
            f"Mobile: {callback_number}",
            f"Service: {service}",
            f"Address: {address}" if address else "",
            f"Email: {email}" if email else "",
            f"Notes: {summary}" if summary else "",
        ]
        if approval_token and base_url:
            b = base_url.rstrip("/")
            lines += [
                "",
                f"ACCEPT JOB: {b}/booking/{approval_token}/accept",
                f"DECLINE JOB: {b}/booking/{approval_token}/decline",
            ]
        desc = "\n".join(x for x in lines if x is not None)
        event = {
            "summary": f"[PENDING] {service} - {caller_name}"[:180],
            "description": desc[:2400],
            "location": address or "",
            "colorId": "5",  # yellow = pending approval
            "start": {"dateTime": start.isoformat(), "timeZone": "Australia/Sydney"},
            "end": {"dateTime": end.isoformat(), "timeZone": "Australia/Sydney"},
        }
        created = svc.events().insert(calendarId=cal, body=event, sendUpdates="none").execute()
        return {"ok": True, "event_id": created.get("id"), "html_link": created.get("htmlLink"),
                "start": start.isoformat(), "label": _label_fallback(start), "duration_minutes": dur,
                "status": "pending"}
    except Exception as e:
        return {"ok": False, "error": "calendar_error", "detail": str(e)[:200]}


def confirm_event(event_id):
    """Mark a pending calendar event as [CONFIRMED] (green)."""
    svc, cal = _service()
    if not svc or not event_id:
        return {"ok": False, "error": "calendar_not_connected"}
    try:
        ev = svc.events().get(calendarId=cal, eventId=event_id).execute()
        title = ev.get("summary") or "Booking"
        if title.startswith("[PENDING] "):
            title = "[CONFIRMED] " + title[len("[PENDING] "):]
        elif not title.startswith("[CONFIRMED]"):
            title = "[CONFIRMED] " + title
        desc = (ev.get("description") or "").replace("Status: PENDING TRADIE APPROVAL", "Status: CONFIRMED")
        svc.events().patch(calendarId=cal, eventId=event_id,
                           body={"summary": title[:180], "description": desc, "colorId": "10"}).execute()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def cancel_event(event_id):
    """Delete a declined event so the calendar slot opens back up immediately."""
    svc, cal = _service()
    if not svc or not event_id:
        return {"ok": False, "error": "calendar_not_connected"}
    try:
        svc.events().delete(calendarId=cal, eventId=event_id).execute()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
