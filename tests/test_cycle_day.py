"""The day of the cycle is the day in Brasília, not in UTC."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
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
        for raw, answer in ((signal(), "true\n"), ("", "false\n")):
            with self.subTest(answer=answer), patch("sys.stdin", io.StringIO(raw)), \
                    patch.object(cycle_day, "today", return_value=date(2026, 12, 28)), \
                    redirect_stdout(io.StringIO()) as out:
                cycle_day.main()
                self.assertEqual(out.getvalue(), answer)

    @unittest.skipUnless(os.name == "posix", "runs the step of the workflow in bash")
    def test_the_step_of_the_workflow_skips_only_a_settled_day(self):
        workflow = (ROOT / ".github/workflows/e123-daily-cycle.yml").read_text(encoding="utf-8")
        step = workflow.split("id: guard", 1)[1].split("run: |\n", 1)[1].split("\n\n", 1)[0]
        now = datetime.now(timezone.utc).isoformat()
        for raw, skip in ((signal(now), "true"), (signal("2026-01-01T12:00:00+00:00"), "false"),
                          (signal(now, "BLOCKED"), "false"), ("", "false")):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temp:
                fake, output = Path(temp) / "rclone", Path(temp) / "output"
                (Path(temp) / "signal").write_text(raw, encoding="utf-8")
                fake.write_text(f'#!/bin/sh\ncat "{temp}/signal"\n', encoding="utf-8")
                fake.chmod(0o755)
                done = subprocess.run(["bash", "-e", "-c", textwrap.dedent(step)], capture_output=True, text=True, env={
                    **os.environ, "PATH": temp + os.pathsep + os.environ["PATH"],
                    "GITHUB_WORKSPACE": str(ROOT), "GITHUB_OUTPUT": str(output)})
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(output.read_text(encoding="utf-8"), f"skip={skip}\n")
                self.assertEqual("already_ok_today" in done.stdout, skip == "true")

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
