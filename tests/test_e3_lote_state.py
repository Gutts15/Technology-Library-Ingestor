"""Offline reconciliation of immutable E1 lots and E3 terminal sidecars."""
from __future__ import annotations

import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from tests.test_e1_lote_prepare import TestE1Prepare
from e1_lote_prepare import LOTES, encode, PreparationError
from e2_gemini_decide import MODEL
from e3_lote_state import LotStateError, related_paths, verify_settlement
from e3_terminal_receipt import build_terminal_receipt


class LotSidecarStateTests(unittest.TestCase):
    def setUp(self):
        self.fixture_case = TestE1Prepare("test_empty_index_yields_no_lote")
        self.fixture_case.setUp()
        self.addCleanup(self.fixture_case.temp.cleanup)
        self.fixture_case.fixture()
        self.store = self.fixture_case.store
        self.root = self.fixture_case.root
        self.lot, self.path, _ = self.fixture_case.prepare(self.store, "2026-10-27") if hasattr(self.fixture_case, "prepare") else (None, None, None)
        if self.lot is None:
            from e1_lote_prepare import prepare
            self.lot, self.path, _ = prepare(self.store, "2026-10-27")
        self.raw = encode(self.lot)
        self.store.create(self.path, self.raw)
        self.relative = self.path[len(LOTES) + 1:]
        self.decisions_rel, self.receipt_rel = related_paths(self.relative)

    def response(self):
        row = self.lot["itens"][0]
        return {"schema_version": 1, "lote_id": self.lot["lote_id"],
                "lote_sha256": hashlib.sha256(self.raw).hexdigest(), "model": MODEL,
                "canonical_write_performed": False,
                "decisoes": [{"item_id": row["item_id"], "acao": "HOLD",
                             "motivo": "MODEL_UNCERTAIN", "confianca": 0.6,
                             "record_type": None, "route": None,
                             "target_record_id": None, "record_markdown": None,
                             "claims": []}]}

    def create_sidecar(self):
        raw_decisions = encode(self.response())
        sidecar = build_terminal_receipt(
            self.raw, self.relative, raw_decisions,
            commit_journal=None, verified_receipt_raw=None)
        self.store.create(LOTES + "/" + self.decisions_rel, raw_decisions)
        self.store.create(LOTES + "/" + self.receipt_rel, encode(sidecar))
        return raw_decisions, sidecar

    def settle_invalid_hold(self, raw_lot, relative, *, mark=True):
        """Settle a lot as E2 does after an unparseable Gemini answer."""
        import json
        from e3_lote_state import build_reanalysis, reanalysis_path
        lot = json.loads(raw_lot)
        rows = [{"item_id": row["item_id"], "acao": "HOLD", "motivo": "MODEL_UNCERTAIN",
                 "confianca": 0, "record_type": None, "route": None,
                 "target_record_id": None, "record_markdown": None, "claims": []}
                for row in lot["itens"]]
        raw_decisions = encode({"schema_version": 1, "lote_id": lot["lote_id"],
                                "lote_sha256": hashlib.sha256(raw_lot).hexdigest(),
                                "model": MODEL, "canonical_write_performed": False,
                                "decisoes": rows})
        decisions_rel, receipt_rel = related_paths(relative)
        receipt = build_terminal_receipt(raw_lot, relative, raw_decisions,
                                         commit_journal=None, verified_receipt_raw=None)
        self.store.create(LOTES + "/" + decisions_rel, raw_decisions)
        self.store.create(LOTES + "/" + receipt_rel, encode(receipt))
        if mark:
            sidecar = build_reanalysis(raw_lot, raw_decisions, [r["item_id"] for r in rows])
            self.store.create(LOTES + "/" + reanalysis_path(relative), encode(sidecar))

    def test_invalid_answer_hold_is_reanalysed_twice_then_final(self):
        from e1_lote_prepare import past_state, prepare
        item = self.lot["itens"][0]["item_id"]
        raw, relative = self.raw, self.relative
        for attempt, day in enumerate(("2026-10-28", "2026-10-29"), start=1):
            self.settle_invalid_hold(raw, relative)
            skip, pending, _ = past_state(self.store)
            self.assertFalse(pending)
            self.assertNotIn(item, skip)
            lot, path, _ = prepare(self.store, day)
            self.assertEqual([r["item_id"] for r in lot["itens"]], [item])
            raw = encode(lot)
            self.store.create(path, raw)
            relative = path[len(LOTES) + 1:]
        self.settle_invalid_hold(raw, relative)  # second reanalysis also failed
        skip, pending, _ = past_state(self.store)
        self.assertIn(item, skip)
        self.assertEqual(prepare(self.store, "2026-10-30")[0], None)

    def test_hold_without_reanalysis_mark_is_final(self):
        from e1_lote_prepare import past_state, prepare
        self.settle_invalid_hold(self.raw, self.relative, mark=False)
        skip, _, _ = past_state(self.store)
        self.assertIn(self.lot["itens"][0]["item_id"], skip)
        self.assertIsNone(prepare(self.store, "2026-10-28")[0])

    def test_repeated_item_without_marked_hold_rejected(self):
        from e1_lote_prepare import past_state
        self.create_sidecar()  # HOLD with confidence 0.6: not an unusable answer
        again = dict(self.lot, lote_id="2026-10-28-01", created_date_brt="2026-10-28")
        self.store.create(LOTES + "/2026-10-28/lote.json", encode(again))
        with self.assertRaisesRegex(PreparationError, "previous_lote_invalid"):
            past_state(self.store)

    def test_reanalysis_sidecar_must_bind_to_held_items(self):
        from e3_lote_state import build_reanalysis, reanalysis_items
        raw_decisions = encode(self.response())  # HOLD 0.6, not an unusable answer
        item = self.lot["itens"][0]["item_id"]
        with self.assertRaisesRegex(LotStateError, "reanalysis_items_invalid"):
            build_reanalysis(self.raw, raw_decisions, [item])
        response = self.response()
        response["decisoes"][0]["confianca"] = 0
        raw_decisions = encode(response)
        sidecar = build_reanalysis(self.raw, raw_decisions, [item])
        self.assertEqual(reanalysis_items(self.raw, raw_decisions, encode(sidecar)), {item})
        with self.assertRaisesRegex(LotStateError, "reanalysis_sidecar_unbound"):
            reanalysis_items(self.raw, raw_decisions, encode(dict(sidecar, decisoes_sha256="0" * 64)))

    def test_pending_lot_blocks_new_work_without_receipt(self):
        from e1_lote_prepare import past_state
        _, pending, _ = past_state(self.store)
        self.assertTrue(pending)

    def test_valid_sidecar_unlocks_next_lot_without_reprocessing(self):
        from e1_lote_prepare import past_state, prepare
        self.create_sidecar()
        seen, pending, _ = past_state(self.store)
        self.assertFalse(pending)
        self.assertEqual(len(seen), 1)
        self.fixture_case.fixture(count=2)
        next_lot, next_path, _ = prepare(self.store, "2026-10-28")
        self.assertEqual(len(next_lot["itens"]), 1)
        self.assertNotEqual(next_lot["itens"][0]["item_id"], self.lot["itens"][0]["item_id"])
        self.assertEqual(next_path, LOTES + "/2026-10-28/lote.json")

    def test_receipt_without_decisions_fails_closed(self):
        from e1_lote_prepare import past_state
        self.store.create(LOTES + "/" + self.receipt_rel, b"{}")
        with self.assertRaisesRegex(PreparationError, "settlement_decisions_missing"):
            past_state(self.store)

    def test_edited_lot_digest_rejected(self):
        raw_decisions, receipt = self.create_sidecar()
        tampered = self.raw + b" "
        with self.assertRaisesRegex(LotStateError, "identity_binding_invalid"):
            verify_settlement(tampered, self.relative, raw_decisions, encode(receipt))

    def test_missing_result_rejected(self):
        decisions, receipt = self.create_sidecar()
        receipt["resultados"] = []
        with self.assertRaisesRegex(LotStateError, "rows_count_mismatch"):
            verify_settlement(self.raw, self.relative, decisions, encode(receipt))

    def test_action_disagreement_rejected(self):
        decisions, receipt = self.create_sidecar()
        receipt["resultados"][0]["acao"] = "CREATE"
        with self.assertRaisesRegex(LotStateError, "result_item_unbound"):
            verify_settlement(self.raw, self.relative, decisions, encode(receipt))

    def test_duplicate_json_keys_rejected(self):
        decisions, receipt = self.create_sidecar()
        with self.assertRaisesRegex(LotStateError, "sidecar_json_invalid"):
            verify_settlement(self.raw, self.relative, decisions, b'{"lote_id":"one","lote_id":"two"}')

    def test_unknown_sidecar_does_not_unblock_lot(self):
        from e1_lote_prepare import past_state
        self.store.create(LOTES + "/2026-10-27/random.json", b"{}")
        _, pending, _ = past_state(self.store)
        self.assertTrue(pending)

    def test_sequence_paths(self):
        a, b = related_paths("2026-10-27/lote-02.json")
        self.assertEqual(a, "2026-10-27/decisoes-02.json")
        self.assertEqual(b, "2026-10-27/recibo-02.json")

    def write_settlement(self, action):
        decisions = self.response()
        choice = decisions["decisoes"][0]
        choice.update(acao=action, target_record_id="a" * 20 if action == "UPDATE" else None)
        raw = encode(decisions)
        from e2_gemini_decide import expected_record_id
        receipt = build_terminal_receipt(self.raw, self.relative, encode(self.response()),
                                         commit_journal=None, verified_receipt_raw=None)
        receipt.update(decisoes_sha256=hashlib.sha256(raw).hexdigest(),
                       index_verification="VERIFIED", master_before_sha256="b" * 64,
                       master_after_sha256="c" * 64, transaction_id="d" * 20,
                       commit_receipt_sha256="e" * 64,
                       records_created=int(action == "CREATE"),
                       records_updated=int(action == "UPDATE"))
        receipt["resultados"][0].update(
            acao=action, record_id=choice["target_record_id"] if action == "UPDATE"
            else expected_record_id(choice["item_id"]),
            before_sha256="f" * 64 if action == "UPDATE" else None,
            after_sha256="1" * 64)
        return raw, receipt

    def test_valid_write_identities_settle(self):
        for action in ("CREATE", "UPDATE"):
            with self.subTest(action=action):
                raw, receipt = self.write_settlement(action)
                self.assertTrue(verify_settlement(self.raw, self.relative, raw, encode(receipt))["settled"])

    def test_record_counts_must_match_decisions(self):
        raw, receipt = self.write_settlement("CREATE")
        self.assertEqual((receipt["records_created"], receipt["records_updated"],
                          receipt["records_unchanged"]), (1, 0, 0))
        receipt["records_created"] = 2
        with self.assertRaisesRegex(LotStateError, "record_counts_invalid"):
            verify_settlement(self.raw, self.relative, raw, encode(receipt))
        del receipt["records_created"]
        with self.assertRaisesRegex(LotStateError, "record_counts_invalid"):
            verify_settlement(self.raw, self.relative, raw, encode(receipt))

    def test_receipt_sealed_before_record_counts_still_settles(self):
        raw, receipt = self.write_settlement("UPDATE")
        for key in ("records_created", "records_updated", "records_unchanged"):
            del receipt[key]
        self.assertTrue(verify_settlement(self.raw, self.relative, raw, encode(receipt))["settled"])

    def test_wrong_write_record_identity_rejected(self):
        for action in ("CREATE", "UPDATE"):
            with self.subTest(action=action):
                raw, receipt = self.write_settlement(action)
                receipt["resultados"][0]["record_id"] = "9" * 20
                with self.assertRaisesRegex(LotStateError, "result_record_identity_invalid"):
                    verify_settlement(self.raw, self.relative, raw, encode(receipt))

    def test_missing_update_target_rejected(self):
        import json
        raw, receipt = self.write_settlement("UPDATE")
        decisions = json.loads(raw)
        decisions["decisoes"][0]["target_record_id"] = None
        raw = encode(decisions)
        receipt["decisoes_sha256"] = hashlib.sha256(raw).hexdigest()
        with self.assertRaisesRegex(LotStateError, "decision_update_target_invalid"):
            verify_settlement(self.raw, self.relative, raw, encode(receipt))

    def test_e1_does_not_skip_item_with_wrong_committed_record(self):
        from e1_lote_prepare import past_state
        raw, receipt = self.write_settlement("UPDATE")
        receipt["resultados"][0]["record_id"] = "9" * 20
        self.store.create(LOTES + "/" + self.decisions_rel, raw)
        self.store.create(LOTES + "/" + self.receipt_rel, encode(receipt))
        with self.assertRaisesRegex(PreparationError, "settlement_invalid"):
            past_state(self.store)

    def test_write_sidecar_has_no_concurrent_reexecution(self):
        from e1_lote_prepare import past_state
        _, receipt = self.create_sidecar()
        receipt["lote_sha256"] = "0" * 64
        (self.root / LOTES / self.receipt_rel).write_bytes(encode(receipt))
        with self.assertRaisesRegex(PreparationError, "settlement_invalid"):
            past_state(self.store)


if __name__ == "__main__":
    unittest.main()
