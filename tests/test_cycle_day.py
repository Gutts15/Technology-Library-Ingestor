"""The day of the cycle is the day in Brasília, not in UTC."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import cycle_day
import e123_cloud_cycle as cycle


def utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def signal(finished="2026-12-29T00:41:00+00:00", status="OK", remaining=0):
    return json.dumps({"finished_at_utc": finished, "status": status, "counts": {"drop_remaining": remaining}})


class CycleDayTests(unittest.TestCase):
    def test_the_day_turns_at_midnight_in_brasilia(self):
        self.assertEqual(cycle_day.today(utc("2026-12-29T00:41:00")), date(2026, 12, 28))
        self.assertEqual(cycle_day.today(utc("2026-12-29T02:59:59")), date(2026, 12, 28))
        self.assertEqual(cycle_day.today(utc("2026-12-29T03:00:00")), date(2026, 12, 29))

    def test_a_late_run_of_yesterday_does_not_settle_today(self):
        self.assertFalse(cycle_day.ended_ok_today(signal(), utc("2026-12-29T09:41:00")))

    def test_a_run_of_today_settles_today_until_midnight_in_brasilia(self):
        done = signal("2026-12-29T09:50:00.123456+00:00")
        for now, expected in (("2026-12-29T12:41:00", True), ("2026-12-30T00:17:00", True),
                              ("2026-12-30T03:00:00", False)):
            with self.subTest(now=now):
                self.assertEqual(cycle_day.ended_ok_today(done, utc(now)), expected)

    def test_anything_else_means_run(self):
        now = utc("2026-12-29T01:00:00")
        self.assertTrue(cycle_day.ended_ok_today(signal(), now))
        for raw in ("", "{", "[]", "null", "{}", signal(status="BLOCKED"), signal(remaining=1), signal(remaining=None),
                    signal(finished=""), signal(finished=None), signal(finished="2026-12-29"),
                    signal(finished="2026-12-29T00:41:00")):
            with self.subTest(raw=raw):
                self.assertFalse(cycle_day.ended_ok_today(raw, now))

    def test_the_command_answers_the_workflow(self):
        for raw, answer in ((signal(datetime.now(timezone.utc).isoformat()), "true\n"), ("", "false\n")):
            with self.subTest(answer=answer), patch("sys.stdin", io.StringIO(raw)), \
                    redirect_stdout(io.StringIO()) as out:
                cycle_day.main()
                self.assertEqual(out.getvalue(), answer)
        workflow = (ROOT / ".github/workflows/e123-daily-cycle.yml").read_text(encoding="utf-8")
        self.assertIn('python3 "$GITHUB_WORKSPACE/src/cycle_day.py"', workflow)

    def test_the_cycle_itself_uses_the_same_day(self):
        class Stop(Exception):
            pass

        seen = []

        def intake(root, remote, shipper, day):
            seen.append(day)
            raise Stop

        with tempfile.TemporaryDirectory() as temp, patch.object(cycle_day, "today", return_value=date(2026, 12, 28)), \
                patch.object(cycle, "recover_first", return_value="FREE"), \
                patch.object(cycle.review_decisions, "intake", intake), self.assertRaises(Stop):
            cycle.run_cycle(Path(temp) / "m", object(), "drive-lease:tl:x", pull=False, exits="apply")
        self.assertEqual(seen, ["2026-12-28"])


if __name__ == "__main__":
    unittest.main()
