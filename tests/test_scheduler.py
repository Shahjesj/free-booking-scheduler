"""Tests for Free Booking Scheduler — 12 tests, all end-to-end via TestClient."""
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi.testclient import TestClient

# Fresh DB for every test run
DB = os.path.join(os.path.dirname(__file__), "..", "app", "scheduler.db")
if os.path.exists(DB):
    os.remove(DB)

from app.main import app  # noqa: E402

client = TestClient(app)

def next_weekday(offset=1):
    d = date.today() + timedelta(days=offset)
    while d.weekday() >= 5:  # skip to Monday
        d += timedelta(days=1)
    return d

def make_event(name="30-min intro call", duration=30, buffer=0):
    r = client.post("/api/event-types", json={
        "name": name, "duration_min": duration, "buffer_min": buffer,
        "description": "test event", "color": "#2563eb"})
    assert r.status_code == 201, r.text
    return r.json()

def test_health():
    assert client.get("/api/health").json()["ok"] is True

def test_create_event_type_and_slug():
    ev = make_event("60-min meeting", 60)
    assert ev["slug"] == "60-min-meeting"
    assert ev["duration_min"] == 60

def test_list_event_types():
    make_event("List check call")
    names = [e["name"] for e in client.get("/api/event-types").json()]
    assert "List check call" in names

def test_availability_defaults_weekday_open():
    avail = client.get("/api/availability").json()
    assert len(avail) == 7
    monday = [a for a in avail if a["day_of_week"] == 0][0]
    assert monday["enabled"] == 1 and monday["start_time"] == "09:00"
    sunday = [a for a in avail if a["day_of_week"] == 6][0]
    assert sunday["enabled"] == 0

def test_set_availability_rejects_bad_range():
    r = client.post("/api/availability", json={
        "day_of_week": 0, "start_time": "17:00", "end_time": "09:00", "enabled": True})
    assert r.status_code == 400

def test_slots_generated_for_weekday():
    ev = make_event("Slot test call")
    day = next_weekday()
    r = client.get(f"/api/slots?event_slug={ev['slug']}&booking_date={day.isoformat()}")
    assert r.status_code == 200
    slots = r.json()["slots"]
    assert slots[0]["start_time"] == "09:00"
    assert len(slots) == 16  # 09:00-17:00 in 30-min slots

def test_no_slots_on_sunday():
    ev = make_event("Sunday test call")
    d = date.today()
    while d.weekday() != 6:
        d += timedelta(days=1)
    r = client.get(f"/api/slots?event_slug={ev['slug']}&booking_date={d.isoformat()}")
    assert r.json()["slots"] == []

def test_book_a_slot_end_to_end():
    ev = make_event("Booking test call")
    day = next_weekday(2)
    r = client.post("/api/bookings", json={
        "event_slug": ev["slug"], "booking_date": day.isoformat(),
        "start_time": "10:00", "name": "Asha Verma", "email": "asha@example.com"})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Asha Verma"
    assert r.json()["status"] == "confirmed"

def test_double_booking_is_rejected():
    ev = make_event("Double-book test call")
    day = next_weekday(3)
    payload = {"event_slug": ev["slug"], "booking_date": day.isoformat(),
               "start_time": "11:00", "name": "First", "email": "first@example.com"}
    assert client.post("/api/bookings", json=payload).status_code == 201
    payload["name"], payload["email"] = "Second", "second@example.com"
    r = client.post("/api/bookings", json=payload)
    assert r.status_code == 409

def test_booked_slot_disappears_from_slots():
    ev = make_event("Vanish test call")
    day = next_weekday(4)
    client.post("/api/bookings", json={
        "event_slug": ev["slug"], "booking_date": day.isoformat(),
        "start_time": "14:00", "name": "Ravi", "email": "ravi@example.com"})
    slots = client.get(f"/api/slots?event_slug={ev['slug']}&booking_date={day.isoformat()}").json()["slots"]
    assert "14:00" not in [s["start_time"] for s in slots]

def test_invalid_email_rejected():
    ev = make_event("Email test call")
    day = next_weekday(5)
    r = client.post("/api/bookings", json={
        "event_slug": ev["slug"], "booking_date": day.isoformat(),
        "start_time": "09:00", "name": "Bad", "email": "not-an-email"})
    assert r.status_code == 400

def test_cancel_and_reschedule():
    ev = make_event("Cancel test call")
    day = next_weekday(6)
    b = client.post("/api/bookings", json={
        "event_slug": ev["slug"], "booking_date": day.isoformat(),
        "start_time": "09:30", "name": "Mina", "email": "mina@example.com"}).json()
    # reschedule to 10:30 same day
    r = client.post(f"/api/bookings/{b['id']}/reschedule",
                    json={"booking_date": day.isoformat(), "start_time": "10:30"})
    assert r.status_code == 200 and r.json()["start_time"] == "10:30"
    # cancel it
    r = client.post(f"/api/bookings/{b['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    # cancelled slot is free again
    slots = client.get(f"/api/slots?event_slug={ev['slug']}&booking_date={day.isoformat()}").json()["slots"]
    assert "10:30" in [s["start_time"] for s in slots]

def test_reminders_lists_upcoming():
    ev = make_event("Reminder test call")
    day = next_weekday(1)
    client.post("/api/bookings", json={
        "event_slug": ev["slug"], "booking_date": day.isoformat(),
        "start_time": "09:00", "name": "Remind Me", "email": "rem@example.com"})
    rem = client.get("/api/reminders").json()
    assert any(x["name"] == "Remind Me" for x in rem)
