"""The burn rate, its seat rule and the brake on new work (#291)."""
import own_home  # noqa: F401  (first: this run gets its own home)
import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import board
import dashboard
import ensemble_tools
import pacing
import po_usage

H = 3600
NOW = 1_800_000_000.0
END = NOW + 100 * H


def iso(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def source(kind, percent, end=END, **window):
    return {"source": kind, "state": "ok", "windows": [{
        "kind": "seven_day", "percent": percent, "resetsAt": iso(end), "trusted": True,
        "ageSeconds": 0, "windowMinutes": 10080, "label": "7-day",
        **({"pool": "codex"} if kind == "codex" else {}), **window}]}


def snapshot(claude=50.0, codex=50.0, now=NOW):
    return {"checkedAt": now, "warnPercent": 80, "alarmPercent": 95, "plans": {},
            "sources": [source("claude", claude), source("codex", codex)]}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, value in (("DASHBOARD_DIR", self.dir),
                            ("SETTINGS_FILE", self.dir / "settings.json")):
            p = mock.patch.object(dashboard, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(pacing._CACHE.update, path=None, data=None)
        pacing._CACHE.update(path=None, data=None)
        p = mock.patch.object(dashboard, "_blocked_kinds", return_value={})
        p.start()
        self.addCleanup(p.stop)

    def history(self, key, rise_per_hour, start=30.0, hours=30, end=END, now=NOW):
        for h in range(hours, -1, -1):
            pacing.note(key, now - h * H, start + (hours - h) * rise_per_hour, end)

    def engaged_state(self, why="Claude heading for 120%", until="the projection falls"):
        pacing._state()["brake"].update(on=True, since=NOW - 7 * H, episode=1, why=why, until=until)


class History(Base):
    def test_too_few_samples_and_short_history_are_unknown(self):
        self.assertEqual(pacing.burn("claude", 40, END, NOW)["state"], "unknown")
        for h in (2, 1, 0):
            pacing.note("claude", NOW - h * H, 40.0, END)
        self.assertEqual(pacing.burn("claude", 40, END, NOW)["why"], "too little history")

    def test_a_floor_is_unknown(self):
        self.history("claude", 1)
        self.assertEqual(pacing.burn("claude", 60, END, NOW, True)["state"], "unknown")

    def test_rate_is_the_weeks_average(self):
        self.history("claude", 1.0)     # 30 -> 60 over 30 h: a busy day does not count more
        seen = pacing.burn("claude", 60.0, END, NOW)
        rate = 60.0 / (168 - 100)
        self.assertAlmostEqual(seen["ratePerHour"], rate, places=2)
        self.assertAlmostEqual(seen["projected"], 60 + rate * 100, places=0)

    def test_the_average_counts_a_whole_day_at_least(self):
        end = NOW + 165 * H             # three hours into the week
        self.history("claude", 1.0, start=0, hours=3, end=end)
        seen = pacing.burn("claude", 3.0, end, NOW)
        self.assertAlmostEqual(seen["ratePerHour"], 3.0 / 24, delta=0.01)
        self.assertLess(seen["projected"], 30)

    def test_a_jump_after_a_gap_moves_the_projection_only_by_the_jump(self):
        self.history("claude", 0.0, start=22, hours=6)
        before = pacing.burn("claude", 22.0, END, NOW)["projected"]
        pacing.note("claude", NOW + 10 * H, 27.0, END)      # ten hours of no readings
        after = pacing.burn("claude", 27.0, END, NOW + 10 * H)["projected"]
        self.assertAlmostEqual(after, 27.0 * 168 / 78, places=0)
        self.assertLess(after - before, 5 * 168 / 68)

    def test_a_stale_lower_reading_counts_the_last_trusted_one(self):
        self.history("claude", 0.0, start=27, hours=4)
        self.assertTrue(pacing.note("claude", NOW + 60, 6.0, END))     # a stale session
        self.assertEqual(pacing.burn("claude", 6.0, END, NOW + 60)["projected"],
                         pacing.burn("claude", 27.0, END, NOW + 60)["projected"])

    def test_a_quiet_night_does_not_swing_it(self):
        self.history("claude", 1.0, hours=24)
        busy = pacing.burn("claude", 54.0, END, NOW)["projected"]
        quiet = pacing.burn("claude", 54.0, END, NOW + 6 * H)["projected"]
        self.assertLess(quiet, busy)
        self.assertGreater(quiet, busy * 0.7)

    def test_a_fall_restarts_the_history_only_once_it_holds(self):
        self.history("codex:codex", 1.0, start=60)
        self.assertEqual(pacing.burn("codex:codex", 90, END, NOW)["state"], "known")
        self.assertTrue(pacing.note("codex:codex", NOW + 60, 48.0, END))
        self.assertFalse(pacing.note("codex:codex", NOW + 2 * H, 48.0, END))
        self.assertEqual(len(pacing._state()["series"]["codex:codex"]["samples"]), 31)
        self.assertTrue(pacing.note("codex:codex", NOW + 60 + 2 * H, 48.0, END))
        self.assertEqual(len(pacing._state()["series"]["codex:codex"]["samples"]), 1)
        self.assertEqual(pacing.burn("codex:codex", 48, END, NOW + 3 * H)["state"], "unknown")

    def test_a_fall_that_does_not_hold_is_forgotten(self):
        self.history("claude", 0.0, start=27, hours=4)
        pacing.note("claude", NOW + 60, 6.0, END)
        self.assertTrue(pacing.note("claude", NOW + 120, 27.0, END))
        self.assertNotIn("fall", pacing._state()["series"]["claude"])
        pacing.note("claude", NOW + 3 * H, 6.0, END)
        self.assertEqual(len(pacing._state()["series"]["claude"]["samples"]), 5)

    def test_a_reading_of_an_older_week_is_dropped(self):
        self.history("claude", 0.0, start=3, hours=4)
        self.assertFalse(pacing.note("claude", NOW + 60, 73.0, END - 7 * 24 * H))
        self.assertEqual(pacing._state()["series"]["claude"]["reset"], END)

    def test_a_one_point_dip_and_reset_drift_do_not_restart(self):
        self.history("claude", 0.0, hours=4)
        pacing.note("claude", NOW + 1000, 29.0, END + 600)
        self.assertGreater(len(pacing._state()["series"]["claude"]["samples"]), 1)

    def test_a_moved_reset_restarts(self):
        self.history("claude", 0.0, hours=4)
        pacing.note("claude", NOW + 1000, 30.0, END + 3 * H)
        self.assertEqual(len(pacing._state()["series"]["claude"]["samples"]), 1)

    def test_same_reading_is_sampled_every_15_minutes(self):
        pacing.note("claude", NOW, 10.0, END)
        self.assertFalse(pacing.note("claude", NOW + 60, 10.0, END))
        self.assertTrue(pacing.note("claude", NOW + 901, 10.0, END))

    def test_history_keeps_one_sample_older_than_it_trims(self):
        self.history("claude", 0.1, hours=60)
        samples = pacing._state()["series"]["claude"]["samples"]
        self.assertLess(samples[1][0] - (NOW - 36 * H), H + 1)
        self.assertLessEqual(samples[0][0], NOW - 36 * H)

    def test_survives_a_restart(self):
        self.history("claude", 1.0)
        pacing._save()
        before = pacing.burn("claude", 60.0, END, NOW)
        pacing._CACHE.update(path=None, data=None)
        self.assertEqual(pacing.burn("claude", 60.0, END, NOW), before)

    def test_a_bad_file_reads_as_no_history(self):
        (self.dir / "pace-history.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(pacing.burn("claude", 40, END, NOW)["state"], "unknown")

    def test_sample_skips_untrusted_and_reads_each_codex_pool(self):
        snap = snapshot()
        reserve = dict(snap["sources"][1]["windows"][0], pool="reserve", percent=5)
        snap["sources"][1]["windows"].append(reserve)
        snap["sources"][0]["windows"][0]["trusted"] = False
        pacing.sample(snap)
        self.assertEqual(set(pacing._state()["series"]), {"codex:codex", "codex:reserve"})

    def test_kind_pace_carries_the_burn(self):
        self.history("claude", 1.0)
        paced = dashboard._kind_pace(snapshot(60), "claude", now=NOW)
        self.assertEqual(paced["burn"]["state"], "known")
        self.assertEqual(dashboard._kind_pace(snapshot(60), "codex", now=NOW)["burn"]["state"],
                         "unknown")


class SeatChoice(Base):
    def decide(self, preferred, claude=30, codex=30, margin=10):
        pace = {"enabled": True, "prefer": "", "margin": margin, "hysteresis": 25,
                "weights": {"claude": 20, "codex": 5}, "labels": {}, "sources": {}}
        return dashboard.choose_agent_kind_for_seat(
            preferred, snapshot(claude, codex), installed=lambda k: True, pace=pace, now=NOW)

    def test_a_kind_past_its_week_gives_the_seat_to_the_other(self):
        self.history("claude", 1.0, start=20)      # 50 now, heading well past 110
        self.history("codex:codex", 0.0, start=30)
        d = self.decide("claude")
        self.assertEqual((d["chosenKind"], d["decision"]), ("codex", "switch_projection"))
        self.assertIn("heading for", dashboard._projection_reason(d))

    def test_raised_margin_reaches_projection_seat_choice_limit(self):
        self.history("claude", 0.5, start=30)
        self.history("codex:codex", 0.0, start=30)
        self.assertEqual(self.decide("claude", margin=10)["decision"], "switch_projection")
        self.assertNotEqual(self.decide("claude", margin=20)["decision"], "switch_projection")

    def test_saved_margin_reaches_seat_choice_without_restart(self):
        (self.dir / "settings.json").write_text(
            json.dumps({"paceMarginPoints": 20}), encoding="utf-8")
        self.history("claude", 0.5, start=30)
        self.history("codex:codex", 0.0, start=30)
        d = dashboard.choose_agent_kind_for_seat(
            "claude", snapshot(), installed=lambda k: True, now=NOW)
        self.assertEqual(d["pace"]["marginPoints"], 20)
        self.assertNotEqual(d["decision"], "switch_projection")

    def test_nan_margin_falls_back_to_default(self):
        (self.dir / "settings.json").write_text(
            '{"paceMarginPoints": NaN}', encoding="utf-8")
        self.assertEqual(dashboard.pace_settings(snapshot())["margin"], 10)

    def test_natural_margin_is_not_the_saved_one(self):
        self.assertEqual(dashboard.pace_view(snapshot())["naturalMarginPoints"], 10)
        (self.dir / "settings.json").write_text(
            '{"paceMarginPoints": 20}', encoding="utf-8")
        view = dashboard.pace_view(snapshot())
        self.assertEqual((view["marginPoints"], view["naturalMarginPoints"]), (20, 10))

    def test_balance_cannot_move_a_seat_onto_the_kind_running_out(self):
        self.history("claude", 0.0, start=30)
        self.history("codex:codex", 1.0, start=20)
        d = self.decide("codex", claude=30, codex=30)
        self.assertEqual(d["decision"], "switch_projection")
        d = self.decide("claude", claude=30, codex=30)
        self.assertEqual((d["chosenKind"], d["decision"]), ("claude", "preferred_projection"))

    def test_unknown_leaves_the_old_rule(self):
        self.history("claude", 1.0, start=20)
        self.assertNotIn("projection", self.decide("claude")["decision"])

    def test_the_warning_guard_stays_first(self):
        self.history("claude", 1.0, start=55)
        self.history("codex:codex", 0.0, start=30)
        self.assertEqual(self.decide("claude", claude=85)["decision"], "switch_warning")

    def test_prefer_is_untouched(self):
        self.history("claude", 1.0, start=20)
        self.history("codex:codex", 0.0, start=30)
        pace = {"enabled": True, "prefer": "claude", "margin": 10, "hysteresis": 25,
                "weights": {}, "labels": {}, "sources": {}}
        d = dashboard.choose_agent_kind_for_seat("claude", snapshot(), installed=lambda k: True,
                                                 pace=pace, now=NOW)
        self.assertEqual((d["chosenKind"], d["decision"]), ("claude", "prefer_setting"))


class BrakeBase(Base):
    def setUp(self):
        super().setUp()
        self.snap = snapshot(30, 30)
        for target, value in ((dashboard.usage, self.snap),):
            p = mock.patch.object(target, "snapshot", return_value=value)
            p.start()
            self.addCleanup(p.stop)
        agent = mock.Mock(installed=lambda: True, display_name="Agent")
        p = mock.patch.object(dashboard.agents, "get_agent", return_value=agent)
        p.start()
        self.addCleanup(p.stop)
        self.projects = [{"id": "p", "name": "P", "poRoomId": "po"}]
        p = mock.patch.object(dashboard, "load_projects", side_effect=lambda: self.projects)
        p.start()
        self.addCleanup(p.stop)
        self.delivered = []
        self.deliver_ok = True
        def deliver(project, text):
            self.delivered.append(text)
            return self.deliver_ok
        p = mock.patch.object(board, "deliver", side_effect=deliver)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(pacing, "_note_use", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.rooms = {}
        def patch_room(rid, **fields):
            self.rooms[rid].update(fields)
            return self.rooms[rid]
        for name, fn in (("patch_room", patch_room),
                         ("list_rooms", lambda copy_rooms=True: list(self.rooms.values())),
                         ("get_room", lambda rid, **kw: self.rooms.get(rid))):
            p = mock.patch.object(dashboard.chatroom, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.started = []
        launcher = mock.Mock()
        launcher._resume_room.side_effect = self.start
        p = mock.patch.object(dashboard, "hub_launcher", return_value=launcher)
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("_room_is_live", lambda r: False),
                            ("workflow_of", lambda r: r.get("workflow", "todo"))):
            p = mock.patch.object(dashboard, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        self.setting("hold")

    def start(self, room):
        self.started.append(room["id"])
        pacing.clear_hold(room)

    def setting(self, value):
        self.mode = value
        (self.dir / "settings.json").write_text(json.dumps({"paceBrake": value}), encoding="utf-8")

    def room(self, rid, priority, no=1, **fields):
        self.rooms[rid] = {"id": rid, "priority": priority, "no": no, "title": rid, **fields}
        return self.rooms[rid]

    def both_over(self):
        self.history("claude", 1.0, start=20)
        self.history("codex:codex", 1.0, start=20)


class Brake(BrakeBase):
    def test_raised_margin_raises_brake_limit(self):
        (self.dir / "settings.json").write_text(
            json.dumps({"paceBrake": "hold", "paceMarginPoints": 20}), encoding="utf-8")
        pacing._step("hold", {"lowest": 115, "kinds": {}}, NOW)
        self.assertFalse(pacing._state()["brake"]["on"])
        self.assertEqual(pacing.view()["limit"], 120)

    def both_over_again(self, now):
        pacing._state()["series"].clear()
        self.history("claude", 1.0, start=40, now=now)
        self.history("codex:codex", 1.0, start=40, now=now)

    def outage(self, stale=True):
        """Every reading goes stale: trusted no more, as after hours with no turn."""
        for src in self.snap["sources"]:
            src["windows"][0]["trusted"] = not stale

    def calm(self):
        pacing._state()["series"].clear()
        self.history("claude", 0.0, start=30)
        self.history("codex:codex", 0.0, start=30)

    def test_engages_only_when_every_usable_kind_is_over(self):
        self.history("claude", 1.0, start=20)
        self.history("codex:codex", 0.0, start=30)
        pacing.tick(NOW)
        self.assertFalse(pacing._state()["brake"]["on"])
        pacing._state()["series"].clear()
        self.both_over()
        pacing.tick(NOW)
        self.assertTrue(pacing._state()["brake"]["on"])

    def test_a_spent_kind_does_not_count(self):
        self.history("claude", 1.0, start=20)
        self.snap["sources"][1]["windows"][0]["percent"] = 100
        pacing.tick(NOW)
        self.assertTrue(pacing._state()["brake"]["on"])

    def test_a_usable_kind_unknown_is_no_brake(self):
        self.history("claude", 1.0, start=20)
        pacing.tick(NOW)
        self.assertFalse(pacing._state()["brake"]["on"])

    def test_no_usable_kind_is_no_brake(self):
        self.both_over()
        for s in self.snap["sources"]:
            s["windows"][0]["percent"] = 100
        pacing.tick(NOW)
        self.assertFalse(pacing._state()["brake"]["on"])

    def test_a_week_about_to_reset_is_never_out(self):
        end = NOW + 6 * H
        self.snap["sources"][0]["windows"][0]["resetsAt"] = iso(end)
        self.history("claude", 2.0, start=20, end=end)
        self.history("codex:codex", 1.0, start=20)
        pacing.tick(NOW)
        self.assertFalse(pacing._state()["brake"]["on"])

    def test_priority_split_and_po_room(self):
        self.both_over()
        pacing.tick(NOW)
        self.assertIsNotNone(pacing.hold(self.room("m", 3), "agent", NOW))
        self.assertIsNotNone(pacing.hold(self.room("l", 4), "agent", NOW))
        self.assertIsNone(pacing.hold(self.room("h", 2), "agent", NOW))
        self.assertIsNone(pacing.hold(self.room("x", 1), "agent", NOW))
        self.assertIsNone(pacing.hold(self.room("po", 3), "agent", NOW))
        self.assertIn("heading for", self.rooms["m"]["paceHold"]["why"])

    def test_a_failed_read_keeps_the_brake_as_it_was(self):
        with mock.patch.object(dashboard.usage, "snapshot", side_effect=OSError("no")):
            pacing.tick(NOW)
            self.assertIsNone(pacing.hold(self.room("m", 3), "agent", NOW))
        self.both_over()
        pacing.tick(NOW)
        with mock.patch.object(dashboard.usage, "snapshot", side_effect=OSError("no")):
            pacing.tick(NOW + 60)
            self.assertIsNotNone(pacing.hold(self.room("m", 3), "agent", NOW + 60))

    def test_tick_survives_unreadable_settings_by_starting(self):
        with mock.patch.object(dashboard, "load_settings", side_effect=ValueError("bad")):
            self.assertIsNone(pacing.hold(self.room("m", 3), "agent", NOW))

    def test_off_and_tell_only_never_hold(self):
        self.both_over()
        pacing.tick(NOW)
        for mode in ("tell", "off"):
            self.setting(mode)
            self.assertIsNone(pacing.hold(self.room("m", 3), "agent", NOW))

    def test_release_order_and_one_a_tick(self):
        self.both_over()
        pacing.tick(NOW)
        self.room("late", 4, no=1)
        self.room("first", 3, no=9)
        self.room("second", 3, no=10)
        for rid in ("late", "first", "second"):
            pacing.hold(self.rooms[rid], "agent", NOW)
        self.calm()
        pacing.tick(NOW + 7 * H)
        self.assertEqual(self.started, ["first"])
        pacing.tick(NOW + 7 * H + 60)
        pacing.tick(NOW + 7 * H + 120)
        self.assertEqual(self.started, ["first", "second", "late"])
        self.assertFalse(self.rooms["late"]["paceHold"])

    def test_dwell_and_hysteresis_keep_it_on(self):
        self.both_over()
        pacing.tick(NOW)
        self.calm()
        pacing.tick(NOW + H)
        self.assertTrue(pacing._state()["brake"]["on"])
        pacing.tick(NOW + 7 * H)
        self.assertFalse(pacing._state()["brake"]["on"])

    def test_a_task_raised_to_high_starts_at_once(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("m", 3)
        pacing.hold(room, "agent", NOW)
        pacing.tick(NOW + 60)
        self.assertEqual(self.started, [])
        room["priority"] = 2
        pacing.tick(NOW + 120)
        self.assertEqual(self.started, ["m"])

    def test_an_outage_keeps_the_state_and_tells_nobody(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        self.delivered.clear()
        episode = pacing._state()["brake"]["episode"]
        self.outage()
        for later in (60, H, 5 * H):
            pacing.tick(NOW + later)
        self.assertEqual(self.started, [])
        self.assertTrue(pacing._state()["brake"]["on"])
        self.assertEqual(self.delivered, [])
        self.outage(False)
        pacing.tick(NOW + 5 * H + 60)
        self.assertEqual(pacing._state()["brake"]["episode"], episode)
        self.assertEqual(self.delivered, [])

    def test_an_outage_keeps_holding_new_starts(self):
        self.both_over()
        pacing.tick(NOW)
        self.outage()
        pacing.tick(NOW + 60)
        self.assertIsNotNone(pacing.hold(self.room("m", 3), "agent", NOW + 120))

    def test_an_outage_lasts_until_the_week_resets_and_says_only_that(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        self.delivered.clear()
        self.outage()
        for later in (60, 6 * H, 24 * H, 100 * H - 1):
            pacing.tick(NOW + later)
        self.assertEqual(self.started, [])
        self.assertTrue(pacing._state()["brake"]["on"])
        self.assertEqual(self.delivered, [])
        pacing.tick(END)
        pacing.tick(END + 60)
        self.assertEqual(self.started, ["m"])
        self.assertEqual(len(self.delivered), 1)
        self.assertTrue(self.delivered[0].startswith("Pacing brake off: the week reset"))

    def test_a_kind_with_room_and_little_history_releases_after_the_dwell(self):
        self.both_over()
        pacing.tick(NOW)
        pacing._state()["series"].pop("codex:codex")    # one trusted reading, no history
        pacing.note("codex:codex", NOW, 5.0, END)
        self.snap["sources"][1]["windows"][0]["percent"] = 5
        pacing.tick(NOW + H)
        self.assertTrue(pacing._state()["brake"]["on"])
        pacing.tick(NOW + 7 * H)
        self.assertFalse(pacing._state()["brake"]["on"])
        self.assertEqual(pacing._state()["brake"]["ended"], "recovered")

    def test_turning_it_off_releases_and_says_so_once(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        self.delivered.clear()
        self.setting("off")
        pacing.tick(NOW + 60)
        pacing.tick(NOW + 120)
        self.assertEqual(self.started, ["m"])
        self.assertEqual(self.delivered, [])        # three hours after the engage at the soonest
        pacing.tick(NOW + 3 * H)
        pacing.tick(NOW + 3 * H + 60)
        self.assertEqual(len(self.delivered), 1)
        self.assertIn("turned off in Settings", self.delivered[0])

    def test_a_po_hears_of_the_brake_at_most_every_three_hours(self):
        self.both_over()
        pacing.tick(NOW)
        self.calm()
        pacing.tick(NOW + 7 * H)                    # released and told
        self.both_over_again(NOW + 8 * H)
        pacing.tick(NOW + 8 * H)
        self.assertTrue(pacing._state()["brake"]["on"])
        self.assertEqual(len(self.delivered), 2)
        pacing.tick(NOW + 10 * H - 1)
        self.assertEqual(len(self.delivered), 2)
        pacing.tick(NOW + 10 * H)
        self.assertEqual(len(self.delivered), 3)
        self.assertTrue(self.delivered[2].startswith("Pacing brake on"))

    def test_new_work_stays_held_through_the_dwell(self):
        self.both_over()
        pacing.tick(NOW)
        self.calm()
        pacing.tick(NOW + H)
        self.assertTrue(pacing._state()["brake"]["on"])
        self.assertIsNotNone(pacing.hold(self.room("m", 3), "agent", NOW + H))

    def test_a_failing_stage_never_stops_the_release(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        self.calm()
        for target, name in ((pacing, "_tell"), (pacing, "_save"), (pacing, "sample"),
                             (pacing, "_note_use"), (pacing, "_judge")):
            self.started.clear()
            self.rooms["m"]["paceHold"] = {"at": NOW}
            pacing._state()["brake"].update(on=False)
            with mock.patch.object(target, name, side_effect=OSError("no")):
                pacing.tick(NOW + 7 * H)
            self.assertEqual(self.started, ["m"], name)

    def test_a_failing_usage_reading_keeps_the_brake(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        with mock.patch.object(dashboard.usage, "snapshot", side_effect=OSError("no")):
            pacing.tick(NOW + 2 * H)
        self.assertEqual(self.started, [])
        self.assertTrue(pacing._state()["brake"]["on"])

    def test_no_lock_over_a_delivery_and_usage_reads_never_wait(self):
        seen = []
        def free():
            got = pacing._LOCK.acquire(blocking=False)
            if got:
                pacing._LOCK.release()
            seen.append(got)
        def deliver(project, text):
            thread = threading.Thread(target=free)
            thread.start()
            thread.join()
            return True
        self.both_over()
        with mock.patch.object(board, "deliver", side_effect=deliver):
            pacing.tick(NOW)
        self.assertEqual(seen, [True])
        out = []
        with pacing._LOCK:
            thread = threading.Thread(target=lambda: out.extend(
                [pacing.view(), pacing.burn("claude", 50.0, END, NOW)]))
            thread.start()
            thread.join(5)
        self.assertEqual(len(out), 2)

    def gated(self, satisfied):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 3, launched=False, after=[{"task": "t"}],
                         paceHold={"at": NOW, "by": "gate"})
        self.calm()
        gate =(["#1 merged"], NOW) if satisfied else ([], 0)
        with (mock.patch.object(board, "gate_state", return_value=gate),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"),
              mock.patch.object(dashboard, "task_label", return_value="#2")):
            pacing.tick(NOW + 7 * H)
        return room

    def test_a_gate_already_claimed_is_not_claimed_twice(self):
        room = self.room("g", 3, launched=False, after=[{"task": "t"}],
                         gateAction={"result": "started", "notice": "first"})
        stale = dict(room, gateAction=None)
        with mock.patch.object(board, "gate_state", return_value=(["#1 merged"], NOW)):
            board.start_gated(stale, NOW)
        self.assertEqual(room["gateAction"]["notice"], "first")
        self.assertEqual(self.started, [])

    def test_a_room_that_cannot_be_handled_gives_way_to_the_next(self):
        self.room("bad", 3, no=1, paceHold={"at": NOW})
        self.room("good", 3, no=2, paceHold={"at": NOW})
        real = pacing.clear_hold
        def clear(room):
            if room["id"] == "bad":
                raise OSError("no")
            real(room)
        dashboard.hub_launcher.return_value._resume_room.side_effect = None
        def start(room):
            if room["id"] == "bad":
                raise RuntimeError("no")
            self.started.append(room["id"])
        dashboard.hub_launcher.return_value._resume_room.side_effect = start
        with (mock.patch.object(pacing, "clear_hold", side_effect=clear),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p")):
            pacing._release("hold")
        self.assertEqual(self.started, ["good"])

    def test_a_waiting_card_follows_the_brake(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("m", 3)
        pacing.hold(room, "agent", NOW)
        pacing._state()["brake"].update(why="new why", until="new until")
        pacing._release("hold")
        self.assertEqual((room["paceHold"]["why"], room["paceHold"]["until"]),
                         ("new why", "new until"))
        self.assertEqual(self.started, [])

    def test_a_setting_that_cannot_be_read_changes_nothing(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        self.delivered.clear()
        with mock.patch.object(pacing, "mode", side_effect=ValueError("bad")):
            pacing.tick(NOW + 2 * H)
        self.assertEqual(self.started, [])
        self.assertEqual(self.delivered, [])

    def test_one_room_that_fails_the_look_does_not_stop_the_others(self):
        self.room("bad", 3, no=1, paceHold={"at": NOW})
        self.room("good", 3, no=2, paceHold={"at": NOW})
        def live(room):
            if room["id"] == "bad":
                raise OSError("no")
            return False
        with mock.patch.object(dashboard, "_room_is_live", side_effect=live):
            pacing._release("hold")
        self.assertEqual(self.started, ["good"])

    def stop(self, room):
        ctx = {"projectId": "p", "room": {"id": "other"}, "identity": "x"}
        with (mock.patch.object(ensemble_tools, "_load_target", return_value=room),
              mock.patch.object(ensemble_tools, "_check_write_scope"),
              mock.patch.object(ensemble_tools, "_not_self"),
              mock.patch.object(ensemble_tools, "_status", return_value="draft")):
            return ensemble_tools._stop_task(ctx, {"taskId": room["id"]}, mock.Mock())

    def test_stopping_a_held_task_cancels_it(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("m", 3, launched=False)
        pacing.hold(room, "agent", NOW)
        self.assertIn("will not start", self.stop(room)["note"])
        self.assertFalse(room["paceHold"])
        self.calm()
        pacing.tick(NOW + 7 * H)
        self.assertEqual(self.started, [])

    def test_stopping_a_held_gated_task_uses_its_gate_up(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 3, launched=False, after=[{"task": "t"}], paceHold={"at": NOW})
        self.stop(room)
        self.assertEqual(room["gateAction"]["result"], "stopped")
        self.calm()
        with (mock.patch.object(dashboard.chatroom, "_listed_copy", side_effect=lambda r: r),
              mock.patch.object(dashboard, "load_session_projects", return_value={}),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"),
              mock.patch.object(board, "gate_state", return_value=(["#1 merged"], NOW)),
              mock.patch.object(board, "_save"), mock.patch.object(board, "_load", return_value={})):
            board.check(self.projects[0], NOW + 7 * H)
        self.assertEqual(self.started, [])

    def test_a_stopped_held_gated_task_is_no_board_news(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 2, launched=False, after=[{"task": "t"}],
                         paceHold={"at": NOW, "by": "gate"})
        self.stop(room)
        self.delivered.clear()
        self.check_board(NOW)
        self.check_board(NOW + 3600)
        self.assertEqual(self.delivered, [])

    def test_a_held_task_that_gets_told_is_no_board_news(self):
        self.both_over()
        pacing.tick(NOW)
        self.room("t", 3, launched=False, after=[{"task": "x"}], onReady="tell",
                  gateAction={"result": "tell", "told": NOW}, paceHold={"at": NOW})
        with (mock.patch.object(dashboard.chatroom, "_listed_copy", side_effect=lambda r: r),
              mock.patch.object(dashboard, "load_session_projects", return_value={}),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"),
              mock.patch.object(board, "gate_state", return_value=(["#1 merged"], NOW)),
              mock.patch.object(board, "_save"), mock.patch.object(board, "_load", return_value={})):
            board.check(self.projects[0], NOW)
            board.check(self.projects[0], NOW + 3600)
        self.assertEqual([t for t in self.delivered if "idle" in t.lower()], [])

    def test_a_gated_task_goes_the_gates_way(self):
        room = self.gated(True)
        self.assertEqual(self.started, ["g"])
        self.assertEqual(room["gateAction"]["result"], "started")
        self.assertIn("started", room["gateAction"]["notice"])

    def check_board(self, now):
        with (mock.patch.object(dashboard.chatroom, "_listed_copy", side_effect=lambda r: r),
              mock.patch.object(dashboard, "load_session_projects", return_value={}),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"),
              mock.patch.object(dashboard, "task_label", return_value="#2"),
              mock.patch.object(board, "gate_state", return_value=(["#1 merged"], now)),
              mock.patch.object(board, "_save"), mock.patch.object(board, "_load", return_value={})):
            board.check(self.projects[0], now)

    def release_after_recovery(self):
        self.calm()
        with mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"):
            pacing.tick(NOW + 7 * H)

    def test_an_agent_start_of_a_gated_draft_starts_after_the_brake(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 3, launched=False, after=[{"task": "t"}])
        pacing.hold(room, "agent", NOW)
        self.check_board(NOW + 60)                  # the board's look must not make it the gate's
        self.assertEqual(room["paceHold"]["by"], "agent")
        self.release_after_recovery()
        self.assertEqual(self.started, ["g"])

    def test_an_agent_start_of_a_gate_held_task_is_kept(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 3, launched=False, after=[{"task": "t"}])
        pacing.hold(room, "gate", NOW)
        pacing.hold(room, "agent", NOW)
        self.assertEqual(room["paceHold"]["by"], "agent")
        self.release_after_recovery()
        self.assertEqual(self.started, ["g"])

    def test_a_start_whose_mark_will_not_clear_is_still_the_ticks_one_start(self):
        self.room("a", 3, no=1, paceHold={"at": NOW})
        self.room("b", 3, no=2, paceHold={"at": NOW})
        real = pacing.clear_hold
        def clear(room):
            if room["id"] == "a":
                raise OSError("no")
            real(room)
        dashboard.hub_launcher.return_value._resume_room.side_effect = (
            lambda room: self.started.append(room["id"]))
        with mock.patch.object(pacing, "clear_hold", side_effect=clear):
            pacing._release("hold")
        self.assertEqual(self.started, ["a"])

    def test_a_relaunch_of_a_stopped_gated_task_starts_after_the_brake(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 3, launched=True, after=[{"task": "t"}],
                         gateAction={"result": "started", "told": NOW})
        pacing.hold(room, "agent", NOW)
        self.release_after_recovery()
        self.assertEqual(self.started, ["g"])

    def test_a_start_after_a_tell_starts_after_the_brake(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("t", 3, launched=False, after=[{"task": "x"}], onReady="tell",
                         gateAction={"result": "tell", "told": NOW})
        pacing.hold(room, "agent", NOW)
        self.release_after_recovery()
        self.assertEqual(self.started, ["t"])

    def test_a_gate_hold_whose_start_failed_is_not_retried(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("g", 3, launched=False, after=[{"task": "t"}],
                         gateAction={"result": "failed", "told": NOW})
        pacing.hold(room, "gate", NOW)
        self.release_after_recovery()
        self.assertEqual(self.started, [])
        self.assertFalse(room["paceHold"])

    def test_a_failed_mark_clear_does_not_undo_a_start(self):
        handler = mock.Mock(spec=[])
        room = {"id": "m", "participants": [], "paceHold": {"at": NOW}}
        ended = []
        with (mock.patch.object(dashboard.rotation, "room_rotating", return_value=False),
              mock.patch.object(dashboard.rotation, "launch_lock", return_value=mock.MagicMock()),
              mock.patch.object(dashboard, "unrecorded_room_ptys", return_value=[]),
              mock.patch.object(dashboard, "room_ptys", side_effect=[[], [{"id": "new"}]]),
              mock.patch.object(dashboard.running_rooms, "note_started"),
              mock.patch.object(dashboard.ptyrun, "kill", side_effect=ended.append),
              mock.patch.object(dashboard.chatroom, "patch_room", side_effect=OSError("locked"))):
            out = dashboard.Handler._launch_guarded(handler, room, lambda r: [{"ptyId": "new"}], room)
        self.assertEqual(out, [{"ptyId": "new"}])
        self.assertEqual(ended, [])

    def test_a_gate_that_reopened_while_held_does_not_start(self):
        room = self.gated(False)
        self.assertEqual(self.started, [])
        self.assertFalse(room.get("gateAction"))
        self.assertFalse(room["paceHold"])

    def test_one_tell_per_engage_and_release(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.tick(NOW + 60)
        self.assertEqual(len(self.delivered), 1)
        self.assertTrue(self.delivered[0].startswith("Pacing brake on"))
        self.calm()
        pacing.tick(NOW + 7 * H)
        pacing.tick(NOW + 7 * H + 60)
        self.assertEqual(len(self.delivered), 2)
        self.assertTrue(self.delivered[1].startswith("Pacing brake off"))

    def test_a_failed_delivery_is_retried_once_it_lands(self):
        self.both_over()
        self.deliver_ok = False
        pacing.tick(NOW)
        self.deliver_ok = True
        pacing.tick(NOW + 60)
        pacing.tick(NOW + 120)
        self.assertEqual(len(self.delivered), 2)

    def test_tell_only_tells_and_holds_nothing(self):
        self.setting("tell")
        self.both_over()
        pacing.tick(NOW)
        self.assertIn("Tell only", self.delivered[0])

    def test_off_tells_nothing(self):
        self.setting("off")
        self.both_over()
        pacing.tick(NOW)
        self.assertEqual(self.delivered, [])
        self.assertFalse(pacing._state()["brake"]["on"])

    def test_tells_survive_a_restart_once(self):
        self.both_over()
        pacing.tick(NOW)
        pacing._CACHE.update(path=None, data=None)
        pacing.tick(NOW + 60)
        self.assertEqual(len(self.delivered), 1)

    def test_a_failed_start_goes_to_the_po_and_is_not_retried(self):
        self.both_over()
        pacing.tick(NOW)
        pacing.hold(self.room("m", 3), "agent", NOW)
        self.calm()
        dashboard.hub_launcher.return_value._resume_room.side_effect = RuntimeError("no")
        with mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"):
            pacing.tick(NOW + 7 * H)
        self.assertFalse(self.rooms["m"]["paceHold"])
        self.assertIn("could not start", self.delivered[-1])

    def test_a_done_or_running_task_loses_its_mark(self):
        self.both_over()
        pacing.tick(NOW)
        self.room("m", 3, paceHold={"at": NOW}, workflow="done")
        pacing.tick(NOW + 60)
        self.assertFalse(self.rooms["m"]["paceHold"])
        self.assertEqual(self.started, [])

    def test_agent_start_is_held_and_says_why(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("m", 3, launched=False)
        handler = mock.Mock()
        ctx = {"projectId": "p", "room": {"id": "other"}, "identity": "x"}
        with (mock.patch.object(ensemble_tools, "_load_target", return_value=room),
              mock.patch.object(ensemble_tools, "_check_write_scope"),
              mock.patch.object(ensemble_tools, "_not_self"),
              mock.patch.object(ensemble_tools, "_status", return_value="draft"),
              mock.patch.object(pacing.time, "time", return_value=NOW)):
            out = ensemble_tools._start_task(ctx, {"taskId": "m"}, handler)
        self.assertTrue(out["held"])
        self.assertIn("pacing brake", out["note"])
        handler._resume_room.assert_not_called()

    def test_a_high_agent_start_goes_through(self):
        self.both_over()
        pacing.tick(NOW)
        room = self.room("h", 2, launched=True)
        handler = mock.Mock()
        handler._resume_room.return_value = {}
        ctx = {"projectId": "p", "room": {"id": "other"}, "identity": "x"}
        with (mock.patch.object(ensemble_tools, "_load_target", return_value=room),
              mock.patch.object(ensemble_tools, "_check_write_scope"),
              mock.patch.object(ensemble_tools, "_not_self"),
              mock.patch.object(ensemble_tools, "_agents_view", return_value=[]),
              mock.patch.object(pacing.time, "time", return_value=NOW)):
            ensemble_tools._start_task(ctx, {"taskId": "h"}, handler)
        handler._resume_room.assert_called_once()

    def test_a_persons_start_clears_the_mark_and_is_never_asked(self):
        room = self.room("m", 3, paceHold={"at": NOW})
        pacing.clear_hold(room)
        self.assertFalse(self.rooms["m"]["paceHold"])
        src = Path(dashboard.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count("pacing.hold("), 0)      # no page route consults it

    def test_a_gate_is_not_used_up_and_the_board_stays_quiet(self):
        self.both_over()
        pacing.tick(NOW)
        project = self.projects[0]
        room = self.room("g", 3, launched=False, after=[{"task": "t"}], projectId="p")
        out = {}
        with (mock.patch.object(dashboard.chatroom, "_listed_copy", side_effect=lambda r: r),
              mock.patch.object(dashboard, "load_session_projects", return_value={}),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room", return_value="p"),
              mock.patch.object(board, "gate_state", return_value=(["#1 merged"], NOW)),
              mock.patch.object(board, "_save", side_effect=out.update),
              mock.patch.object(board, "_load", return_value={}),
              mock.patch.object(pacing.time, "time", return_value=NOW)):
            board.check(project, NOW)
            board.check(project, NOW + 3600)
        self.assertFalse(room.get("gateAction"))
        self.assertTrue(room["paceHold"])
        self.assertEqual(self.started, [])
        self.assertEqual([t for t in self.delivered if "idle" in t.lower()], [])

    def test_the_setting_is_validated_and_defaults_to_hold(self):
        (self.dir / "settings.json").unlink()
        self.assertEqual(dashboard.load_settings()["paceBrake"], "hold")
        self.assertEqual(pacing.mode(), "hold")
        (self.dir / "settings.json").write_text('{"paceBrake": "x"}', encoding="utf-8")
        self.assertEqual(pacing.mode(), "hold")

    def test_pacing_off_turns_the_brake_off(self):
        (self.dir / "settings.json").write_text('{"paceWeek": false}', encoding="utf-8")
        self.assertEqual(pacing.mode(), "off")


class Replay(BrakeBase):
    """The Claude readings of 12-16 13:00 .. 12-19 (ED-478), rebuilt from the
    PO's board lines and the hub's history: the statusline refreshes only on a
    Claude turn, so it goes quiet for 6 h and more, and a session idle since
    the first evening writes its old 6% once before its fresh 27%. Margin 35,
    as on the hub (on at 135%). Codex is switched off."""
    WEEK_START = 1_797_422_400.0                # Wed 12-16 13:00
    READINGS = [(1.0, 1), (2.0, 2), (3.15, 3), (4.0, 4), (5.0, 6),
                (19.0, 10), (21.0, 13), (23.0, 16), (25.0, 18), (27.0, 20), (29.5, 22),
                (44.0, 24), (46.0, 25.5), (48.77, 27),
                (60.75, 6), (60.9, 27), (61.25, 27), (61.7, 27), (62.2, 29)]

    def run_replay(self, step_s=300):
        (self.dir / "settings.json").write_text(
            json.dumps({"paceBrake": "hold", "paceMarginPoints": 35}), encoding="utf-8")
        end = self.WEEK_START + 7 * 24 * H
        switches, highest, was = 0, 0.0, False
        with mock.patch.object(dashboard.agent_switch, "is_on", side_effect=lambda k, *a: k == "claude"):
            t = self.WEEK_START + H
            while t <= self.WEEK_START + 72 * H:
                seen = [r for r in self.READINGS if self.WEEK_START + r[0] * H <= t]
                at, pct = self.WEEK_START + seen[-1][0] * H, seen[-1][1]
                self.snap.clear()
                self.snap.update(checkedAt=t, warnPercent=80, alarmPercent=95, plans={},
                                 sources=[source("claude", pct, end, ageSeconds=t - at,
                                                 trusted=t - at < 6 * H)])
                pacing.tick(t)
                burn = dashboard._kind_pace(self.snap, "claude", now=t).get("burn") or {}
                highest = max(highest, burn.get("projected") or 0.0)
                on = pacing._state()["brake"]["on"]
                switches += on != was
                was = on
                t += step_s
        return {"switches": switches, "highest": highest, "told": list(self.delivered)}

    def test_the_week_of_12_16_never_brakes(self):
        seen = self.run_replay()
        self.assertLessEqual(seen["switches"], 1)
        self.assertLess(seen["highest"], 150)
        self.assertEqual(seen["told"], [])


class DamagedFile(Base):
    def load(self, text):
        (self.dir / "pace-history.json").write_text(text, encoding="utf-8")
        pacing._CACHE.update(path=None, data=None)
        return pacing._state()

    def test_bad_entries_go_and_good_ones_stay(self):
        good = {"reset": END, "samples": [[NOW - H, 10.0], [NOW, 11.0]]}
        state = self.load(json.dumps({
            "series": {"claude": "x", "codex:codex": {"reset": END, "samples": [1, [NOW, "a"]]},
                       "codex:reserve": {"samples": [[NOW, 1]]}, "keep": good},
            "brake": {"on": "yes", "since": "x", "episode": 2, "why": 5},
            "told": {"a": 1, "b": {"engage": 1, "release": 0}},
            "use": [3, [NOW, {"a": 1}], [NOW, {"a": "x"}]]}))
        self.assertEqual(state["series"], {"keep": good})
        self.assertEqual((state["brake"]["on"], state["brake"]["since"],
                          state["brake"]["episode"], state["brake"]["why"]), (False, 0, 2, ""))
        self.assertEqual(state["told"], {"b": {"engage": 1, "release": 0}})
        self.assertEqual(state["use"], [[NOW, {"a": 1}]])

    def test_a_damaged_file_breaks_no_read_or_note(self):
        for text in ('{"series": {"claude": 7}}', '{"series": [1]}', '[]', 'not json',
                     '{"series": {"claude": {"reset": 1, "samples": [[NaN, 1]]}}}'):
            self.load(text)
            self.assertEqual(pacing.burn("claude", 40, END, NOW)["state"], "unknown")
            self.assertTrue(pacing.note("claude", NOW, 40.0, END))
            self.assertEqual(pacing.view()["on"], False)


class PoLine(Base):
    def test_head_carries_rate_projection_and_top_project(self):
        self.history("claude", 1.0)
        state = pacing._state()
        state["use"] = [[NOW - 20 * H, {"a": 100, "b": 0}], [NOW, {"a": 200, "b": 300}]]
        projects = [{"id": "p1", "name": "One"}, {"id": "p2", "name": "Two"}]
        with (mock.patch.object(dashboard, "load_projects", return_value=projects),
              mock.patch.object(dashboard, "load_session_projects", return_value={}),
              mock.patch.object(dashboard.chatroom, "get_room",
                                side_effect=lambda rid, **k: {"id": rid}),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room",
                                side_effect=lambda r, l=None: "p1" if r["id"] == "a" else "p2")):
            head = po_usage.head(snapshot(60), NOW)
        self.assertIn("/h to", head)
        self.assertIn("top Two 75%", head)

    def test_a_task_first_seen_now_is_not_its_whole_life(self):
        pacing._state()["use"] = [[NOW - 20 * H, {"a": 100}], [NOW - H, {"a": 150, "old": 9000}],
                                  [NOW, {"a": 200, "old": 9010}]]
        projects = [{"id": "p1", "name": "One"}, {"id": "p2", "name": "Two"}]
        with (mock.patch.object(dashboard, "load_projects", return_value=projects),
              mock.patch.object(dashboard, "load_session_projects", return_value={}),
              mock.patch.object(dashboard.chatroom, "get_room",
                                side_effect=lambda rid, **k: {"id": rid}),
              mock.patch.object(dashboard.ensemble_tools, "_project_of_room",
                                side_effect=lambda r, l=None: "p1" if r["id"] == "a" else "p2")):
            self.assertEqual(pacing.top_project(), ("One", 91))

    def test_a_failure_leaves_the_line_out(self):
        with mock.patch.object(dashboard, "pace_settings", side_effect=ValueError("x")):
            self.assertNotIn("/h", po_usage.head(snapshot(60), NOW))
        self.assertTrue(po_usage.head(snapshot(60), NOW).startswith("usage:"))


if __name__ == "__main__":
    unittest.main()
