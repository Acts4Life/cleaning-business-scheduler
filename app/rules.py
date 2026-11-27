"""The owner's operating rules (workdays, hours, limits). She sets these; age/size never substitute for her judgement.
Loaded from rules.json if present (see rules.example.json), else conservative defaults."""
import json
import os
from datetime import time

from app.scheduler import Rules

_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _t(s):
    h, m = s.split(":")
    return time(int(h), int(m))


def load_rules(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rules.json")
    if not os.path.exists(path):
        return Rules()
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return Rules(workdays=tuple(_DAYS[x[:3].lower()] for x in d.get("workdays", ["mon", "tue", "wed", "thu", "fri"])),
                 day_start=_t(d.get("day_start", "08:00")), day_end=_t(d.get("day_end", "16:00")),
                 max_daily_minutes=int(d.get("max_daily_minutes", 360)),
                 travel_buffer_minutes=int(d.get("travel_buffer_minutes", 20)),
                 max_heavy_per_day=int(d.get("max_heavy_per_day", 1)), step_minutes=int(d.get("step_minutes", 30)))
