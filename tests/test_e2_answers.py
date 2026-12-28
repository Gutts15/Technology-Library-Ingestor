"""An answer the model already gave survives a lot that stops halfway."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import e123_cloud_cycle as cycle  # noqa: E402
import e2_gemini_decide as e2  # noqa: E402
from e2_gemini_decide import DecisionError  # noqa: E402
from tests import test_e123_cloud_cycle as cloud  # noqa: E402

NOTES = {"a-new.txt": "Pixel Rig Tool enables rigging workflows for 2D sprites.\n",
         "b-junk.txt": "Grocery list: buy milk, eggs and bread tomorrow morning please.\n",
         "c-junk.txt": "Grocery list: buy rice, beans and coffee next friday afternoon please.\n"}


class AnswerTests(cloud.CloudCycleTests):
    """Reuses the simulated Drive; the inherited tests run in their own file."""

    def setUp(self):
        super().setUp()
        waits = patch.object(e2, "SLOW_RETRY_WAITS_SECONDS", ())
        waits.start()
        self.addCleanup(waits.stop)
        self.calls = []
        self.codes = dict(e2.HOLD_CODES)  # counted per process

    def model(self, *, down_after=None, code="model_server_failed", answer=None):
        good = answer or cloud.fake_gemini(self.drive)

        def ask(item, api_key, timeout=60):
            if down_after is not None and len(self.calls) >= down_after:
                raise DecisionError(code)
            self.calls.append(item["item_id"])
            return good(item, api_key, timeout)
        return ask

    def drop_all(self):
        for name, text in NOTES.items():
            self.drop(name, text)

    def saved(self):
        return sorted((self.drive.base / e2.ANSWERS).glob("*.json"))

    def decisions(self):
        return list((self.drive.base / cycle.LOTES).rglob("decisoes*.json"))

    def test_next_cycle_goes_on_from_where_the_model_stopped(self):
        self.drop_all()
        report = {}
        self.runs += 1
        with patch.object(e2, "ask_gemini", side_effect=self.model(down_after=2)):
            with self.assertRaisesRegex(DecisionError, "^model_server_failed$"):
                cycle.run_cycle(self.tmp / "mirror-1", self.drive, cloud.COORD, day="2026-11-01",
                                api_key="test", report=report)
        self.assertEqual((report["e2_answers_saved"], report["e2_answers_reused"]), (2, 0))
        self.assertEqual((len(self.saved()), self.decisions()), (1, []))
        self.assertFalse((self.drive.base / cloud.CREATED).exists())  # no note from half a lot
        r2 = self.run_with("2026-11-02", self.model())
        self.assertEqual((r2["e2_answers_saved"], r2["e2_answers_reused"]), (1, 2))
        self.assertEqual((len(self.calls), len(set(self.calls))), (3, 3))  # nobody asked twice
        self.assertEqual((r2["e2_decisions"], r2["action_create"], r2["action_reject"]), (3, 1, 2))
        self.assertTrue((self.drive.base / cloud.CREATED).is_file())

    def test_result_is_the_same_as_without_the_stop(self):
        self.drop_all()
        with self.assertRaises(DecisionError):
            self.run_with("2026-11-01", self.model(down_after=1))
        self.run_with("2026-11-01", self.model())
        stopped = self.decisions()[0].read_bytes()
        other = cloud.CloudCycleTests("run_cycle")
        other.setUp()
        try:
            for name, text in NOTES.items():
                other.drop(name, text)
            other.run_cycle("2026-11-01")
            whole = next((other.drive.base / cycle.LOTES).rglob("decisoes*.json")).read_bytes()
        finally:
            other.tearDown()
            other.doCleanups()
        self.assertEqual(json.loads(stopped)["decisoes"], json.loads(whole)["decisoes"])

    def test_a_changed_question_is_asked_again(self):
        self.drop_all()
        with self.assertRaises(DecisionError):
            self.run_with("2026-11-01", self.model(down_after=2))
        with patch.object(e2, "DECISION_INSTRUCTION", e2.DECISION_INSTRUCTION + "More.\n"):
            r = self.run_with("2026-11-02", self.model())
        self.assertEqual((r["e2_answers_reused"], len(self.calls)), (0, 5))

    def test_answers_of_another_lot_or_broken_file_are_not_used(self):
        self.drop_all()
        with self.assertRaises(DecisionError):
            self.run_with("2026-11-01", self.model(down_after=2))
        path, = self.saved()
        good = json.loads(path.read_bytes())
        for raw in (b"{", b"[]", json.dumps({**good, "lote_sha256": "0" * 64}).encode(),
                    json.dumps({**good, "answers": {k: "x" for k in good["answers"]}}).encode()):
            with self.subTest(raw=raw[:20]):
                path.write_bytes(raw)
                self.calls.clear()
                with self.assertRaises(DecisionError):
                    self.run_with("2026-11-02", self.model(down_after=2))
                self.assertEqual(len(self.calls), 2)

    def test_what_is_not_the_services_fault_forgets_the_answers(self):
        # Kept, an answer that stops the lot would stop it in every cycle.
        self.drop_all()
        with patch.object(e2, "publishable", return_value="transaction_simulation_failed"):
            with self.assertRaisesRegex(DecisionError, "transaction_simulation_failed"):
                self.run_with("2026-11-01", self.model())
        path, = self.saved()
        self.assertEqual(json.loads(path.read_bytes())["answers"], {})
        asked = len(self.calls)
        r = self.run_with("2026-11-02", self.model())
        self.assertEqual((r["e2_answers_reused"], len(self.calls) - asked), (0, 3))

    def test_a_crash_after_the_answers_forgets_them_too(self):
        self.drop_all()
        with patch.object(e2, "build_decision_file", side_effect=DecisionError("decision_file_too_large")):
            with self.assertRaisesRegex(DecisionError, "decision_file_too_large"):
                self.run_with("2026-11-01", self.model())
        with patch.object(e2, "single_decision", side_effect=KeyError("x")):
            with self.assertRaises(KeyError):
                self.run_with("2026-11-02", self.model())
        self.assertEqual(json.loads(self.saved()[0].read_bytes())["answers"], {})

    def test_reanalysis_in_a_later_lot_asks_the_model_again(self):
        self.drop("a-new.txt", NOTES["a-new.txt"])
        r1 = self.run_with("2026-11-01", self.model(answer=lambda *a: {"decisoes": []}))
        self.assertEqual(r1["action_hold"], 1)
        first = len(self.calls)
        r2 = self.run_with("2026-11-02", self.model())
        self.assertEqual((r2["e2_answers_reused"], len(self.calls) - first), (0, 1))
        self.assertEqual((r2["e2_decisions"], r2["action_create"]), (1, 1))

    def test_an_uncertain_save_stops_the_cycle_and_the_next_one_goes_on(self):
        self.drop_all()
        real = self.drive.write

        def write(rel, raw):
            return False if rel.startswith(e2.ANSWERS) and len(self.calls) == 2 else real(rel, raw)
        with patch.object(self.drive, "write", side_effect=write):
            with self.assertRaises(cycle.UncertainRemote):
                self.run_with("2026-11-01", self.model())
        self.assertEqual(self.decisions(), [])
        r = self.run_with("2026-11-02", self.model())
        self.assertEqual((r["e2_answers_reused"], r["e2_decisions"]), (1, 3))

    def test_nothing_is_written_again_after_a_save_that_was_not_confirmed(self):
        self.drop_all()
        real_read, real_write, writes = self.drive.read, self.drive.write, []

        def write(rel, raw):
            if rel.startswith(e2.ANSWERS):
                writes.append(raw)
            return real_write(rel, raw)

        def read(rel):
            if rel.startswith(e2.ANSWERS) and len(writes) == 2:
                raise TimeoutError
            return real_read(rel)
        with patch.object(self.drive, "write", side_effect=write), patch.object(self.drive, "read", side_effect=read):
            with self.assertRaises(TimeoutError):
                self.run_with("2026-11-01", self.model())
        self.assertEqual(len(writes), 2)
        self.assertEqual(self.decisions(), [])
        r = self.run_with("2026-11-02", self.model())
        self.assertEqual((r["e2_answers_reused"], r["e2_decisions"]), (2, 3))

    def test_one_decision_without_its_list_is_the_same_decision(self):
        # The model often answers {"decisoes": {...}} where {"decisoes": [{...}]} was asked.
        self.drop_all()
        good = cloud.fake_gemini(self.drive)
        r = self.run_with("2026-11-01", self.model(
            answer=lambda *a: {"decisoes": good(*a)["decisoes"][0]}))
        self.assertEqual((r["action_create"], r["action_reject"], len(self.calls)), (1, 2, 3))
        self.assertEqual(r["e2_hold_codes"], self.codes)

    def test_the_decision_without_its_list_passes_the_same_checks(self):
        self.drop("a-new.txt", NOTES["a-new.txt"])
        good = cloud.fake_gemini(self.drive)
        item = self.one_item()
        right = good(item, "k")["decisoes"][0]
        self.assertEqual(e2.single_decision(item, {"decisoes": right}, [], {})["acao"], "CREATE")
        quote = [{"text": "Rigging for sprites", "evidence_quote": "words that are not in the post"}]
        for change, code in (({"item_id": "f" * 20}, "decision_binding_invalid"),
                             ({"confianca": 2}, "confidence_invalid"),
                             ({"confianca": 0.1}, "record_decision_invalid"),
                             ({"extra": 1}, "decision_fields_invalid"),
                             ({"claims": quote}, "claim_not_grounded")):
            for shape in ({**right, **change}, [{**right, **change}]):  # refused for the same reason
                with self.subTest(change=change), self.assertRaisesRegex(DecisionError, f"^{code}$"):
                    e2.single_decision(item, {"decisoes": shape}, [], {})
        for rows, code in (([], "model_item_count_invalid"), (None, "model_item_count_invalid"),
                           ("x", "model_item_count_invalid"), ([right, right], "model_item_count_invalid"),
                           ({}, "decision_fields_invalid")):
            with self.subTest(rows=rows), self.assertRaisesRegex(DecisionError, code):
                e2.single_decision(item, {"decisoes": rows}, [], {})

    def test_a_field_of_the_wrong_type_never_stops_the_lot(self):
        self.drop("a-new.txt", NOTES["a-new.txt"])
        good, item = cloud.fake_gemini(self.drive), self.one_item()
        right = good(item, "k")["decisoes"][0]
        # DecisionError is this item only; any other exception would stop all of them.
        def refused(change, code):
            for shape in (dict, lambda d: [d]):
                with self.subTest(change=change), self.assertRaisesRegex(DecisionError, f"^{code}$"):
                    e2.single_decision(item, {"decisoes": shape({**right, **change})}, [], {})
        for name in set(right) - {"claims"}:
            code = "confidence_invalid" if name == "confianca" else "decision_fields_invalid"
            for wrong in ([], {}, [1], "7" if name == "confianca" else 7):
                for action in ("CREATE", "UPDATE", "UNCHANGED", "HOLD"):
                    refused({"acao": action, name: wrong}, code)
        for wrong in ([], {}, [1], 7):
            refused({"claims": wrong}, "claim_invalid" if wrong == [1] else "claims_invalid")

    def one_item(self):
        if not hasattr(self, "item"):
            with self.assertRaises(DecisionError):
                self.run_with("2026-11-01", self.model(down_after=0))
            path, = (self.tmp / f"mirror-{self.runs}" / cycle.LOTES).rglob("lote.json")
            self.item = json.loads(path.read_bytes())["itens"][0]
        return self.item

    def test_only_a_known_service_failure_keeps_the_answers(self):
        self.drop_all()
        for code, kept in (("model_quota_blocked", 2), ("model_network_failed", 2), ("model_http_blocked_529", 2),
                           ("model_http_blocked_400", 0), ("model_worker_failed", 0)):
            with self.subTest(code=code):
                self.calls.clear()
                for path in self.saved():
                    path.unlink()
                with patch.object(e2, "QUOTA_RETRY_WAIT_SECONDS", 0), self.assertRaisesRegex(DecisionError, code):
                    self.run_with("2026-11-01", self.model(down_after=2, code=code))
                self.assertEqual(len(json.loads(self.saved()[0].read_bytes())["answers"]), kept)
        self.assertFalse(e2.service_failure(DecisionError("model_prompt_oversize")))

    def test_the_lot_is_checked_before_a_project_folder_gets_a_note(self):
        self.drop_all()
        placed = []

        class References:
            def resume(self, item):
                return None

            def separate(self, items, replies):
                placed.append(len(replies))
                return replies

        with self.assertRaises(DecisionError):
            self.run_with("2026-11-01", self.model(down_after=0))
        store = e2.DecisionStore(self.tmp / f"mirror-{self.runs}")
        with patch.object(e2, "ask_gemini", side_effect=self.model()), \
                patch.object(e2, "build_decision_file", side_effect=DecisionError("decision_file_too_large")):
            with self.assertRaisesRegex(DecisionError, "decision_file_too_large"):
                e2.decide(store, api_key="test", apply=True, references=References())
        self.assertEqual(placed, [])

    def test_time_running_out_also_keeps_the_answers(self):
        self.drop_all()
        with self.assertRaisesRegex(DecisionError, "model_cycle_budget_exceeded"):
            self.run_with("2026-11-01", self.model(down_after=2, code="model_cycle_budget_exceeded"))
        r = self.run_with("2026-11-02", self.model())
        self.assertEqual(r["e2_answers_reused"], 2)


# Only the new tests here, not the inherited ones again.
for _name in [n for n in dir(cloud.CloudCycleTests) if n.startswith("test_")]:
    if _name not in AnswerTests.__dict__:
        setattr(AnswerTests, _name, None)

if __name__ == "__main__":
    unittest.main()
