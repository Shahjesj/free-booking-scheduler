import json, urllib.request, urllib.error
from datetime import date, timedelta

def req(method, path, data=None):
    r = urllib.request.Request("http://127.0.0.1:8891" + path, method=method,
        data=json.dumps(data).encode() if data else None,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

d = date.today() + timedelta(days=1)
while d.weekday() >= 5:
    d += timedelta(days=1)
day = d.isoformat()
print("booking day:", day, d.strftime("%A"))
for name, dur in [("30-min intro call", 30), ("60-min meeting", 60)]:
    print(req("POST", "/api/event-types",
              {"name": name, "duration_min": dur, "buffer_min": 5, "description": "Sample event type"}))
print("slots:", req("GET", f"/api/slots?event_slug=30-min-intro-call&booking_date={day}")[1]["slots"][:4])
for name, email, t in [("Asha Verma", "asha@example.com", "09:00"),
                       ("Ravi Kumar", "ravi@example.com", "09:35"),
                       ("Mina Das", "mina@example.com", "10:10")]:
    print(name, req("POST", "/api/bookings",
                    {"event_slug": "30-min-intro-call", "booking_date": day,
                     "start_time": t, "name": name, "email": email}))
print("double-book 09:35 (must be 409):",
      req("POST", "/api/bookings",
          {"event_slug": "30-min-intro-call", "booking_date": day,
           "start_time": "09:35", "name": "Intruder", "email": "x@example.com"})[0])
print("bookings:", req("GET", f"/api/bookings?booking_date={day}")[1])
print("reminders:", len(req("GET", "/api/reminders")[1]))
