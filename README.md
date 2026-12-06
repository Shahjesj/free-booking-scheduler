# Free Booking Scheduler

A **free, local, open-source alternative to Calendly** (~$10–12/month). Create
event types, set your weekly availability, share a public booking link, and
let people book a slot — with no double-bookings, no account, and no
subscription.

> Not affiliated with Calendly. Original code, original UI — inspired by the
> *idea* of a scheduling tool, not a copy of it.

![Admin dashboard](docs/screenshot-admin.png)

![Public booking page](docs/screenshot-booking.png)

## Features

- **Event types** — create 30-min calls, 60-min meetings, anything: duration,
  buffer between meetings, description, colour. Each gets a shareable link
  like `/book?event=30-min-intro-call`.
- **Weekly availability** — set open hours per day (Mon–Fri 09:00–17:00 by
  default, weekends off). Slots are only offered inside those hours.
- **Public booking page** — pick an event, pick a date, see only the free
  slots, book with name + email. No account needed for guests.
- **No double-booking** — a slot is checked against existing bookings twice
  (when listed and again inside the write transaction); a clash returns
  HTTP 409.
- **Bookings calendar** — view bookings by date, cancel any booking, and
  **reschedule** a confirmed booking to another free slot.
- **Reminders** — list of confirmed bookings in the next 7 days.
- **Email confirmation stub** — every booking/cancellation/reschedule is
  written to `confirmations.log`. Set `SMTP_HOST` (+ `SMTP_PORT`,
  `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`) and it will also send a real email;
  without SMTP it works fully offline.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8000
```

Then open http://127.0.0.1:8000 (admin) and share
http://127.0.0.1:8000/book?event=30-min-intro-call as your booking link.

Demo (creates 2 event types and books 3 slots, the 4th attempt is rejected):

```bash
.venv/bin/python demo.py
```

## API

| Method | Endpoint | What it does |
|---|---|---|
| GET/POST | `/api/event-types` | List / create event types |
| DELETE | `/api/event-types/{id}` | Delete an event type |
| GET/POST | `/api/availability` | Weekly availability |
| GET | `/api/slots?event_slug=…&booking_date=…` | Free slots for a day |
| POST | `/api/bookings` | Book a slot |
| GET | `/api/bookings?booking_date=…` | Bookings calendar |
| POST | `/api/bookings/{id}/cancel` | Cancel a booking |
| POST | `/api/bookings/{id}/reschedule` | Move a booking |
| GET | `/api/reminders` | Upcoming bookings (7 days) |

## Verified end-to-end

- **13 pytest tests pass** (`pytest tests/ -q`) — event types, availability,
  slot generation (16 slots for a 30-min event in a 9–5 day, none on Sunday),
  booking, double-booking rejection (409), booked slot disappearing from the
  list, invalid email, cancel + reschedule, reminders.
- Live run (`demo.py`, Mon 2026-12-07): 2 event types created; 3 bookings
  confirmed — Asha Verma 09:00–09:30, Ravi Kumar 09:35–10:05,
  Mina Das 10:10–10:40; a 4th booking for the already-taken 09:35 slot was
  rejected with 409; all 3 confirmations logged to `confirmations.log`.
- Screenshots above were taken from the running app and inspected — no
  clipped text, slots render correctly (booked slots no longer appear).

## Honest limitations

- Single-user, single-machine: no multi-user accounts, no Google/Outlook
  calendar sync, no payment collection, no timezones (all times are local).
- Email only sends if you configure SMTP; otherwise confirmations live in
  `confirmations.log`.
- No recurring availability exceptions (e.g. holidays) yet — turn a day off
  in the availability settings instead.

## Stack

Python 3.12, FastAPI, SQLite (stdlib — no ORM), vanilla HTML/CSS/JS.
