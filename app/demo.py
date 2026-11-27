"""See the scheduler work with fictional data. No API keys, no accounts, no network.

  python -m app.demo

Loads sample-data/clients.json, sample-data/calendar.json and rules.example.json, then asks the
deterministic scheduler for a week plan and explains anything it could not place.
"""
import json
import os
from datetime import date, datetime, time

from app import config
from app.rules import load_rules
from app.scheduler import Block, ClientSpec, propose_week

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WHY = {
    "needs_observation": "needs a first visit to learn how long it takes",
    "unknown_duration": "no duration on record yet",
    "no_free_slot": "no slot fits this week",
    "client_day": "only certain days",
    "client_window": "only certain hours",
    "client_unavailable": "client is away",
    "overlap_busy": "clashes with your calendar",
    "overlap_placed": "clashes with another job",
    "travel_buffer": "not enough travel time",
    "daily_cap": "day already full",
    "heavy_limit": "already one heavy job that day",
    "banned_pair": "can't share a day with another client",
    "outside_hours": "outside working hours",
    "outside_workdays": "not a workday",
}


def _t(s):
    h, m = s.split(":")
    return time(int(h), int(m))


def load_clients(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)["clients"]
    out = []
    for c in raw:
        out.append(ClientSpec(
            id=c["id"], name=c["name"],
            allowed_days=tuple(DAYS[d] for d in c["allowed_days"]) if c.get("allowed_days") else None,
            window_start=_t(c["window"][0]) if c.get("window") else None,
            window_end=_t(c["window"][1]) if c.get("window") else None,
            duration_range=tuple(c["duration"]) if c.get("duration") else None,
            heavy=c.get("heavy", False),
            banned_with=set(c.get("banned_with", [])),
            unavailable_dates={date.fromisoformat(d) for d in c.get("unavailable", [])},
            preferred_weekday=DAYS[c["preferred_day"]] if c.get("preferred_day") else None,
            needs_observation=c.get("needs_observation", False)))
    return out


def load_busy(path, tz):
    with open(path, encoding="utf-8") as f:
        cal = json.load(f)
    busy = [Block(datetime.fromisoformat(b["start"]).replace(tzinfo=tz),
                  datetime.fromisoformat(b["end"]).replace(tzinfo=tz), label=b["label"]) for b in cal["busy"]]
    return busy, date.fromisoformat(cal["week"][0]), date.fromisoformat(cal["week"][1])


def main():
    tz = config.TZ
    clients = load_clients(os.path.join(ROOT, "sample-data", "clients.json"))
    busy, first, last = load_busy(os.path.join(ROOT, "sample-data", "calendar.json"), tz)
    rules = load_rules(os.path.join(ROOT, "rules.example.json"))
    names = {c.id: c.name for c in clients}

    placed, unscheduled = propose_week(clients, first, last, busy, [], rules, tz)
    print(f"Proposed week {first} to {last} (tentative, nothing booked):\n")
    for b in sorted(placed, key=lambda b: b.start):
        s, e = b.start.astimezone(tz), b.end.astimezone(tz)
        print(f"  {s:%a %b %d}  {s:%H:%M}-{e:%H:%M}  {names[b.client_id]}")
    if unscheduled:
        print("\nCould not place:")
        for cid, reasons in unscheduled:
            print(f"  {names[cid]}: " + "; ".join(WHY.get(r, r) for r in reasons))
    print("\nYour calendar this week:")
    for b in busy:
        print(f"  {b.start:%a %H:%M}-{b.end:%H:%M}  {b.label}")


if __name__ == "__main__":
    main()
