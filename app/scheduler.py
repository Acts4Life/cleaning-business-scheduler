"""Deterministic scheduling validator and slot finder. The model proposes; this code decides what is allowed.

Hard constraints (a violation makes a placement invalid): workdays, working hours, client allowed days and
windows, client unavailable dates, overlap with busy time or other placements, travel buffer, daily capacity,
heavy-job limit, pairing bans (same day), unknown duration (never invented).
Soft preferences only rank candidates: the client's stable/preferred day, earlier in the week, earlier in the day.

All datetimes are timezone-aware in local time (America/Chicago by default); durations are added in UTC so
daylight-saving changes never shift a visit's length.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

UTC = timezone.utc


@dataclass
class Rules:
    workdays: tuple = (0, 1, 2, 3, 4)          # Monday=0. The owner sets these.
    day_start: time = time(8, 0)
    day_end: time = time(16, 0)
    max_daily_minutes: int = 360               # total booked work minutes per day
    travel_buffer_minutes: int = 20            # minimum gap between any two blocks
    max_heavy_per_day: int = 1
    step_minutes: int = 30                     # candidate start granularity


@dataclass
class ClientSpec:
    id: str
    name: str = ""
    allowed_days: Optional[tuple] = None       # weekdays, None = any
    window_start: Optional[time] = None
    window_end: Optional[time] = None
    duration_range: Optional[tuple] = None     # (low, high) minutes; None = unknown
    heavy: bool = False
    banned_with: set = field(default_factory=set)   # client ids never booked the same day
    unavailable_dates: set = field(default_factory=set)
    preferred_weekday: Optional[int] = None    # the client's stable day, soft preference
    needs_observation: bool = False


@dataclass
class Block:
    start: datetime
    end: datetime
    label: str = ""
    client_id: Optional[str] = None
    confirmed: bool = False                    # confirmed visits stay fixed during optimization

    @property
    def minutes(self):
        return int((self.end - self.start).total_seconds() // 60)


def make_dt(d: date, t: time, tz):
    return datetime.combine(d, t, tzinfo=tz)


def add_minutes(start: datetime, minutes: int) -> datetime:
    return (start.astimezone(UTC) + timedelta(minutes=minutes)).astimezone(start.tzinfo)


def planning_minutes(client: ClientSpec) -> Optional[int]:
    """Conservative block = high end of the observed range. Unknown stays unknown (never invented)."""
    if client.needs_observation or not client.duration_range:
        return None
    return int(client.duration_range[1])


def _overlaps(a_start, a_end, b_start, b_end):
    return a_start < b_end and b_start < a_end


def validate(candidate: Block, client: ClientSpec, busy, placed, rules: Rules, clients: dict, tz) -> list:
    """Return a list of violation codes; an empty list means the placement is allowed."""
    v = []
    s, e = candidate.start.astimezone(tz), candidate.end.astimezone(tz)
    d = s.date()
    if s.weekday() not in rules.workdays:
        v.append("outside_workdays")
    if s < make_dt(d, rules.day_start, tz) or e > make_dt(d, rules.day_end, tz) or e.date() != d:
        v.append("outside_hours")
    if client.allowed_days is not None and s.weekday() not in client.allowed_days:
        v.append("client_day")
    if client.window_start and s < make_dt(d, client.window_start, tz):
        v.append("client_window")
    if client.window_end and e > make_dt(d, client.window_end, tz):
        v.append("client_window")
    if d in client.unavailable_dates:
        v.append("client_unavailable")

    buf = timedelta(minutes=rules.travel_buffer_minutes)
    for b in busy:
        if _overlaps(s, e, b.start, b.end):
            v.append("overlap_busy")
            break
    for p in placed:
        if p.client_id == candidate.client_id and p.start == candidate.start:
            continue
        if _overlaps(s, e, p.start, p.end):
            v.append("overlap_placed")
            break
    for blk in list(busy) + list(placed):
        if not _overlaps(s, e, blk.start, blk.end) and (s - blk.end < buf and blk.end <= s or blk.start - e < buf and e <= blk.start):
            if blk.start.astimezone(tz).date() == d:
                v.append("travel_buffer")
                break

    same_day = [p for p in placed if p.start.astimezone(tz).date() == d]
    if sum(p.minutes for p in same_day) + candidate.minutes > rules.max_daily_minutes:
        v.append("daily_cap")
    if client.heavy and sum(1 for p in same_day if clients.get(p.client_id, ClientSpec(p.client_id)).heavy) >= rules.max_heavy_per_day:
        v.append("heavy_limit")
    for p in same_day:
        other = clients.get(p.client_id)
        if p.client_id in client.banned_with or (other and client.id in other.banned_with):
            v.append("banned_pair")
            break
    return sorted(set(v))


def find_slots(client: ClientSpec, first_day: date, last_day: date, busy, placed, rules: Rules,
               clients: dict, tz, minutes: Optional[int] = None):
    """Valid candidate blocks ranked best first. Empty list + reason code via explain_unscheduled()."""
    minutes = minutes or planning_minutes(client)
    if not minutes:
        return []
    out = []
    d = first_day
    while d <= last_day:
        t = make_dt(d, rules.day_start, tz)
        day_end = make_dt(d, rules.day_end, tz)
        while t < day_end:
            blk = Block(t, add_minutes(t, minutes), client_id=client.id)
            if not validate(blk, client, busy, placed, rules, clients, tz):
                out.append(blk)
            t = add_minutes(t, rules.step_minutes)
        d += timedelta(days=1)
    pref = client.preferred_weekday
    out.sort(key=lambda b: (pref is not None and b.start.astimezone(tz).weekday() != pref, b.start))
    return out


def explain_unscheduled(client: ClientSpec, first_day, last_day, busy, placed, rules, clients, tz) -> list:
    """Why a client could not be placed, in plain codes (unknown_duration, no_free_slot, or the blocking rules)."""
    if planning_minutes(client) is None:
        return ["needs_observation" if client.needs_observation else "unknown_duration"]
    reasons = {}
    minutes = planning_minutes(client)
    d = first_day
    while d <= last_day:
        t = make_dt(d, rules.day_start, tz)
        while t < make_dt(d, rules.day_end, tz):
            for code in validate(Block(t, add_minutes(t, minutes), client_id=client.id), client, busy, placed, rules, clients, tz):
                reasons[code] = reasons.get(code, 0) + 1
            t = add_minutes(t, rules.step_minutes)
        d += timedelta(days=1)
    return ["no_free_slot"] + [c for c, _ in sorted(reasons.items(), key=lambda kv: -kv[1])[:3]]


def propose_week(due: list, first_day: date, last_day: date, busy, fixed, rules: Rules, tz):
    """Greedy, most-constrained-first. Confirmed/fixed blocks never move. Returns (new_blocks, unscheduled)."""
    clients = {c.id: c for c in due}
    for b in fixed:
        clients.setdefault(b.client_id, ClientSpec(b.client_id))
    placed = list(fixed)
    new, unscheduled = [], []

    def options(c):
        return len(find_slots(c, first_day, last_day, busy, placed, rules, clients, tz))
    for c in sorted(due, key=options):
        slots = find_slots(c, first_day, last_day, busy, placed, rules, clients, tz)
        if slots:
            blk = slots[0]
            new.append(blk)
            placed.append(blk)
        else:
            unscheduled.append((c.id, explain_unscheduled(c, first_day, last_day, busy, placed, rules, clients, tz)))
    return new, unscheduled
