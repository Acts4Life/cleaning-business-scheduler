import unittest
from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

from app.scheduler import (Block, ClientSpec, Rules, add_minutes, explain_unscheduled, find_slots, make_dt,
                           propose_week, validate)

TZ = ZoneInfo("America/Chicago")
MON, TUE, WED = date(2026, 10, 12), date(2026, 10, 13), date(2026, 10, 14)
RULES = Rules()


def blk(d, hh, mm, minutes, cid=None):
    s = make_dt(d, time(hh, mm), TZ)
    return Block(s, add_minutes(s, minutes), client_id=cid)


def c(cid, **kw):
    kw.setdefault("duration_range", (120, 180))
    return ClientSpec(cid, **kw)


class SchedulerTests(unittest.TestCase):
    def v(self, cand, client, busy=(), placed=(), others=()):
        clients = {x.id: x for x in [client, *others]}
        return validate(cand, client, list(busy), list(placed), RULES, clients, TZ)

    def test_valid_placement(self):
        self.assertEqual(self.v(blk(TUE, 9, 0, 180, "m"), c("m")), [])

    def test_outside_hours_and_weekend(self):
        self.assertIn("outside_hours", self.v(blk(TUE, 7, 0, 120, "m"), c("m")))
        self.assertIn("outside_hours", self.v(blk(TUE, 15, 0, 180, "m"), c("m")))
        self.assertIn("outside_workdays", self.v(blk(date(2026, 10, 17), 9, 0, 120, "m"), c("m")))

    def test_client_days_windows_and_unavailable(self):
        cl = c("m", allowed_days=(1, 2), window_start=time(9), window_end=time(12))
        self.assertIn("client_day", self.v(blk(MON, 9, 0, 120, "m"), cl))
        self.assertIn("client_window", self.v(blk(TUE, 8, 0, 120, "m"), cl))
        self.assertIn("client_window", self.v(blk(TUE, 10, 30, 120, "m"), cl))
        cl2 = c("m", unavailable_dates={TUE})
        self.assertIn("client_unavailable", self.v(blk(TUE, 9, 0, 120, "m"), cl2))

    def test_overlap_with_personal_busy_and_other_visit(self):
        busy = [blk(TUE, 10, 0, 60)]
        self.assertIn("overlap_busy", self.v(blk(TUE, 9, 30, 120, "m"), c("m"), busy=busy))
        placed = [blk(TUE, 9, 0, 120, "l")]
        self.assertIn("overlap_placed", self.v(blk(TUE, 10, 0, 120, "m"), c("m"), placed=placed, others=[c("l")]))

    def test_travel_buffer(self):
        placed = [blk(TUE, 9, 0, 120, "l")]  # ends 11:00
        self.assertIn("travel_buffer", self.v(blk(TUE, 11, 10, 120, "m"), c("m"), placed=placed, others=[c("l")]))
        self.assertEqual(self.v(blk(TUE, 11, 20, 120, "m"), c("m"), placed=placed, others=[c("l")]), [])

    def test_daily_cap(self):
        placed = [blk(TUE, 8, 0, 240, "l")]
        self.assertIn("daily_cap", self.v(blk(TUE, 12, 30, 180, "m"), c("m"), placed=placed, others=[c("l")]))

    def test_banned_pair_same_day_not_other_day(self):
        client_b, client_c = c("client_b", banned_with={"client_c"}), c("client_c")
        placed = [blk(TUE, 8, 0, 120, "client_c")]
        self.assertIn("banned_pair", self.v(blk(TUE, 12, 0, 120, "client_b"), client_b, placed=placed, others=[client_c]))
        self.assertNotIn("banned_pair", self.v(blk(WED, 9, 0, 120, "client_b"), client_b, placed=placed, others=[client_c]))

    def test_heavy_limit(self):
        heavy_a, heavy_b = c("a", heavy=True), c("b", heavy=True)
        placed = [blk(TUE, 8, 0, 120, "a")]
        self.assertIn("heavy_limit", self.v(blk(TUE, 11, 0, 120, "b"), heavy_b, placed=placed, others=[heavy_a]))

    def test_unknown_duration_is_never_invented(self):
        unknown = ClientSpec("client_b", needs_observation=True)
        self.assertEqual(find_slots(unknown, MON, WED, [], [], RULES, {"client_b": unknown}, TZ), [])
        self.assertEqual(explain_unscheduled(unknown, MON, WED, [], [], RULES, {}, TZ), ["needs_observation"])
        nodur = ClientSpec("x")
        self.assertEqual(explain_unscheduled(nodur, MON, WED, [], [], RULES, {}, TZ), ["unknown_duration"])

    def test_preferred_weekday_ranked_first(self):
        cl = c("m", preferred_weekday=2)
        slots = find_slots(cl, MON, WED, [], [], RULES, {"m": cl}, TZ)
        self.assertEqual(slots[0].start.weekday(), 2)

    def test_propose_week_respects_fixed_and_reports_unscheduled(self):
        fixed = [Block(make_dt(TUE, time(9), TZ), add_minutes(make_dt(TUE, time(9), TZ), 180), client_id="client_c", confirmed=True)]
        client_a = c("client_a", allowed_days=(1,), duration_range=(150, 180))   # Tuesday only
        client_b = ClientSpec("client_b", needs_observation=True)
        new, uns = propose_week([client_a, client_b], TUE, TUE, [], fixed, RULES, TZ)
        self.assertEqual(len(new), 1)
        m = new[0]
        self.assertGreaterEqual(m.start, add_minutes(fixed[0].end, RULES.travel_buffer_minutes))  # after Client C + buffer
        self.assertEqual([u[0] for u in uns], ["client_b"])
        self.assertEqual(uns[0][1], ["needs_observation"])

    def test_no_slot_gives_reasons(self):
        cl = c("m", allowed_days=(1,), duration_range=(400, 420))  # longer than the day
        new, uns = propose_week([cl], TUE, TUE, [], [], RULES, TZ)
        self.assertEqual(new, [])
        self.assertEqual(uns[0][1][0], "no_free_slot")

    def test_dst_fall_back_duration_is_real_elapsed_time(self):
        # 2026-11-01 is the US fall-back date: 1:00-2:00 repeats; a 3-hour visit from 00:30 ends 02:30 local... in UTC +3h
        s = make_dt(date(2026, 11, 1), time(0, 30), TZ)
        e = add_minutes(s, 180)
        self.assertEqual((e.astimezone(ZoneInfo("UTC")) - s.astimezone(ZoneInfo("UTC"))), timedelta(hours=3))


if __name__ == "__main__":
    unittest.main()
