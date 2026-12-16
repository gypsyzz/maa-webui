"""Fight stage suggestions (maa_webui/stages.py) against tests/stage_activity.json, a trimmed copy of the public activity file."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta, timezone

from support import TESTS_DIR

from maa_webui.catalog import load_catalog
from maa_webui.settings import PACKAGE_DIR
from maa_webui.stages import game_day, in_resource, parse_version, stage_options

ACTIVITY = json.loads((TESTS_DIR / "stage_activity.json").read_text(encoding="utf-8"))
PERMANENT = load_catalog(PACKAGE_DIR / "catalog").stages
NAMES = frozenset({"DS-6", "DS-7", "DS-8", "OS-4", "OS-7", "OS-8", "OS-9", "OS-OpenOpt", "CF-8", "CF-OpenOpt"})
CORE = "v6.22.1"

# Open weekdays of the GUI's AddPermanentStages (1 = Monday); stages without a list are open every day.
GUI_DAYS = {"CE-6": {2, 4, 6, 7}, "AP-5": {1, 4, 6, 7}, "CA-5": {2, 3, 5, 7}, "SK-5": {1, 3, 5, 6}, "PR-A-1": {1, 4, 5, 7}, "PR-A-2": {1, 4, 5, 7}, "PR-B-1": {1, 2, 5, 6}, "PR-B-2": {1, 2, 5, 6}, "PR-C-1": {3, 4, 6, 7}, "PR-C-2": {3, 4, 6, 7}, "PR-D-1": {2, 3, 6, 7}, "PR-D-2": {2, 3, 6, 7}}
SHOWN = ["1-7", "R8-11", "12-17-HARD", "CE-6", "AP-5", "CA-5", "LS-6", "SK-5", "PR-A-1", "PR-A-2", "PR-B-1", "PR-B-2", "PR-C-1", "PR-C-2", "PR-D-1", "PR-D-2"]


def at(text: str, hours: int = 8) -> datetime:
    """A wall-clock time in UTC+hours, e.g. at("2026-12-15 22:30") is 22:30 in China."""
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=hours)))


def options(now: datetime, client: str = "Official", data: object = ACTIVITY, names: frozenset[str] = NAMES, core: str = CORE) -> dict:
    return stage_options(PERMANENT, data, client, now, names, core)


def by_value(doc: dict) -> dict[str, dict]:
    return {entry["value"]: entry for entry in doc["options"]}


class GameDayTest(unittest.TestCase):
    def test_day_changes_at_0400_server_time(self) -> None:
        for client, hours in (("Official", 8), ("Bilibili", 8), ("txwy", 8), ("YoStarJP", 9), ("YoStarKR", 9), ("YoStarEN", -7)):
            with self.subTest(client=client):
                self.assertEqual(game_day(at("2026-12-15 03:59", hours), client).isoformat(), "2026-12-14")
                self.assertEqual(game_day(at("2026-12-15 04:00", hours), client).isoformat(), "2026-12-15")
                self.assertEqual(game_day(at("2026-12-16 03:59", hours), client).isoformat(), "2026-12-15")
        # One instant, three servers: 2026-12-15 20:30 UTC.
        now = datetime(2026, 12, 15, 20, 30, tzinfo=UTC)
        self.assertEqual([game_day(now, client).isoformat() for client in ("Official", "YoStarJP", "YoStarEN")], ["2026-12-16", "2026-12-16", "2026-12-15"])

    def test_weekday_rules(self) -> None:
        # Game days Monday 2026-12-14 to Sunday 2026-12-20, no activity file: only the weekday rules apply.
        for weekday in range(1, 8):
            doc = options(at(f"2026-12-{13 + weekday} 12:00"), data=None)
            with self.subTest(weekday=weekday):
                self.assertEqual(doc["weekday"], weekday)
                entries = by_value(doc)
                for value in SHOWN:
                    self.assertEqual(entries[value]["open"], weekday in GUI_DAYS.get(value, set(range(1, 8))), value)
                    self.assertEqual(entries[value]["kind"], "permanent")

    def test_permanent_list_and_labels(self) -> None:
        doc = options(at("2026-12-15 22:30"), data=None)
        self.assertEqual([entry["value"] for entry in doc["options"] if not entry.get("hidden")], SHOWN)
        self.assertEqual([entry["value"] for entry in doc["options"] if entry.get("hidden")], ["OF-1", "OF-F3"])
        entries = by_value(doc)
        self.assertEqual(entries["CE-6"]["label"], {"zh": "龙门币-6/5", "en": "CE-6"})
        self.assertEqual(entries["PR-A-2"]["label"], {"zh": "奶/盾芯片组", "en": "Med/Def Ⅱ"})
        self.assertEqual(entries["CE-6"]["days"], [2, 4, 6, 7])
        self.assertNotIn("Annihilation", entries)  # stays a static option of Fight.json


class ResourceCollectionTest(unittest.TestCase):
    def test_open_resource_collection_opens_every_resource_stage(self) -> None:
        # YoStarEN: 2026/12/10 10:00 to 2026/12/24 03:59:59 at UTC-7. 2026-12-16 is a Wednesday: CE-6 and AP-5 are closed on Wednesdays.
        doc = options(at("2026-12-16 12:00", -7), client="YoStarEN")
        self.assertTrue(doc["resource_collection"])
        self.assertTrue(all(entry["open"] for entry in doc["options"] if entry["kind"] == "permanent"))
        doc = options(at("2026-12-24 04:00", -7), client="YoStarEN")  # a Thursday, after the collection
        self.assertFalse(doc["resource_collection"])
        self.assertEqual({value for value, entry in by_value(doc).items() if entry["kind"] == "permanent" and not entry["open"]}, {"CA-5", "SK-5", "PR-B-1", "PR-B-2", "PR-D-1", "PR-D-2"})

    def test_closed_resource_collection(self) -> None:
        # Official's collection ran 2026/09/29 to 2026/10/20.
        doc = options(at("2026-12-15 22:30"))
        self.assertFalse(doc["resource_collection"])
        self.assertFalse(by_value(doc)["AP-5"]["open"])
        self.assertTrue(options(at("2026-10-01 12:00"))["resource_collection"])


class EventTest(unittest.TestCase):
    def test_before_start_open_and_expired(self) -> None:
        # DS: 2026/12/02 12:00 to 2026/12/16 03:59:59 at UTC+8. The OS rerun: 2026/11/22 04:00 to 2026/12/02 03:59:59.
        before = by_value(options(at("2026-12-01 12:00")))
        self.assertEqual([before[value]["open"] for value in ("DS-8", "DS-7", "DS-6")], [False, False, False])
        self.assertEqual(before["DS-8"]["start"], "2026-12-02T04:00:00Z")
        self.assertEqual((before["SSReopen-OS"]["open"], before["OS-9"]["open"]), (True, True))
        during = options(at("2026-12-15 22:30"))
        self.assertEqual([entry["value"] for entry in during["options"] if entry["kind"] == "event"], ["DS-8", "DS-7", "DS-6"])
        self.assertEqual(
            during["options"][0],
            {"value": "DS-8", "label": {"zh": "DS-8", "en": "DS-8"}, "kind": "event", "open": True, "usable": True, "reason": "", "event": "星星不愿入睡", "start": "2026-12-02T04:00:00Z", "expire": "2026-12-15T19:59:59Z", "minimum_required": "v6.21.1", "drops": [], "drop_text": ""},
        )
        self.assertTrue(during["activity"])
        after = options(at("2026-12-16 04:00"))
        self.assertEqual([entry["value"] for entry in after["options"] if entry["kind"] == "event"], [])

    def test_bilibili_reads_the_official_block(self) -> None:
        now = at("2026-12-15 22:30")
        self.assertEqual(options(now, client="Bilibili"), options(now))

    def test_missing_activity_data(self) -> None:
        now = at("2026-12-15 22:30")
        for data in (None, {}, {"Official": {}}, {"Official": {"sideStoryStage": []}}, {"Official": {"sideStoryStage": {"X": {"Stages": "no"}}}}):
            with self.subTest(data=data):
                doc = options(now, data=data)
                self.assertEqual({entry["kind"] for entry in doc["options"]}, {"permanent"})
                self.assertFalse(doc["resource_collection"])
        self.assertFalse(options(now, data=None)["activity"])
        self.assertTrue(options(now, data={"Official": {}})["activity"])
        self.assertFalse(options(now, client="YoStarKR")["activity"])  # the fixture has no YoStarKR block

    def test_minimum_required(self) -> None:
        now = at("2026-12-15 22:30")
        for core, usable in (("v6.21.0", False), ("v6.21.1-beta.3", False), ("v6.21.1", True), ("6.22.0", True), ("", True), ("DEBUG VERSION", True)):
            with self.subTest(core=core):
                entry = by_value(options(now, core=core))["DS-8"]
                self.assertEqual((entry["usable"], entry["reason"]), (usable, "" if usable else "core_too_old"))
        # YoStarEN CF: group v6.0.1, but its SSReopen-CF stage asks for v6.10.5. The event starts 2026/11/30 08:00 at UTC-7.
        entries = by_value(options(at("2026-11-30 07:00", -7), client="YoStarEN", core="v6.9.0"))
        self.assertEqual((entries["SSReopen-CF"]["reason"], entries["CF-8"]["reason"]), ("core_too_old", ""))
        self.assertEqual((entries["CF-8"]["open"], entries["CF-8"]["minimum_required"]), (False, "v6.0.1"))
        # A stage without a parsable MinimumRequired is skipped, as in the GUI.
        data = {"Official": {"sideStoryStage": {"X": {"Activity": ACTIVITY["Official"]["sideStoryStage"]["DS"]["Activity"], "Stages": [{"Display": "DS-8", "Value": "DS-8"}, {"Value": "DS-7", "MinimumRequired": "soon"}, {"Value": "DS-6", "MinimumRequired": "v6.0.0"}]}}}}
        self.assertEqual([entry["value"] for entry in options(now, data=data)["options"] if entry["kind"] == "event"], ["DS-6"])

    def test_versions_sort_like_semver(self) -> None:
        ordered = ["v6.9.9", "6.10.0-alpha", "v6.10.0-alpha.2", "v6.10.0-alpha.10", "v6.10.0-beta", "v6.10.0", "v6.10.5", "v6.22.1-beta.1", "v6.22.1"]
        keys = [parse_version(text) for text in ordered]
        self.assertTrue(all(key is not None for key in keys))
        self.assertEqual(sorted(keys), keys)
        for text in ("", "6.1", "DEBUG VERSION", None, 6):
            self.assertIsNone(parse_version(text))

    def test_stage_missing_from_resource(self) -> None:
        now = at("2026-12-15 22:30")
        entries = by_value(options(now, names=NAMES - {"DS-6"}))
        self.assertEqual((entries["DS-6"]["usable"], entries["DS-6"]["reason"]), (False, "not_in_resource"))
        self.assertTrue(entries["DS-8"]["usable"])
        self.assertEqual({entries[value]["reason"] for value in ("DS-6", "DS-7", "DS-8")}, {"not_in_resource", ""})
        entries = by_value(options(now, names=frozenset()))
        self.assertEqual(entries["DS-8"]["reason"], "no_resource")
        self.assertTrue(in_resource("SSReopen-OS", NAMES))
        self.assertFalse(in_resource("SSReopen-OS", NAMES - {"OS-OpenOpt"}))
        self.assertFalse(in_resource("SSReopen-OSX", NAMES))


class HideOptionTest(unittest.TestCase):
    """`ui.hide_closed_stages` is applied by the front end: on shows entries that are open, usable and not hidden; off adds the rest."""

    def visible(self, doc: dict, hide: bool) -> list[str]:
        return [entry["value"] for entry in doc["options"] if not entry.get("hidden") and (not hide or (entry["open"] and entry.get("usable", True)))]

    def test_lists_on_a_tuesday_with_the_event_open(self) -> None:
        doc = options(at("2026-12-15 22:30"))
        self.assertEqual(doc["game_day"], "2026-12-15")
        self.assertEqual(self.visible(doc, True), ["DS-8", "DS-7", "DS-6", "1-7", "R8-11", "12-17-HARD", "CE-6", "CA-5", "LS-6", "PR-B-1", "PR-B-2", "PR-D-1", "PR-D-2"])
        self.assertEqual(self.visible(doc, False), ["DS-8", "DS-7", "DS-6", *SHOWN])

    def test_off_adds_events_that_have_not_started(self) -> None:
        doc = options(at("2026-12-01 12:00"))  # a Tuesday: the OS rerun runs, DS starts tomorrow
        self.assertNotIn("DS-8", self.visible(doc, True))
        self.assertEqual(self.visible(doc, False)[:8], ["SSReopen-OS", "OS-9", "OS-8", "OS-7", "OS-4", "DS-8", "DS-7", "DS-6"])

    def test_unusable_event_stage_is_not_offered_when_hiding(self) -> None:
        doc = options(at("2026-12-15 22:30"), names=NAMES - {"DS-6"})
        self.assertNotIn("DS-6", self.visible(doc, True))
        self.assertIn("DS-6", self.visible(doc, False))


if __name__ == "__main__":
    unittest.main()
