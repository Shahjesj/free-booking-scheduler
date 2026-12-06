"""Free Booking Scheduler — a free, local Calendly-style scheduler.

SQLite (stdlib) + FastAPI. No paid service, no account, no SMTP needed:
confirmations are logged to confirmations.log and, if SMTP is configured
in environment variables, also emailed.
"""
import re
import sqlite3
import secrets
import smtplib
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(__file__).resolve().parent / "scheduler.db"
STATIC_DIR = BASE_DIR / "static"
LOG_PATH = BASE_DIR / "confirmations.log"

app = FastAPI(title="Free Booking Scheduler", version="1.0.0")

# ---------------------------------------------------------------- database
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS event_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            duration_min INTEGER NOT NULL DEFAULT 30,
            buffer_min INTEGER NOT NULL DEFAULT 0,
            color TEXT DEFAULT '#2563eb'
        );
        CREATE TABLE IF NOT EXISTS availability (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            day_of_week INTEGER NOT NULL,  -- 0=Mon .. 6=Sun
            start_time TEXT NOT NULL,       -- HH:MM
            end_time TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            UNIQUE(day_of_week)
        );
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type_id INTEGER NOT NULL REFERENCES event_types(id),
            booking_date TEXT NOT NULL,     -- YYYY-MM-DD
            start_time TEXT NOT NULL,       -- HH:MM
            end_time TEXT NOT NULL,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            notes TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'confirmed',
            cancel_token TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        # Default availability: Mon-Fri 09:00-17:00, Sat/Sun off
        for dow in range(7):
            if dow < 5:
                conn.execute(
                    "INSERT OR IGNORE INTO availability(day_of_week,start_time,end_time,enabled) "
                    "VALUES (?,?,?,1)", (dow, "09:00", "17:00"))
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO availability(day_of_week,start_time,end_time,enabled) "
                    "VALUES (?,?,?,0)", (dow, "09:00", "17:00"))

init_db()

def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "event"

def row_dict(r):
    return dict(r) if r is not None else None

def parse_hhmm(s: str) -> time:
    return datetime.strptime(s, "%H:%M").time()

def minutes(t: time) -> int:
    return t.hour * 60 + t.minute

def fmt(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"

# ------------------------------------------------------------------- models
class EventTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""
    duration_min: int = Field(default=30, ge=5, le=480)
    buffer_min: int = Field(default=0, ge=0, le=120)
    color: str = "#2563eb"

class AvailabilityIn(BaseModel):
    day_of_week: int = Field(ge=0, le=6)
    start_time: str
    end_time: str
    enabled: bool = True

class BookingIn(BaseModel):
    event_slug: str
    booking_date: str  # YYYY-MM-DD
    start_time: str    # HH:MM
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=120)
    notes: str = ""

class RescheduleIn(BaseModel):
    booking_date: str
    start_time: str

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# ------------------------------------------------------------- confirmations
def log_confirmation(booking: dict, event: dict, action: str = "confirmed"):
    line = (f"{datetime.now().isoformat()} [{action}] {booking['name']} "
            f"<{booking['email']}> — {event['name']} on {booking['booking_date']} "
            f"{booking['start_time']}-{booking['end_time']} (id={booking['id']})\n")
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line)
    # Optional real email — only if SMTP env vars are set; never required.
    import os
    host = os.environ.get("SMTP_HOST")
    if not host:
        return
    try:
        msg = EmailMessage()
        msg["Subject"] = f"Booking {action}: {event['name']} on {booking['booking_date']}"
        msg["From"] = os.environ.get("SMTP_FROM", "noreply@example.com")
        msg["To"] = booking["email"]
        msg.set_content(
            f"Hi {booking['name']},\n\nYour booking '{event['name']}' is {action} "
            f"for {booking['booking_date']} {booking['start_time']}-{booking['end_time']}.\n")
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587"))) as s:
            s.starttls()
            if os.environ.get("SMTP_USER"):
                s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
            s.send_message(msg)
    except Exception as exc:  # SMTP is best-effort; the booking still stands
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"SMTP failed for booking {booking['id']}: {exc}\n")

# ------------------------------------------------------------------- slots
def get_event_by_slug(conn, slug: str):
    return conn.execute("SELECT * FROM event_types WHERE slug=?", (slug,)).fetchone()

def generate_slots(event: dict, day: date):
    """Free start times for one event type on one date, honouring availability,
    duration, buffer and existing confirmed bookings."""
    with get_db() as conn:
        avail = conn.execute(
            "SELECT * FROM availability WHERE day_of_week=? AND enabled=1",
            (day.weekday(),)).fetchone()
        if not avail:
            return []
        booked = conn.execute(
            "SELECT start_time, end_time FROM bookings "
            "WHERE event_type_id=? AND booking_date=? AND status='confirmed'",
            (event["id"], day.isoformat())).fetchall()
    start, end = minutes(parse_hhmm(avail["start_time"])), minutes(parse_hhmm(avail["end_time"]))
    dur, buf = event["duration_min"], event["buffer_min"]
    step = dur + buf
    slots, cur = [], start
    while cur + dur <= end:
        slot_end = cur + dur
        clash = any(minutes(parse_hhmm(b["start_time"])) < slot_end + buf and
                    minutes(parse_hhmm(b["end_time"])) + buf > cur
                    for b in booked)
        # also block slots in the past for today
        if day == date.today() and cur <= minutes(datetime.now().time()):
            clash = True
        if not clash:
            slots.append({"start_time": fmt(cur), "end_time": fmt(slot_end)})
        cur += step
    return slots

# -------------------------------------------------------------------- pages
@app.get("/")
def home():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/book")
def book_page():
    return FileResponse(STATIC_DIR / "book.html")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# ---------------------------------------------------------------------- API
@app.get("/api/event-types")
def list_event_types():
    with get_db() as conn:
        return [row_dict(r) for r in conn.execute("SELECT * FROM event_types ORDER BY id")]

@app.post("/api/event-types", status_code=201)
def create_event_type(payload: EventTypeIn):
    slug = slugify(payload.name)
    with get_db() as conn:
        base, n = slug, 2
        while conn.execute("SELECT 1 FROM event_types WHERE slug=?", (slug,)).fetchone():
            slug, n = f"{base}-{n}", n + 1
        cur = conn.execute(
            "INSERT INTO event_types(name,slug,description,duration_min,buffer_min,color) "
            "VALUES (?,?,?,?,?,?)",
            (payload.name, slug, payload.description, payload.duration_min,
             payload.buffer_min, payload.color))
        return row_dict(conn.execute("SELECT * FROM event_types WHERE id=?", (cur.lastrowid,)).fetchone())

@app.delete("/api/event-types/{event_id}")
def delete_event_type(event_id: int):
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM event_types WHERE id=?", (event_id,)).fetchone():
            raise HTTPException(404, "event type not found")
        conn.execute("DELETE FROM event_types WHERE id=?", (event_id,))
    return {"ok": True}

@app.get("/api/availability")
def list_availability():
    with get_db() as conn:
        return [row_dict(r) for r in
                conn.execute("SELECT * FROM availability ORDER BY day_of_week")]

@app.post("/api/availability")
def set_availability(payload: AvailabilityIn):
    try:
        s, e = parse_hhmm(payload.start_time), parse_hhmm(payload.end_time)
    except ValueError:
        raise HTTPException(400, "times must be HH:MM")
    if minutes(s) >= minutes(e):
        raise HTTPException(400, "start_time must be before end_time")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO availability(day_of_week,start_time,end_time,enabled) VALUES (?,?,?,?) "
            "ON CONFLICT(day_of_week) DO UPDATE SET start_time=excluded.start_time, "
            "end_time=excluded.end_time, enabled=excluded.enabled",
            (payload.day_of_week, payload.start_time, payload.end_time, int(payload.enabled)))
        return row_dict(conn.execute(
            "SELECT * FROM availability WHERE day_of_week=?", (payload.day_of_week,)).fetchone())

@app.get("/api/slots")
def list_slots(event_slug: str, booking_date: str):
    try:
        day = date.fromisoformat(booking_date)
    except ValueError:
        raise HTTPException(400, "booking_date must be YYYY-MM-DD")
    with get_db() as conn:
        event = get_event_by_slug(conn, event_slug)
    if not event:
        raise HTTPException(404, "event type not found")
    return {"event": row_dict(event), "date": booking_date, "slots": generate_slots(row_dict(event), day)}

@app.post("/api/bookings", status_code=201)
def create_booking(payload: BookingIn):
    if not EMAIL_RE.match(payload.email):
        raise HTTPException(400, "invalid email")
    try:
        day = date.fromisoformat(payload.booking_date)
        start = parse_hhmm(payload.start_time)
    except ValueError:
        raise HTTPException(400, "bad date or time")
    if day < date.today():
        raise HTTPException(400, "cannot book in the past")
    with get_db() as conn:
        event = get_event_by_slug(conn, payload.event_slug)
    if not event:
        raise HTTPException(404, "event type not found")
    event = row_dict(event)
    slots = generate_slots(event, day)
    if not any(s["start_time"] == payload.start_time for s in slots):
        raise HTTPException(409, "that slot is not available (already booked or outside hours)")
    end = fmt(minutes(start) + event["duration_min"])
    token = secrets.token_urlsafe(16)
    with get_db() as conn:
        # Re-check inside the write transaction: no double-booking, ever.
        clash = conn.execute(
            "SELECT 1 FROM bookings WHERE event_type_id=? AND booking_date=? "
            "AND start_time=? AND status='confirmed'",
            (event["id"], payload.booking_date, payload.start_time)).fetchone()
        if clash:
            raise HTTPException(409, "that slot was just booked by someone else")
        cur = conn.execute(
            "INSERT INTO bookings(event_type_id,booking_date,start_time,end_time,name,email,"
            "notes,status,cancel_token,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (event["id"], payload.booking_date, payload.start_time, end, payload.name,
             payload.email, payload.notes, "confirmed", token, datetime.now().isoformat()))
        booking = row_dict(conn.execute("SELECT * FROM bookings WHERE id=?", (cur.lastrowid,)).fetchone())
    booking["event_name"] = event["name"]
    log_confirmation(booking, event, "confirmed")
    return booking

@app.get("/api/bookings")
def list_bookings(booking_date: str = "", status: str = ""):
    q = ("SELECT b.*, e.name AS event_name, e.slug AS event_slug FROM bookings b "
         "JOIN event_types e ON e.id=b.event_type_id")
    params, conds = [], []
    if booking_date:
        conds.append("b.booking_date=?"); params.append(booking_date)
    if status:
        conds.append("b.status=?"); params.append(status)
    if conds:
        q += " WHERE " + " AND ".join(conds)
    q += " ORDER BY b.booking_date, b.start_time"
    with get_db() as conn:
        return [row_dict(r) for r in conn.execute(q, params)]

@app.post("/api/bookings/{booking_id}/cancel")
def cancel_booking(booking_id: int):
    with get_db() as conn:
        b = conn.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        if not b:
            raise HTTPException(404, "booking not found")
        if b["status"] == "cancelled":
            raise HTTPException(400, "already cancelled")
        conn.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (booking_id,))
        booking, event = row_dict(b), row_dict(conn.execute(
            "SELECT * FROM event_types WHERE id=?", (b["event_type_id"],)).fetchone())
    booking["status"] = "cancelled"
    log_confirmation(booking, event, "cancelled")
    return booking

@app.post("/api/bookings/{booking_id}/reschedule")
def reschedule_booking(booking_id: int, payload: RescheduleIn):
    try:
        day = date.fromisoformat(payload.booking_date)
        start = parse_hhmm(payload.start_time)
    except ValueError:
        raise HTTPException(400, "bad date or time")
    if day < date.today():
        raise HTTPException(400, "cannot reschedule to the past")
    with get_db() as conn:
        b = conn.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        if not b:
            raise HTTPException(404, "booking not found")
        if b["status"] != "confirmed":
            raise HTTPException(400, "only confirmed bookings can be rescheduled")
        event = row_dict(conn.execute("SELECT * FROM event_types WHERE id=?", (b["event_type_id"],)).fetchone())
    slots = generate_slots(event, day)
    if not any(s["start_time"] == payload.start_time for s in slots):
        raise HTTPException(409, "that slot is not available")
    end = fmt(minutes(start) + event["duration_min"])
    with get_db() as conn:
        conn.execute("UPDATE bookings SET booking_date=?, start_time=?, end_time=? WHERE id=?",
                     (payload.booking_date, payload.start_time, end, booking_id))
        booking = row_dict(conn.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone())
    booking["event_name"] = event["name"]
    log_confirmation(booking, event, "rescheduled")
    return booking

@app.get("/api/reminders")
def reminders(days: int = 7):
    today = date.today()
    horizon = today + timedelta(days=days)
    with get_db() as conn:
        return [row_dict(r) for r in conn.execute(
            "SELECT b.*, e.name AS event_name FROM bookings b "
            "JOIN event_types e ON e.id=b.event_type_id "
            "WHERE b.status='confirmed' AND b.booking_date>=? AND b.booking_date<=? "
            "ORDER BY b.booking_date, b.start_time", (today.isoformat(), horizon.isoformat()))]

@app.get("/api/health")
def health():
    return {"ok": True, "app": "free-booking-scheduler"}
