"""Synthetic E2 decision tests: never call real Gemini or remote Drive."""
from __future__ import annotations

import hashlib
import io
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import e2_gemini_decide as e2
from e1_lote_prepare import LOTES, encode


class TestE2(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = e2.DecisionStore(self.root)
        from unittest.mock import patch as _p
        _g = _p("e2_gemini_decide.MIN_CALL_GAP_SECONDS", 0)
        _g.start(); self.addCleanup(_g.stop)

    def fixture(self, *, matches=None, evidence="React Bits provides React UI components."):
        pid = "0" * 19 + "1"
        rev = "0" * 19 + "2"
        sha = "a" * 64
        iid = hashlib.sha256(("e1|" + pid + "|" + rev + "|" + sha).encode()).hexdigest()[:20]
        row = {"item_id": iid, "package_id": pid, "revision_key": rev,
               "evidence_sha256": sha, "kind": "text",
               "evidence_assessment": {"state": "ELIGIBLE"},
               "evidence_compact": {"evidence": {"samples": [evidence]}},
               "matches": matches if matches is not None else []}
        items = [row]
        lote = {"schema_version": 1, "lote_id": "2026-10-27-01",
                "created_at_utc": "2026-10-27T10:00:00+00:00",
                "created_date_brt": "2026-10-27",
                "status": "PRONTO", "itens": items,
                "items_sha256": hashlib.sha256(encode(items)).hexdigest()}
        path = LOTES + "/2026-10-27/lote.json"
        self.store.create(path, encode(lote))
        return lote, path

    def decision(self, item_id, action="HOLD", reason="MODEL_UNCERTAIN", **changes):
        default = {"item_id": item_id, "acao": action, "motivo": reason,
                   "confianca": 0.5, "record_type": None, "route": None,
                   "target_record_id": None, "record_markdown": None, "claims": []}
        default.update(changes)
        return default

    def test_day_without_lote_is_noop(self):
        self.assertEqual(e2.decide(self.store, responses={"decisoes": []}, apply=True), (0, 0))

    def test_held_decision_bytes_bound_and_written(self):
        lote, path = self.fixture()
        item = lote["itens"][0]
        response = {"decisoes": [self.decision(item["item_id"])]}
        count, written = e2.decide(self.store, responses=response, apply=True)
        self.assertEqual((count, written), (1, 1))
        output = self.store.read(LOTES + "/2026-10-27/decisoes.json")
        decoded = e2.strict_json(output)
        self.assertEqual(decoded["lote_sha256"], hashlib.sha256(self.store.read(path)).hexdigest())
        self.assertEqual(decoded["decisoes"][0]["acao"], "HOLD")
        self.assertFalse((self.root / "00_LIBRARY").exists())
        self.assertEqual(e2.decide(self.store, responses=response, apply=True), (0, 0))

    def test_untrusted_action_is_rejected(self):
        lote, path = self.fixture()
        row = self.decision(lote["itens"][0]["item_id"], action="DELETE")
        with self.assertRaisesRegex(e2.DecisionError, "decision_binding_invalid"):
            e2.build_decision_file(self.store.read(path), "2026-10-27/lote.json", {"decisoes": [row]})

    def test_missing_or_repeated_decision_fails(self):
        lote, path = self.fixture()
        raw = self.store.read(path)
        with self.assertRaisesRegex(e2.DecisionError, "decision_count_invalid"):
            e2.build_decision_file(raw, "2026-10-27/lote.json", {"decisoes": []})

    def test_create_with_bound_quote_is_valid(self):
        lote, path = self.fixture()
        item_id = lote["itens"][0]["item_id"]
        record_id = e2.expected_record_id(item_id)
        markdown = ("RECORD_ID: " + record_id + "\nTYPE: TECHNOLOGY\nSTATUS: TEST\n" +
                    "DOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\nTITLE: React Bits\n" +
                    "## SUMMARY\nReact UI components.\n")
        row = self.decision(item_id, action="CREATE", reason=None, confianca=0.92,
                            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            record_markdown=markdown,
                            claims=[{"text": "React UI components exist.",
                                     "evidence_quote": "React UI components"}])
        result = e2.build_decision_file(self.store.read(path), "2026-10-27/lote.json",
                                        {"decisoes": [row]})
        self.assertEqual(result["decisoes"][0]["acao"], "CREATE")

    def test_create_with_hallucinated_quote_fails(self):
        lote, path = self.fixture()
        item_id = lote["itens"][0]["item_id"]
        record_id = e2.expected_record_id(item_id)
        markdown = ("RECORD_ID: " + record_id + "\nTYPE: TECHNOLOGY\nSTATUS: TEST\n" +
                    "DOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\n")
        row = self.decision(item_id, action="CREATE", reason=None, confianca=0.9,
                            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            record_markdown=markdown,
                            claims=[{"text": "Fake feature", "evidence_quote": "unrelated invented feature"}])
        with self.assertRaisesRegex(e2.DecisionError, "claim_not_grounded"):
            e2.build_decision_file(self.store.read(path), "2026-10-27/lote.json",
                                   {"decisoes": [row]})

    def test_create_blocked_when_canonical_matches_exist(self):
        target = "b" * 20
        lote, path = self.fixture(matches=[{"record_id": target, "title": "React Bits"}])
        item_id = lote["itens"][0]["item_id"]
        row = self.decision(item_id, action="CREATE", reason=None, confianca=0.9,
                            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            record_markdown="RECORD_ID: " + e2.expected_record_id(item_id) +
                            "\nTYPE: TECHNOLOGY\nSTATUS: TEST\nDOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\n",
                            claims=[{"text": "One claim", "evidence_quote": "React UI components"}])
        with self.assertRaisesRegex(e2.DecisionError, "create_duplicate_risk"):
            e2.build_decision_file(self.store.read(path), "2026-10-27/lote.json",
                                   {"decisoes": [row]})

    def test_update_to_a_malformed_id_is_blocked(self):
        target = "b" * 20
        lote, path = self.fixture(matches=[{"record_id": target}])
        item_id = lote["itens"][0]["item_id"]
        row = self.decision(item_id, action="UPDATE", reason=None, confianca=0.9,
                            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            target_record_id="not-an-id",
                            record_markdown="RECORD_ID: not-an-id" +
                            "\nTYPE: TECHNOLOGY\nSTATUS: TEST\nDOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\n",
                            claims=[{"text": "One claim", "evidence_quote": "React UI components"}])
        with self.assertRaisesRegex(e2.DecisionError, "update_target_invalid"):
            e2.build_decision_file(self.store.read(path), "2026-10-27/lote.json",
                                   {"decisoes": [row]})

    def test_lote_tampering_is_blocked(self):
        lote, path = self.fixture()
        lote["itens"][0]["kind"] = "image"
        (self.root / path).write_bytes(encode(lote))
        with self.assertRaisesRegex(e2.DecisionError, "lote_contract_invalid"):
            e2.decide(self.store, responses={"decisoes": []}, apply=False)

    def test_confidence_below_threshold_blocks_write(self):
        lote, path = self.fixture()
        item_id = lote["itens"][0]["item_id"]
        row = self.decision(item_id, action="CREATE", reason=None, confianca=0.7,
                            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            record_markdown="NO RECORD", claims=[])
        with self.assertRaisesRegex(e2.DecisionError, "record_decision_invalid"):
            e2.build_decision_file(self.store.read(path), "2026-10-27/lote.json",
                                   {"decisoes": [row]})

    def test_duplicate_json_keys_rejected(self):
        with self.assertRaisesRegex(e2.DecisionError, "json_invalid"):
            e2.strict_json(b'{"decisoes":[],"decisoes":[]}')

    def test_unexpected_source_metadata_rejected(self):
        lote, path = self.fixture()
        lote["itens"][0]["evidence_compact"]["private_name"] = "no"
        lote["items_sha256"] = hashlib.sha256(encode(lote["itens"])).hexdigest()
        with self.assertRaisesRegex(e2.DecisionError, "item_evidence_invalid"):
            e2.validate_lote(encode(lote), "2026-10-27/lote.json")


    def test_invalid_live_model_answer_becomes_hold_not_blocked_lot(self):
        from unittest.mock import patch
        lote, _ = self.fixture()
        iid = lote["itens"][0]["item_id"]
        bad = {"decisoes": [self.decision(iid, "CREATE", None, confianca=0.95,
               record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
               record_markdown="no headers", claims=[])]}
        with patch.object(e2, "ask_gemini", return_value=bad):
            self.assertEqual(e2.decide(self.store, api_key="k", apply=True), (1, 1))
        import json
        out = json.loads((self.root / LOTES / "2026-10-27/decisoes.json").read_bytes())
        self.assertEqual((out["decisoes"][0]["acao"], out["decisoes"][0]["motivo"]), ("HOLD", "MODEL_UNCERTAIN"))
        # Unusable twice (one corrected try): held, and looked at again later.
        self.assertTrue((self.root / LOTES / "2026-10-27/reanalise.json").exists())

    def test_transport_failure_still_aborts(self):
        self.fixture()
        for code in ("model_quota_blocked", "model_deadline_exceeded", "model_network_failed",
                     "model_server_failed"):
            with self.subTest(code=code), \
                 patch.object(e2.time, "monotonic", return_value=100.0), \
                 patch.object(e2, "_last_call", [0.0]), \
                 patch.object(e2, "ask_gemini", side_effect=e2.DecisionError(code)):
                expected = "model_cycle_budget_exceeded" if code == "model_quota_blocked" else code
                with self.assertRaisesRegex(e2.DecisionError, "^" + expected + "$"):
                    e2.decide(self.store, api_key="k", apply=True, max_seconds=10)
                self.assertFalse((self.root / LOTES / "2026-10-27/decisoes.json").exists())

    def test_unparseable_model_answer_holds_item(self):
        from unittest.mock import patch
        self.fixture()
        with patch.object(e2, "ask_gemini", side_effect=e2.DecisionError("model_response_invalid")):
            self.assertEqual(e2.decide(self.store, api_key="k", apply=True), (1, 1))
        import json
        from e3_lote_state import reanalysis_items
        lote_raw = (self.root / LOTES / "2026-10-27/lote.json").read_bytes()
        decisions_raw = (self.root / LOTES / "2026-10-27/decisoes.json").read_bytes()
        sidecar_raw = (self.root / LOTES / "2026-10-27/reanalise.json").read_bytes()
        iid = json.loads(lote_raw)["itens"][0]["item_id"]
        self.assertEqual(reanalysis_items(lote_raw, decisions_raw, sidecar_raw), {iid})
        self.assertEqual(json.loads(sidecar_raw)["code"], "model_response_invalid")

    def test_every_unusable_answer_is_marked_for_reanalysis(self):
        from unittest.mock import patch
        for code in ("model_response_truncated", "model_response_oversize"):
            with self.subTest(code=code):
                for name in ("lote.json", "decisoes.json", "reanalise.json"):
                    (self.root / LOTES / "2026-10-27" / name).unlink(missing_ok=True)
                self.fixture()
                with patch.object(e2, "ask_gemini", side_effect=e2.DecisionError(code)):
                    self.assertEqual(e2.decide(self.store, api_key="k", apply=True), (1, 1))
                self.assertTrue((self.root / LOTES / "2026-10-27/reanalise.json").exists())


class NoteContentTests(unittest.TestCase):
    """Only what was read enters a note, and what was read enters whole."""

    READ = ["Passo 1: npx react-bits@latest add Card", "Repo: github.com/acme/react-bits", "Use o VidRush"]

    def item(self, **reading):
        return {"item_id": "a" * 20, "kind": "image", "matches": [],
                "evidence_compact": {"evidence": {"reading": {"visible_text": self.READ, **reading}}}}

    def answer(self, body, **changes):
        return {"decisoes": [{"item_id": "a" * 20, "acao": "CREATE", "motivo": None, "confianca": 0.9,
                "record_type": "SOURCE", "route": "SOURCES/UI", "target_record_id": None,
                "record_markdown": "TITLE: Cartões\n# Cartões\n\n## SUMMARY\nResumo.\n\n## HOW TO USE\n" + body,
                "claims": [{"text": "Fato", "evidence_quote": "npx react-bits@latest add Card"}], **changes}]}

    def note(self, body, *, last=False, **reading):
        return e2.single_decision(self.item(**reading), self.answer(body), [], {}, last=last)["record_markdown"]

    def test_what_was_read_stays_exactly(self):
        body = ("1. Rode `npx react-bits@latest add Card`\n2. Veja https://github.com/acme/react-bits.\n"
                "3. Abra o VidRush, sem YouTube nem planos e/ou custos de 2026.\n```\nnpx react-bits@latest add Card\n```")
        self.assertIn(body, self.note(body))

    def test_what_was_not_read_is_refused_then_left_out(self):
        for line in ("Rode `npm install react-bits`", "Rode npm install react-bits agora", "Veja github.com/acme/other",
                     "Veja https://github.com/acme/react", "Siga @acme.dev", "Repositório other-org/react-bits",
                     "Combine com o SuperTool", "Modelo GPT-9", "```\nrm -rf pasta\n```"):
            with self.subTest(line=line):
                with self.assertRaisesRegex(e2.DecisionError, "term_not_in_evidence"):
                    self.note("Passo bom.\n" + line)
                text = self.note("Passo bom.\n" + line, last=True)
                self.assertIn("Passo bom.", text)
                self.assertNotIn(line.strip("`\n"), text)

    def test_title_not_read_is_never_published(self):
        answer = self.answer("Passo bom.")
        answer["decisoes"][0]["record_markdown"] = "TITLE: SuperTool\n# SuperTool\n\n## SUMMARY\nResumo.\n"
        with self.assertRaisesRegex(e2.DecisionError, "term_not_in_evidence"):
            e2.single_decision(self.item(), answer, [], {}, last=True)

    def test_every_new_note_carries_the_warning_and_a_cut_reading_is_told(self):
        text = self.note("Passo bom.")
        self.assertIn("# Cartões\n\n" + e2.NOTICE, text)
        self.assertNotIn(e2.CUT_NOTICE, text)
        self.assertIn(e2.CUT_NOTICE, self.note("Passo bom.", cut="sim"))

    def test_update_only_to_a_record_the_model_was_shown(self):
        record = {"record_type": "TECHNOLOGY", "title": "React Bits", "domain": "02_WEB", "category": "UI"}
        answer = self.answer("", acao="UPDATE", target_record_id="b" * 20)
        got = e2.single_decision(self.item(), answer, [], {"b" * 20: record})
        self.assertEqual((got["target_record_id"], got["route"]), ("b" * 20, "02_WEB/UI"))
        with self.assertRaises(e2.DecisionError):
            e2.single_decision(self.item(), answer, [], {"c" * 20: record})

    def test_titles_reach_the_prompt_closest_first_within_the_budget(self):
        records = {f"{i:020x}": {"record_id": f"{i:020x}", "title": f"Assunto {i} " + "x" * 60} for i in range(300)}
        records["f" * 20] = {"record_id": "f" * 20, "title": "Zebra VidRush"}
        titles = e2.titles_for(self.item(), records)
        self.assertEqual(next(iter(titles)), "f" * 20)
        self.assertLess(len(titles), 300)
        self.assertLessEqual(len(encode(titles)), e2.MAX_TITLES_BYTES)
        prompt = e2.build_prompt({**self.item(), "library_titles": titles})
        self.assertEqual(prompt["library_titles"], titles)


class ModelHttpTests(unittest.TestCase):
    def setUp(self):
        self.item = {"item_id": "test", "evidence_compact": {}, "matches": [], "kind": "text"}
        self.opener = self.enterContext(patch.object(e2.urllib.request, "build_opener")).return_value

    def test_http_errors_expose_only_safe_codes(self):
        for status in (400, 500, 502, 503, 504, 505):
            with self.subTest(status=status), io.BytesIO(b"private body") as body:
                self.opener.open.side_effect = HTTPError(
                    "https://example.invalid/private", status, "private message", {}, body)
                expected = ("model_server_failed" if status in (500, 502, 503, 504)
                            else f"model_http_blocked_{status}")
                with self.assertRaises(e2.DecisionError) as caught:
                    e2._ask_gemini_http(self.item, "test")
                self.assertEqual(str(caught.exception), expected)
                self.assertTrue(body.closed)

    def test_non_200_response_exposes_only_status(self):
        response = self.opener.open.return_value.__enter__.return_value
        response.status = 201
        with self.assertRaisesRegex(e2.DecisionError, "^model_http_blocked_201$"):
            e2._ask_gemini_http(self.item, "test")
        response.read.assert_not_called()

    def test_worker_error_codes_are_filtered(self):
        for code, expected in (("model_server_failed", "model_server_failed"),
                               ("model_http_blocked_400", "model_http_blocked_400"),
                               ("model_http_blocked_abc", "model_worker_failed"),
                               ("model_http_blocked_400\n", "model_worker_failed"),
                               ("free text", "model_worker_failed")):
            result = e2.subprocess.CompletedProcess([], 2, stdout=encode({"error": code}))
            with self.subTest(code=code), patch.object(e2.subprocess, "run", return_value=result):
                with self.assertRaises(e2.DecisionError) as caught:
                    e2.ask_gemini(self.item, "test")
                self.assertEqual(str(caught.exception), expected)


class PacedAskTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.sleep = self.enterContext(patch.object(e2.time, "sleep", side_effect=self.advance))
        self.enterContext(patch.object(e2.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(e2, "_last_call", [0.0]))
        self.ask = self.enterContext(patch.object(e2, "ask_gemini"))

    def advance(self, seconds):
        self.now += seconds

    def test_retry_succeeds_once_after_expected_wait(self):
        for code, delay in (("model_deadline_exceeded", 20.0),
                            ("model_network_failed", 20.0),
                            ("model_server_failed", 20.0),
                            ("model_quota_blocked", 35.0)):
            with self.subTest(code=code):
                e2._last_call[0] = 0.0
                self.ask.reset_mock()
                self.sleep.reset_mock()
                answer = {"decisoes": []}
                self.ask.side_effect = [e2.DecisionError(code), answer]
                self.assertIs(e2.paced_ask({}, "test", self.now + 120), answer)
                self.sleep.assert_called_once_with(delay)
                self.assertEqual(self.ask.call_count, 2)
                self.assertEqual(self.ask.call_args.kwargs["timeout"], 60)

    def test_short_budget_stops_before_the_longer_wait(self):
        for code in ("model_deadline_exceeded", "model_network_failed", "model_server_failed"):
            with self.subTest(code=code):
                e2._last_call[0] = 0.0
                self.ask.reset_mock()
                self.sleep.reset_mock()
                second = e2.DecisionError(code)
                self.ask.side_effect = [e2.DecisionError(code), second, {}]
                with self.assertRaises(e2.DecisionError) as caught:
                    e2.paced_ask({}, "test", self.now + 120)
                self.assertIs(caught.exception, second)
                self.assertEqual(self.ask.call_count, 2)
                self.sleep.assert_called_once_with(20.0)

    def test_transient_failures_wait_longer_each_time(self):
        for code in ("model_deadline_exceeded", "model_network_failed", "model_server_failed"):
            with self.subTest(code=code):
                e2._last_call[0] = 0.0
                self.ask.reset_mock()
                self.sleep.reset_mock()
                answer = {"decisoes": []}
                self.ask.side_effect = [e2.DecisionError(code)] * 3 + [answer]
                self.assertIs(e2.paced_ask({}, "test", self.now + 600), answer)
                self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [20.0, 60.0, 120.0])

    def test_transient_failures_stop_after_the_last_wait(self):
        last = e2.DecisionError("model_server_failed")
        self.ask.side_effect = [e2.DecisionError("model_server_failed") for _ in range(3)] + [last, {}]
        with self.assertRaises(e2.DecisionError) as caught:
            e2.paced_ask({}, "test", self.now + 600)
        self.assertIs(caught.exception, last)
        self.assertEqual(self.ask.call_count, 4)

    def test_quota_is_retried_only_once(self):
        self.ask.side_effect = [e2.DecisionError("model_quota_blocked"),
                                e2.DecisionError("model_server_failed"),
                                e2.DecisionError("model_quota_blocked"), {}]
        with self.assertRaisesRegex(e2.DecisionError, "^model_quota_blocked$"):
            e2.paced_ask({}, "test", self.now + 600)
        self.assertEqual(self.ask.call_count, 3)

    def test_insufficient_budget_preserves_original_error(self):
        for code in ("model_deadline_exceeded", "model_network_failed", "model_server_failed"):
            with self.subTest(code=code):
                e2._last_call[0] = 0.0
                self.ask.reset_mock()
                original = e2.DecisionError(code)
                self.ask.side_effect = original
                with self.assertRaises(e2.DecisionError) as caught:
                    e2.paced_ask({}, "test", self.now + 85)
                self.assertIs(caught.exception, original)
                self.ask.assert_called_once()
                self.sleep.assert_not_called()

    def test_other_errors_do_not_retry(self):
        for code in ("model_worker_failed", "model_http_blocked_400"):
            with self.subTest(code=code):
                e2._last_call[0] = 0.0
                self.ask.reset_mock()
                self.ask.side_effect = e2.DecisionError(code)
                with self.assertRaisesRegex(e2.DecisionError, "^" + code + "$"):
                    e2.paced_ask({}, "test", self.now + 120)
                self.ask.assert_called_once()
                self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
