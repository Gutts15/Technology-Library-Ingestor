"""Marco 3: full E1->E2->E3 cloud cycle over a fake private Drive.

The fake Drive is a plain directory; the model is a deterministic stand-in
for Gemini so CREATE / UPDATE / UNCHANGED / REJECT are all exercised through
the real engines, across separate cycles with fresh mirrors (as on runners).
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import candidate_production_coordinator as coord  # noqa: E402
import e123_cloud_cycle as cycle  # noqa: E402
from e2_gemini_decide import DecisionError, expected_record_id  # noqa: E402
from library_index_build import planned_indexes, validate_record  # noqa: E402

COORD = "drive-lease:tl:" + cycle.LEASE_DIR
CREATED = "00_LIBRARY/02_WEB_DEVELOPMENT/UI_COMPONENTS/technology-pixel-rig-tool.md"
PRIOR = "00_LIBRARY/02_WEB_DEVELOPMENT/UI_COMPONENTS/technology-prior-tool.md"


class DirRemote:
    """Directory standing in for tl:. Also serves the coordinator lease."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.fail_writes_after: int | None = None
        self.changed = ""  # when the files in TO_REVIEW changed; decisions use their own name
        self.writes = 0

    def _p(self, rel: str) -> Path:
        return self.base / rel.removeprefix("tl:")

    def pull(self, root: Path) -> None:
        prefixes = [r[3:].rstrip("*").rstrip("/") for r in cycle.MIRROR_FILTER if r.startswith("+ /")]
        for f in self.base.rglob("*"):
            rel = f.relative_to(self.base).as_posix()
            ok = any(rel.startswith(p + "/") for p in prefixes if "*" not in p) or (
                rel.startswith("99_INBOX/READY_FOR_ANALYSIS/") and rel.endswith("/evidence-summary.json"))
            if f.is_file() and ok:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, root / rel)

    def list_review(self):
        base = self.base / cycle.drop_exit.REVIEW
        return [{"id": self._id(f), "path": f.relative_to(base).as_posix(), "size": f.stat().st_size,
                 "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "mtime": self.changed}
                for f in sorted(base.rglob("*")) if f.is_file()]

    def list_decisions(self):
        return self.list_sources(cycle.review_decisions.DECISIONS)

    def list_texts(self, folder, limit):
        return self.list_sources(folder)

    def list_sources(self, folder=cycle.DROP):
        drop = self.base / folder
        return [{"path": f.relative_to(drop).as_posix(), "size": f.stat().st_size,
                 "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "mtime": f.name,
                 "id": self._id(f)}
                for f in sorted(drop.rglob("*")) if f.is_file()]

    @staticmethod
    def _id(path: Path) -> str:
        return "id-" + str(path.stat().st_ino)  # like Drive: survives a move

    def ids(self, folder: str) -> set[str]:
        return {self._id(f) for f in (self.base / folder).rglob("*") if f.is_file()}

    def trashed_ids(self, folder=cycle.DROP) -> set[str]:
        return self.ids(".trash")

    def move(self, rel: str, destination: str, folder=cycle.DROP) -> None:
        assert folder in cycle.MOVE_FROM
        target = self.base / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        (self.base / folder / rel).rename(target)

    def trash(self, rel: str, folder=cycle.DROP) -> None:
        assert folder in cycle.TRASH_FROM
        target = self.base / ".trash" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        (self.base / folder / rel).rename(target)

    def download(self, rel: str, dest: Path, folder=cycle.DROP) -> None:
        shutil.copyfile(self.base / folder / rel, dest)

    def project_read(self, folder_id: str, rel: str):
        p = self.base.parent / "projects" / folder_id / rel
        return p.read_bytes() if p.is_file() else False

    def project_create(self, folder_id: str, rel: str, raw: bytes) -> None:
        p = self.base.parent / "projects" / folder_id / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("xb") as stream:
            stream.write(raw)

    def project_replace(self, folder_id: str, rel: str, raw: bytes) -> None:
        (self.base.parent / "projects" / folder_id / rel).write_bytes(raw)

    def project_modified(self, folder_id: str, rel: str):
        return rel.rsplit("/", 1)[-1]  # like list_sources: here a file's "time" is its name

    def read(self, rel: str):
        p = self._p(rel)
        return p.read_bytes() if p.is_file() else False

    def write(self, rel: str, raw: bytes) -> bool:
        self.writes += 1
        if self.fail_writes_after is not None and self.writes > self.fail_writes_after:
            return False
        p = self._p(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        return True


def fake_gemini(drive: DirRemote):
    def ask(item, api_key, timeout=60):
        text = json.dumps(item["evidence_compact"])
        base = {"item_id": item["item_id"], "motivo": None, "confianca": 0.95,
                "record_type": None, "route": None, "target_record_id": None,
                "record_markdown": None, "claims": []}
        if "bounded exports" in text:
            target = item["matches"][0]["record_id"]
            d = dict(base, acao="UPDATE", record_type="TECHNOLOGY",
                     route="02_WEB_DEVELOPMENT/UI_COMPONENTS", target_record_id=target,
                     record_markdown=(drive.base / CREATED).read_text(),
                     claims=[{"text": "Supports bounded exports",
                              "evidence_quote": "bounded exports for sprite animation"}])
        elif item["matches"]:
            d = dict(base, acao="UNCHANGED", motivo="NO_NEW_INFORMATION")
        elif "Pixel Rig" in text:
            d = dict(base, acao="CREATE", record_type="TECHNOLOGY",
                     route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                     record_markdown=("RECORD_ID: " + expected_record_id(item["item_id"]) +
                                      "\nTYPE: TECHNOLOGY\nSTATUS: TEST\nDOMAIN: 02_WEB_DEVELOPMENT\n"
                                      "CATEGORY: UI_COMPONENTS\nTITLE: Pixel Rig Tool\n# Pixel Rig Tool\n\n"
                                      "## SUMMARY\nPixel Rig Tool enables rigging workflows for 2D sprites.\n"),
                     claims=[{"text": "Rigging for sprites",
                              "evidence_quote": "rigging workflows for 2D sprites"}])
        else:
            d = dict(base, acao="REJECT", motivo="IRRELEVANT")
        return {"decisoes": [d]}
    return ask


class CloudCycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.drive = DirRemote(self.tmp / "drive")
        baseline = ("RECORD_ID: 0123456789abcdef0123\nTYPE: TECHNOLOGY\nSTATUS: REFERENCE\n"
                    "DOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\nTITLE: Prior Tool\n"
                    "# Prior Tool\n\n## SUMMARY\nPrior Tool retains existing knowledge.\n").encode()
        files = {PRIOR: baseline, **planned_indexes([validate_record(PRIOR, baseline)])}
        for rel, raw in files.items():
            self.drive.write(rel, raw)
        self.drive.writes = 0
        self.saved_ops = coord._drive_ops
        coord._drive_ops = self.drive
        self.runs = 0
        from unittest.mock import patch as _p
        _g = _p("e2_gemini_decide.MIN_CALL_GAP_SECONDS", 0)
        _g.start(); self.addCleanup(_g.stop)

    def tearDown(self) -> None:
        coord._drive_ops = self.saved_ops

    def drop(self, name: str, text: str) -> None:
        p = self.drive.base / cycle.DROP / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_cycle(self, day: str) -> dict:
        self.runs += 1
        mirror = self.tmp / f"mirror-{self.runs}"  # fresh runner each cycle
        with patch("e2_gemini_decide.ask_gemini", side_effect=fake_gemini(self.drive)):
            return cycle.run_cycle(mirror, self.drive, COORD, day=day, api_key="test")

    def test_full_chain_create_reject_update_unchanged_and_idempotent(self) -> None:
        self.drop("a-new.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites.\n")
        self.drop("b-junk.txt", "Grocery list: buy milk, eggs and bread tomorrow morning please.\n")
        r1 = self.run_cycle("2026-11-01")
        self.assertEqual(r1["e3"], {"COMMITTED_RELEASED": 1})
        self.assertEqual((r1.get("action_create"), r1.get("action_reject")), (1, 1))
        created = (self.drive.base / CREATED).read_bytes()
        self.assertIn(b"Pixel Rig Tool", created)
        self.assertIn(b"\nvalidado_por: ciclo (autom\xc3\xa1tica, ainda n\xc3\xa3o conferida)\n", created)
        self.assertEqual((r1["records_created"], r1["records_updated"], r1["records_unchanged"]),
                         (1, 0, 0))
        self.assertIn(b"technology-pixel-rig-tool.md",
                      (self.drive.base / "00_LIBRARY/MASTER_INDEX.md").read_bytes())

        self.drop("c-update.txt", "Pixel Rig Tool supports bounded exports for sprite animation.\n")
        self.drop("d-dup.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites. Still true.\n")
        r2 = self.run_cycle("2026-11-02")
        self.assertEqual(r2["e1_extracted"], 2)
        self.assertEqual(r2["e3"], {"COMMITTED_RELEASED": 1})
        self.assertEqual((r2.get("action_update"), r2.get("action_unchanged")), (1, 1))
        after = (self.drive.base / CREATED).read_bytes()
        self.assertTrue(after.startswith(created.rstrip(b"\n")))
        self.assertIn(b"bounded exports", after)
        self.assertEqual(after.splitlines()[0], created.splitlines()[0])
        self.assertEqual(after.count(b"validado_por:"), 1)
        self.assertEqual((r2["records_created"], r2["records_updated"], r2["records_unchanged"]),
                         (0, 1, 1))

        r3 = self.run_cycle("2026-11-03")
        self.assertEqual((r3["e1_extracted"], r3["e2_decisions"], r3["e3"]), (0, 0, {}))
        self.assertEqual((r3["records_created"], r3["records_updated"], r3["records_unchanged"]),
                         (0, 0, 0))
        self.assertEqual(r3["drop_new"], 0)
        _, state, _ = coord.read_state(COORD)
        self.assertEqual(state["state"], "FREE")
        self.assertEqual(len(list((self.drive.base / cycle.DROP).iterdir())), 4)  # never moved
        # Local gates never reach Drive.
        self.assertFalse((self.drive.base / cycle.e1_source_prepare.MARKER).exists())
        self.assertFalse((self.drive.base / cycle.e3_recovery_fixture.MARKER).exists())

    def run_with(self, day: str, ask) -> dict:
        self.runs += 1
        mirror = self.tmp / f"mirror-{self.runs}"
        with patch("e2_gemini_decide.ask_gemini", side_effect=ask):
            return cycle.run_cycle(mirror, self.drive, COORD, day=day, api_key="test")

    def test_unparseable_answer_is_reanalysed_next_cycle(self) -> None:
        from e2_gemini_decide import DecisionError
        self.drop("a-new.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites.\n")
        good, calls = fake_gemini(self.drive), []

        def flaky(item, api_key, timeout=60):
            calls.append(item["item_id"])
            if len(calls) == 1:
                raise DecisionError("model_response_invalid")
            return good(item, api_key, timeout)

        r1 = self.run_with("2026-11-01", flaky)
        self.assertEqual((r1["action_hold"], r1["e3"]), (1, {"NO_WRITE_SETTLED": 1}))
        self.assertTrue((self.drive.base / cycle.LOTES / "2026-11-01/reanalise.json").is_file())
        r2 = self.run_with("2026-11-02", flaky)
        self.assertEqual((r2["e1_extracted"], r2["e1_lotes_written"]), (0, 1))
        self.assertEqual((r2.get("action_create"), r2["records_created"]), (1, 1))
        self.assertEqual(calls[0], calls[1])  # the same item, asked again
        self.assertIn(b"Pixel Rig Tool", (self.drive.base / CREATED).read_bytes())

    def test_unparseable_answer_is_final_after_two_reanalyses(self) -> None:
        from e2_gemini_decide import DecisionError

        def broken(item, api_key, timeout=60):
            raise DecisionError("model_response_invalid")

        self.drop("a-new.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites.\n")
        for day in ("2026-11-01", "2026-11-02", "2026-11-03"):
            r = self.run_with(day, broken)
            self.assertEqual((r["e2_decisions"], r["action_hold"]), (1, 1))
        r4 = self.run_with("2026-11-04", broken)
        self.assertEqual((r4["e1_lotes_written"], r4["e2_decisions"], r4["e3"]), (0, 0, {}))
        self.assertFalse((self.drive.base / CREATED).exists())
        # Nothing was ever written, so the lease was never even taken.
        _, state, _ = coord.read_state(COORD)
        self.assertTrue(state is None or state["state"] == "FREE")

    def test_empty_day_is_a_clean_noop(self) -> None:
        r = self.run_cycle("2026-11-01")
        self.assertEqual((r["e1_extracted"], r["e2_decisions"], r["e3"], r["recovery"]),
                         (0, 0, {}, "FREE"))

    def test_uncertain_remote_write_stops_without_release(self) -> None:
        self.drop("a-new.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites.\n")
        self.drive.fail_writes_after = 4
        with self.assertRaises(cycle.UncertainRemote):
            self.run_cycle("2026-11-01")
        self.assertFalse((self.drive.base / CREATED).exists())

    def test_prewrite_active_lease_is_released_then_cycle_continues(self) -> None:
        owner = dict(transaction_id="a" * 20, batch_id="lote-x", owner="candidate-publisher-" + "0" * 12,
                     journal_path="j.json")
        self.assertEqual(coord.acquire(COORD, **owner)[2], [])
        r = self.run_cycle("2026-11-01")
        self.assertEqual(r["recovery"], "PREWRITE_RELEASED")
        self.assertEqual(coord.read_state(COORD)[1]["state"], "FREE")

    def test_started_uncommitted_lease_stops_closed(self) -> None:
        owner = dict(transaction_id="a" * 20, batch_id="lote-x", owner="candidate-publisher-" + "0" * 12,
                     journal_path="j.json")
        coord.acquire(COORD, **owner)
        coord.mark_canonical_write_started(COORD, **owner)
        with self.assertRaisesRegex(cycle.CycleError, "recovery_lot_missing|recovery_required"):
            self.run_cycle("2026-11-01")

    def test_non_lease_coordinator_rejected(self) -> None:
        with self.assertRaises(cycle.CycleError):
            cycle.run_cycle(self.tmp / "m", self.drive, "/tmp/bare.git")


    def test_one_broken_source_does_not_block_the_others(self) -> None:
        self.drop("a-new.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites.\n")
        self.drop("b-broken.txt", "this one crashes the decoder\n")
        real = cycle.e1_source_prepare.extract_file

        def flaky(source, *a, **k):
            if b"crashes" in Path(source).read_bytes():
                raise RuntimeError("decoder crashed")
            return real(source, *a, **k)

        with patch.object(cycle.e1_source_prepare, "extract_file", side_effect=flaky):
            r = self.run_cycle("2026-11-01")
        self.assertEqual((r["e1_extracted"], r["e1_failed"], r["e1_lotes_written"]), (1, 1, 1))
        self.assertEqual(r["e3"], {"COMMITTED_RELEASED": 1})
        r2 = self.run_cycle("2026-11-02")  # broken file retried, healthy one not
        self.assertEqual((r2["drop_new"], r2["e1_extracted"]), (1, 1))


    def test_newer_extractor_rereads_old_sources_once(self) -> None:
        import e1_source_extract
        self.drop("a-new.txt", "Pixel Rig Tool enables rigging workflows for 2D sprites.\n")
        with patch.object(e1_source_extract, "EXTRACTOR_VERSION", 1), \
             patch.object(cycle.e1_source_prepare, "EXTRACTOR_VERSION", 1):
            r1 = self.run_cycle("2026-11-01")
        self.assertEqual(r1["e1_extracted"], 1)
        r2 = self.run_cycle("2026-11-02")  # v2: re-read once, new package
        self.assertEqual((r2["drop_new"], r2["e1_extracted"]), (1, 1))
        index = json.loads((self.drive.base / cycle.FILE_ROOT / "index.json").read_bytes())
        self.assertEqual(len(index["items"]), 1)  # old package superseded, not duplicated
        r3 = self.run_cycle("2026-11-03")
        self.assertEqual((r3["drop_new"], r3["e1_extracted"]), (0, 0))


class LastRunTests(unittest.TestCase):
    signal_path = "99_INBOX/CURATION/COORDINATOR/E123_LAST_RUN.json"

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp) / "tl-cycle-mirror"
        self.signal = self.root / cycle.LAST_RUN
        self.env = {"RUNNER_TEMP": temp}
        self.enterContext(patch.object(cycle.os, "environ", self.env))
        self.remote = self.enterContext(patch.object(cycle, "RcloneRemote"))
        self.enterContext(patch.object(cycle, "run_cycle", side_effect=self.run_fixture))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.failure = None
        self.extra: dict = {}
        self.lease = self.root / cycle.LEASE_DIR / coord.DRIVE_STATE_NAME
        self.protected = {
            self.lease: b"lease bytes",
            self.root / PRIOR: b"canonical bytes",
        }

    def run_fixture(self, root, remote, coordinator, *, api_key, report, reader, exits, day):
        self.day = day
        self.assertEqual(root, self.root)
        self.assertIs(remote, self.remote.return_value)
        self.assertEqual(exits, "plan")  # nothing leaves unless the workflow says so
        for path, raw in self.protected.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        report.update(e1_extracted=2, e1_held=1, recovery="private-name.txt",
                      e2_hold_codes={"private content": 1})
        if self.failure is not None:
            raise self.failure
        report["e2_decisions"] = 1
        report.update(self.extra)
        return report

    def assert_protected(self):
        for path, raw in self.protected.items():
            self.assertEqual(path.read_bytes(), raw)

    def remote_payload(self):
        self.remote.assert_called_once()
        write = self.remote.return_value.write
        write.assert_called_once()
        path, raw = write.call_args.args
        self.assertEqual(path, self.signal_path)
        return raw

    def test_ok_signal(self):
        self.env["GITHUB_RUN_ID"] = "123456"
        self.assertEqual(cycle.main(), 0)
        raw = self.remote_payload()
        self.assertEqual(self.signal.read_bytes(), raw)
        payload = json.loads(raw)
        self.attention = payload.pop("attention")
        timestamp = datetime.fromisoformat(payload.pop("finished_at_utc"))
        self.assertEqual(timestamp.utcoffset(), timedelta(0))
        self.assertEqual(payload.pop("day"), self.day)
        self.assertEqual(payload, {
            "github_run_id": "123456", "status": "OK", "code": None,
            "counts": {"e1_extracted": 2, "e1_held": 1, "e2_decisions": 1},
        })
        self.assert_protected()

    def test_a_run_that_crosses_midnight_settles_only_the_day_it_worked_on(self):
        self.extra = {"drop_remaining": 0}
        with patch.object(cycle.cycle_day, "today", return_value=date(2026, 12, 28)):
            self.assertEqual(cycle.main(), 0)
        self.assertEqual(self.day, "2026-12-28")
        raw = json.dumps({**json.loads(self.remote_payload()), "finished_at_utc": "2026-12-29T03:10:00+00:00"})
        for now, expected in (("2026-12-29T02:59:00+00:00", True), ("2026-12-29T09:41:00+00:00", False)):
            with self.subTest(now=now):
                self.assertEqual(cycle.cycle_day.ended_ok_today(raw, datetime.fromisoformat(now)), expected)

    def test_ok_signal_carries_library_record_counts(self):
        self.extra = {"records_created": 1, "records_updated": 2, "records_unchanged": 3}
        self.assertEqual(cycle.main(), 0)
        counts = json.loads(self.remote_payload())["counts"]
        self.assertEqual((counts["records_created"], counts["records_updated"],
                          counts["records_unchanged"]), (1, 2, 3))

    def test_blocked_signal_includes_available_counts(self):
        self.failure = DecisionError("model_deadline_exceeded")
        self.assertEqual(cycle.main(), 2)
        raw = self.remote_payload()
        self.assertEqual(self.signal.read_bytes(), raw)
        payload = json.loads(raw)
        self.attention = payload.pop("attention")
        timestamp = datetime.fromisoformat(payload.pop("finished_at_utc"))
        self.assertEqual(timestamp.utcoffset(), timedelta(0))
        self.assertEqual(payload.pop("day"), self.day)
        self.assertEqual(payload, {
            "github_run_id": None, "status": "BLOCKED", "code": "model_deadline_exceeded",
            "counts": {"e1_extracted": 2, "e1_held": 1},
        })
        self.assert_protected()

    def test_attention_has_only_fixed_codes_and_numbers(self):
        self.extra = {"e1_service_codes": {"model_quota_blocked": 2}, "drop_oversize": 1, "drop_no_hash": 0,
                      "drop_not_sent": 3, "e1_failed": 1, "drop_waiting": 4,
                      "e2_hold_codes": {"claim_not_grounded": 1, "Nome Privado.txt": 1}}
        self.assertEqual(cycle.main(), 0)
        self.assertEqual(json.loads(self.remote_payload())["attention"], {
            "gemini_failures": {"model_quota_blocked": 2, "claim_not_grounded": 1},
            "ignored_files": {"oversize": 1, "no_hash": 0, "not_sent": 3},
            "failed_to_open": 1, "waiting_in_drop_here": 4})

    def test_uncertain_does_not_write_signal(self):
        self.failure = cycle.UncertainRemote()
        self.assertEqual(cycle.main(), cycle.EXIT_UNCERTAIN)
        self.assertFalse(self.signal.exists())
        self.remote.return_value.write.assert_not_called()
        self.assert_protected()

    def test_remote_failure_preserves_status_and_exit(self):
        write = self.remote.return_value.write
        for failure, status, exit_code in (
            (None, "OK", 0),
            (cycle.CycleError("recovery_required"), "BLOCKED", 2),
        ):
            for write_error in (None, OSError("private path"), cycle.UncertainRemote()):
                with self.subTest(status=status, write_error=write_error), \
                     tempfile.TemporaryDirectory() as temp:
                    self.env["RUNNER_TEMP"] = temp
                    self.remote.reset_mock()
                    write.return_value = False
                    write.side_effect = write_error
                    self.stdout.truncate(0)
                    self.stdout.seek(0)
                    with patch.object(cycle, "run_cycle", side_effect=failure, return_value={}):
                        self.assertEqual(cycle.main(), exit_code)
                    self.assertIn(f"status={status}", self.stdout.getvalue())
                    self.assertEqual(json.loads(self.remote_payload())["status"], status)

    def test_existing_mirror_gets_only_remote_signal(self):
        self.root.mkdir()
        self.assertEqual(cycle.main(), 2)
        self.assertEqual(list(self.root.iterdir()), [])
        payload = json.loads(self.remote_payload())
        self.assertEqual((payload["status"], payload["code"]), ("BLOCKED", "mirror_dir_not_empty"))

    def test_remote_constructor_failure_keeps_blocked_exit(self):
        self.remote.side_effect = OSError("private path")
        self.assertEqual(cycle.main(), 2)
        self.assertIn("status=BLOCKED code=OSError", self.stdout.getvalue())
        self.remote.return_value.write.assert_not_called()

    def test_replace_failure_preserves_exit_and_cleans_temp(self):
        self.failure = cycle.CycleError("recovery_required")
        with patch.object(cycle.os, "replace", side_effect=OSError("private path")):
            self.assertEqual(cycle.main(), 2)
        self.assertIn("status=BLOCKED code=recovery_required", self.stdout.getvalue())
        self.assertFalse(self.signal.exists())
        self.assertEqual(list(self.signal.parent.iterdir()), [self.lease])
        self.remote_payload()
        self.assert_protected()


class ListTextsTests(unittest.TestCase):
    """Files made by the reviewer's app come without a hash in Drive's listing."""

    def listed(self, copied: bytes | None, code: int = 0) -> list:
        remote = cycle.RcloneRemote("tl:")
        rows = [{"Path": "a.json", "Size": 5, "Hashes": {"sha256": "a" * 64}, "ID": "1", "ModTime": "t"},
                {"Path": "b.json", "Size": 5, "ID": "2", "ModTime": "t"},
                {"Path": "huge.json", "Size": 999, "ID": "3", "ModTime": "t"},
                {"Path": "twin.json", "Size": 5, "ID": "4", "ModTime": "t"},
                {"Path": "twin.json", "Size": 5, "ID": "5", "ModTime": "u"}]
        asked = []

        def run(args, data=None, timeout=120):
            if args[0] == "lsjson":
                return subprocess.CompletedProcess(args, 0, json.dumps(rows).encode(), b"")
            asked.append(Path(args[args.index("--files-from-raw") + 1]).read_text(encoding="utf-8"))
            if copied is not None:
                Path(args[2]).mkdir()
                (Path(args[2]) / "b.json").write_bytes(copied)
            return subprocess.CompletedProcess(args, code, b"", b"")

        remote._run = run
        out = [r["sha256"] or r.get("unread", False) for r in remote.list_texts("folder", 100)]
        self.assertEqual(asked, ["b.json\n"])  # only the small ones without a hash are fetched
        self.assertEqual(out[3:], [False, False])  # two under one name: neither is used
        return out[:3]

    def test_missing_hash_is_made_from_the_bytes(self) -> None:
        self.assertEqual(self.listed(b"12345"), ["a" * 64, hashlib.sha256(b"12345").hexdigest(), False])

    def test_file_that_did_not_come_whole_is_unread(self) -> None:
        self.assertEqual(self.listed(None), ["a" * 64, True, False])
        self.assertEqual(self.listed(b"123"), ["a" * 64, True, False])
        self.assertEqual(self.listed(b"12345", code=1), ["a" * 64, True, False])  # the copy itself failed


if __name__ == "__main__":
    unittest.main()
