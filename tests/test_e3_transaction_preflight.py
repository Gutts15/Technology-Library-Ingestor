"""E3 synthetic-only preflight and in-memory transaction simulation tests."""
from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import candidate_stage_14_verification as stage14
import candidate_controlled_publish as publisher
import e3_transaction_preflight as e3
from candidate_curation_prepare import master_records
from candidate_canonical_index_rebuild import verify_index_state
from candidate_validator import parse_master_index
from e1_lote_prepare import LOTES, encode
from e2_gemini_decide import expected_record_id
from library_index_build import planned_indexes, validate_record


class E3PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = "2026-10-27/lote.json"
        self.canonical_path = "00_LIBRARY/02_WEB_DEVELOPMENT/UI_COMPONENTS/technology-react-bits.md"
        self.original = (
            "RECORD_ID: 0123456789abcdef0123\nTYPE: TECHNOLOGY\nSTATUS: TEST\n"
            "DOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\n"
            "TITLE: React Bits\n# React Bits\n\n## SUMMARY\n"
            "React Bits provides animated React components.\n"
        ).encode()
        self.write(self.canonical_path, self.original)
        validated = validate_record(self.canonical_path, self.original)
        for path, raw in planned_indexes([validated]).items():
            self.write(path, raw)
        self.initial_master = (self.root / "00_LIBRARY/MASTER_INDEX.md").read_bytes()
        pid, rev, sha = "a" * 20, "b" * 20, "c" * 64
        iid = hashlib.sha256(("e1|" + pid + "|" + rev + "|" + sha).encode()).hexdigest()[:20]
        self.item = {
            "item_id": iid, "package_id": pid, "revision_key": rev, "evidence_sha256": sha,
            "kind": "text", "evidence_assessment": {"state": "ELIGIBLE"},
            "evidence_compact": {"evidence": {"samples": ["Pixel Rig Tool enables rigging workflows for 2D sprites."]}},
            "matches": [],
        }
        self.lote = {"schema_version": 1, "lote_id": "2026-10-27-01",
                     "created_at_utc": "2026-10-27T11:00:00+00:00",
                     "created_date_brt": "2026-10-27", "status": "PRONTO",
                     "itens": [self.item], "items_sha256": hashlib.sha256(encode([self.item])).hexdigest()}
        self.lote_raw = encode(self.lote)
        self.write(LOTES + "/" + self.path, self.lote_raw)

    def write(self, path, raw):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return target

    def decision(self, action="HOLD", **kwargs):
        row = {"item_id": self.item["item_id"], "acao": action,
               "motivo": "MODEL_UNCERTAIN", "confianca": 0.6,
               "record_type": None, "route": None, "target_record_id": None,
               "record_markdown": None, "claims": []}
        row.update(kwargs)
        return row

    def decision_bytes(self, row):
        return encode({"schema_version": 1, "lote_id": self.lote["lote_id"],
                       "lote_sha256": hashlib.sha256(self.lote_raw).hexdigest(),
                       "model": "gemini-3.5-flash-lite", "decisoes": [row],
                       "canonical_write_performed": False})

    def create_row(self, title="Pixel Rig Tool"):
        markdown = ("RECORD_ID: " + expected_record_id(self.item["item_id"]) + "\n"
                    "TYPE: TECHNOLOGY\nSTATUS: TEST\nDOMAIN: 02_WEB_DEVELOPMENT\n"
                    "CATEGORY: UI_COMPONENTS\nTITLE: " + title + "\n# " + title +
                    "\n\n## SUMMARY\nPixel Rig Tool enables rigging workflows for 2D sprites.\n")
        return self.decision("CREATE", motivo=None, confianca=0.95,
                             record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                             record_markdown=markdown, claims=[{"text": "Supports rigging workflows",
                                                               "evidence_quote": "rigging workflows for 2D sprites"}])

    def test_no_write_decision_does_not_touch_canonical(self):
        result = e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(self.decision()))
        self.assertEqual(result["state"], "SIMULATED_NO_WRITES")
        self.assertEqual((self.root / self.canonical_path).read_bytes(), self.original)

    def test_create_runs_existing_transaction_engine_in_memory(self):
        before = set(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        result = e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(self.create_row()))
        self.assertEqual(result["state"], "SIMULATED_VERIFIED")
        self.assertTrue(result["indexes_verified"])
        self.assertEqual(result["writes_simulated"], 1)
        after = set(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(before, after)
        self.assertEqual((self.root / "00_LIBRARY/MASTER_INDEX.md").read_bytes(), self.initial_master)

    def test_indexes_link_to_validated_records_from_their_own_directory(self):
        raw = self.original.replace(b"TITLE: React Bits", b"TITLE: React [Bits] * Toolkit")
        record = validate_record(self.canonical_path, raw)
        source_path = "00_LIBRARY/SOURCES/source-example.md"
        source = validate_record(source_path, (
            b"RECORD_ID: 11111111111111111111\nTYPE: SOURCE\nSTATUS: REFERENCE\n"
            b"DOMAIN: SOURCES\nCATEGORY: EXAMPLES\nTITLE: Example\n"
        ))
        indexes = planned_indexes([record, source])
        master = indexes["00_LIBRARY/MASTER_INDEX.md"].decode()
        domain = indexes["00_LIBRARY/02_WEB_DEVELOPMENT/INDEX.md"].decode()
        label = r"React \[Bits\] \* Toolkit"
        self.assertIn(f"- [{label}](02_WEB_DEVELOPMENT/UI_COMPONENTS/technology-react-bits.md) [TEST]", master)
        self.assertIn(f"- [{label}](UI_COMPONENTS/technology-react-bits.md) [TEST]", domain)
        self.assertIn(b"- [Example](source-example.md) [REFERENCE]", indexes["00_LIBRARY/SOURCES/INDEX.md"])
        self.assertIn("GENERATED: TRUE\nRECORDS: 2\n", master)
        self.assertIn("## 02_WEB_DEVELOPMENT\n\n### UI_COMPONENTS\n", master)
        self.assertIn("## UI_COMPONENTS\n", domain)
        invalid = "\n- [Escape](../04_AI_AGENTS/TOOLS/technology-x.md) [TEST]\n"
        for parse in (parse_master_index, master_records):
            self.assertEqual([(r["title"], r["path"]) for r in parse(master + invalid)],
                             [(record["title"], self.canonical_path), ("Example", source_path)])

    def test_create_hash_covers_domain_link(self):
        plan, staged, _, _ = e3.compile_transaction(
            self.root, self.lote_raw, self.path, self.decision_bytes(self.create_row()))
        item = plan["items"][0]
        raw = staged[item["content_path"]]
        self.assertIn("## Links\n\n- [Índice do domínio](../INDEX.md)".encode(), raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), item["content_sha256"])

    def test_receipt_verifier_checks_relative_master_and_domain_links(self):
        record = validate_record(self.canonical_path, self.original)
        files = {self.canonical_path: self.original, **planned_indexes([record])}
        receipt = {"items": [{
            "target_path": self.canonical_path,
            "content_sha256": hashlib.sha256(self.original).hexdigest(),
            "record_id": record["record_id"],
            "action": "CREATE",
        }]}
        with patch.object(stage14, "remote_cat", side_effect=lambda _, path: files.get(path)):
            _, errors = stage14.verify_receipt_targets("fixture:", receipt)
            self.assertEqual(errors, [])
            local = "00_LIBRARY/02_WEB_DEVELOPMENT/INDEX.md"
            files[local] = files[local].replace(b"(UI_COMPONENTS/", b"(WRONG_CATEGORY/")
            _, errors = stage14.verify_receipt_targets("fixture:", receipt)
            self.assertEqual(errors, [f"domain_index_reference_missing:{self.canonical_path}"])

    def test_decision_hash_mismatch_fails(self):
        parsed = self.decision_bytes(self.decision()).decode().replace(
            hashlib.sha256(self.lote_raw).hexdigest(), "0" * 64)
        with self.assertRaisesRegex(e3.PreflightError, "decisions_binding_invalid"):
            e3.simulate(self.root, self.lote_raw, self.path, parsed.encode())

    def test_canonical_collision_blocks_create(self):
        self.item["evidence_compact"]["evidence"]["samples"] = ["React Bits provides animated React components."]
        self.lote["items_sha256"] = hashlib.sha256(encode(self.lote["itens"])).hexdigest()
        self.lote_raw = encode(self.lote)
        row = self.create_row(title="React Bits")
        row["claims"][0]["evidence_quote"] = "animated React components"
        with self.assertRaisesRegex(e3.PreflightError, "create_canonical_collision"):
            e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(row))

    def test_stale_canonical_index_blocks_any_simulation(self):
        self.write("00_LIBRARY/MASTER_INDEX.md", self.initial_master + b"\n# injected extra")
        with self.assertRaisesRegex(e3.PreflightError, "canonical_index_stale"):
            e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(self.decision()))

    def test_preflight_accepts_exact_legacy_and_rejects_drift(self):
        record = validate_record(self.canonical_path, self.original)
        legacy = planned_indexes([record], legacy=True)
        master = legacy[e3.INDEX_PATH]
        self.assertIn(f"- TECHNOLOGY - React Bits [TEST] (`{self.canonical_path}`)\n".encode(), master)
        self.assertEqual(parse_master_index(master.decode()), parse_master_index(self.initial_master.decode()))
        for path, raw in legacy.items():
            self.write(path, raw)
        decisions = self.decision_bytes(self.decision())
        self.assertEqual(e3.simulate(self.root, self.lote_raw, self.path, decisions)["state"],
                         "SIMULATED_NO_WRITES")
        for path, raw in legacy.items():
            with self.subTest(path=path):
                self.write(path, raw + b"\n")
                with self.assertRaisesRegex(e3.PreflightError, "canonical_index_stale"):
                    e3.simulate(self.root, self.lote_raw, self.path, decisions)
                self.write(path, raw)

    def test_transaction_engine_migrates_legacy_and_final_verifier_rejects_it(self):
        record = validate_record(self.canonical_path, self.original)
        source_path = "00_LIBRARY/SOURCES/source-example.md"
        source_raw = (b"RECORD_ID: 11111111111111111111\nTYPE: SOURCE\nSTATUS: REFERENCE\n"
                      b"DOMAIN: SOURCES\nCATEGORY: EXAMPLES\nTITLE: Example\n")
        source = validate_record(source_path, source_raw)
        self.write(source_path, source_raw)
        legacy = planned_indexes([record, source], legacy=True)
        for path, raw in legacy.items():
            self.write(path, raw)
        plan, staged, paths, _ = e3.compile_transaction(
            self.root, self.lote_raw, self.path, self.decision_bytes(self.create_row()))
        files = {self.canonical_path: self.original, source_path: source_raw, **legacy, **staged}
        source_index = "00_LIBRARY/SOURCES/INDEX.md"
        with patch.object(publisher, "remote_cat", side_effect=lambda _, path: files.get(path)):
            changed, errors = publisher.planned_index_changes("fixture:", plan, paths)
            self.assertEqual(errors, [])
            self.assertIn(source_index, changed)
            files[source_index] += b"\n"
            _, errors = publisher.planned_index_changes("fixture:", plan, paths)
            self.assertEqual(errors, [f"unexpected_index_change_scope:{source_index}"])
            files[source_index] = legacy[source_index]

        def write(path, raw):
            files[path] = raw
            return True

        _, errors = e3.execute_canonical_transaction(
            plan, canonical_record_paths_before=paths, read_bytes=files.get,
            write_record_bytes=write, write_index_bytes=write)
        self.assertEqual(errors, [])
        target = plan["items"][0]["target_path"]
        records = [validate_record(target, files[target]), record, source]
        expected = planned_indexes(records)
        self.assertEqual({path: files[path] for path in expected}, expected)
        final_legacy = planned_indexes(records, legacy=True)
        self.assertEqual(verify_index_state(expected, read_bytes=final_legacy.get),
                         [f"index_bytes_mismatch:{path}" for path in sorted(expected)])

    def test_hallucinated_quote_is_blocked(self):
        row = self.create_row()
        row["claims"][0]["evidence_quote"] = "This is not evidence"
        with self.assertRaisesRegex(e3.PreflightError, "decisions_invalid"):
            e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(row))

    def test_update_requires_preserved_original_content(self):
        self.item["evidence_compact"]["evidence"]["samples"] = ["React Bits provides animated React components. A standalone export workflow is now supported."]
        related_path = "00_LIBRARY/04_AI_AGENTS/TOOLS/technology-agent-tools.md"
        related_raw = self.original.replace(b"0123456789abcdef0123", b"11111111111111111111").replace(
            b"02_WEB_DEVELOPMENT", b"04_AI_AGENTS").replace(b"UI_COMPONENTS", b"TOOLS").replace(
            b"TITLE: React Bits", b"TITLE: Agent Tools")
        self.write(related_path, related_raw)
        for path, raw in planned_indexes([validate_record(self.canonical_path, self.original),
                                          validate_record(related_path, related_raw)]).items():
            self.write(path, raw)
        self.item["matches"] = [
            {"record_id": "0123456789abcdef0123", "title": "React Bits"},
            {"record_id": "11111111111111111111", "title": "Ignored match title"},
            {"record_id": "22222222222222222222", "title": "Unknown record"},
        ]
        self.lote["items_sha256"] = hashlib.sha256(encode(self.lote["itens"])).hexdigest()
        self.lote_raw = encode(self.lote)
        updated = self.original.decode() + "\n## EXTRA\nNew claims about React Bits.\n"
        row = self.decision("UPDATE", motivo=None, confianca=0.95,
                            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            target_record_id="0123456789abcdef0123",
                            record_markdown=updated,
                            claims=[{"text": "Standalone export workflow supported", "evidence_quote": "standalone export workflow"}])
        result = e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(row))
        self.assertEqual(result["writes_simulated"], 1)
        self.assertEqual((self.root / self.canonical_path).read_bytes(), self.original)
        row["record_markdown"] = updated.replace("React Bits provides animated React components. A standalone export workflow is now supported.", "Old facts removed.")
        plan, staged, _, _ = e3.compile_transaction(
            self.root, self.lote_raw, self.path, self.decision_bytes(row))
        merged = staged[plan["items"][0]["content_path"]].decode("utf-8")
        self.assertIn("TITLE: React Bits\nvalidado_por: ciclo (automática, ainda não conferida)\n# React Bits", merged)
        self.assertIn(self.original.decode().strip(), merged.replace("validado_por: ciclo (automática, ainda não conferida)\n", "", 1))
        self.assertIn("Standalone export workflow supported", merged)
        self.assertNotIn("Old facts removed", merged)
        self.assertIn("[Agent Tools](../../04_AI_AGENTS/TOOLS/technology-agent-tools.md)", merged)
        self.assertNotIn("](technology-react-bits.md)", merged)
        self.assertNotIn("Unknown record", merged)
        self.assertEqual((self.root / self.canonical_path).read_bytes(), self.original)

    def test_append_update_preserves_reference_status(self):
        base = self.original.replace(b"STATUS: TEST", b"STATUS: REFERENCE")
        self.write(self.canonical_path, base)
        from library_index_build import planned_indexes, validate_record
        for path, raw in planned_indexes(
                [validate_record(self.canonical_path, base)]).items():
            self.write(path, raw)
        self.item["evidence_compact"]["evidence"]["samples"] = [
            "React Bits provides animated React components. A standalone export workflow is now supported."
        ]
        self.item["matches"] = [{"record_id": "0123456789abcdef0123", "title": "React Bits"}]
        self.lote["items_sha256"] = hashlib.sha256(encode(self.lote["itens"])).hexdigest()
        self.lote_raw = encode(self.lote)
        proposal = base.decode().replace("STATUS: REFERENCE", "STATUS: TEST")
        row = self.decision(
            "UPDATE", motivo=None, confianca=0.95,
            record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
            target_record_id="0123456789abcdef0123",
            record_markdown=proposal,
            claims=[{"text": "Standalone export workflow supported", "evidence_quote": "standalone export workflow"}])
        plan, staged, _, _ = e3.compile_transaction(
            self.root, self.lote_raw, self.path, self.decision_bytes(row))
        merged = staged[plan["items"][0]["content_path"]]
        self.assertIn(b"STATUS: REFERENCE", merged)
        self.assertTrue(merged.replace(b"validado_por: ciclo (autom\xc3\xa1tica, ainda n\xc3\xa3o conferida)\n", b"", 1).startswith(base.rstrip(b"\n")))
        self.assertIn(b"Evidence excerpt", merged)
        self.assertEqual((self.root / self.canonical_path).read_bytes(), base)

    def test_create_is_marked_validated_by_cycle_even_if_model_claims_andre(self):
        row = self.create_row()
        row["record_markdown"] = row["record_markdown"].replace(
            "TITLE: Pixel Rig Tool\n", "TITLE: Pixel Rig Tool\nvalidado_por: Andr\u00e9\n")
        plan, staged, _, _ = e3.compile_transaction(
            self.root, self.lote_raw, self.path, self.decision_bytes(row))
        written = staged[plan["items"][0]["content_path"]].decode("utf-8")
        self.assertIn("TITLE: Pixel Rig Tool\nvalidado_por: ciclo (automática, ainda não conferida)\n# Pixel Rig Tool", written)
        self.assertNotIn("Andr\u00e9", written)
        self.assertEqual(plan["items"][0]["content_sha256"],
                         hashlib.sha256(written.encode("utf-8")).hexdigest())

    def test_mark_validated_by_cycle_keeps_andre_on_update(self):
        record = b"RECORD_ID: x\nTITLE: T\nvalidado_por: Andr\xc3\xa9\n\n# T\nvalidado_por: body\n"
        added = record.replace(b"\n\n# T", b"\n" + e3.ADDED_BY_CYCLE.encode() + b"\n\n# T")
        self.assertEqual(e3.mark_validated_by_cycle(record, keep_existing=True), added)
        self.assertEqual(e3.mark_validated_by_cycle(added, keep_existing=True), added)
        self.assertEqual(e3.mark_validated_by_cycle(record, keep_existing=False),
                         b"RECORD_ID: x\nTITLE: T\nvalidado_por: ciclo (autom\xc3\xa1tica, ainda n\xc3\xa3o conferida)\n\n# T\nvalidado_por: body\n")
        upper = b"RECORD_ID: x\nVALIDADO_POR: Andr\xc3\xa9\n\nbody\n"
        self.assertEqual(e3.mark_validated_by_cycle(upper, keep_existing=True),
                         upper.replace(b"\n\nbody", b"\n" + e3.ADDED_BY_CYCLE.encode() + b"\n\nbody"))

    def test_mark_validated_by_cycle_fills_missing_or_empty_value(self):
        self.assertEqual(e3.mark_validated_by_cycle(b"RECORD_ID: x\nTITLE: T\n\nbody\n", keep_existing=True),
                         b"RECORD_ID: x\nTITLE: T\nvalidado_por: ciclo (autom\xc3\xa1tica, ainda n\xc3\xa3o conferida)\n\nbody\n")
        self.assertEqual(e3.mark_validated_by_cycle(b"RECORD_ID: x\nvalidado_por:\n\nbody\n", keep_existing=True),
                         b"RECORD_ID: x\nvalidado_por: ciclo (autom\xc3\xa1tica, ainda n\xc3\xa3o conferida)\n\nbody\n")
        # A claim line in the body never counts as the header flag.
        body_only = b"RECORD_ID: x\n\n- validado_por: Andr\xc3\xa9\n"
        self.assertEqual(e3.mark_validated_by_cycle(body_only, keep_existing=True),
                         b"RECORD_ID: x\nvalidado_por: ciclo (autom\xc3\xa1tica, ainda n\xc3\xa3o conferida)\n\n- validado_por: Andr\xc3\xa9\n")

    def test_append_update_rejects_claim_with_markdown_injection(self):
        with self.assertRaisesRegex(e3.PreflightError, "update_claim_unsafe"):
            e3.append_verified_claims(
                self.original,
                [{"text": "Feature [click](https://unsafe.example)", "evidence_quote": "supported quote"}])

    def test_append_update_rejects_duplicate_claim_in_record(self):
        with self.assertRaisesRegex(e3.PreflightError, "update_claim_already_present"):
            e3.append_verified_claims(
                self.original,
                [{"text": "React Bits provides animated React components.",
                  "evidence_quote": "animated React components"}])

    def test_research_type_not_canonical(self):
        row = self.create_row()
        row["record_type"] = "RESEARCH"
        row["route"] = "RESEARCH/ARTICLES"
        row["record_markdown"] = row["record_markdown"].replace("TYPE: TECHNOLOGY", "TYPE: RESEARCH").replace(
            "DOMAIN: 02_WEB_DEVELOPMENT", "DOMAIN: RESEARCH").replace("CATEGORY: UI_COMPONENTS", "CATEGORY: ARTICLES")
        with self.assertRaisesRegex(e3.PreflightError, "unsupported_canonical_type"):
            e3.simulate(self.root, self.lote_raw, self.path, self.decision_bytes(row))


if __name__ == "__main__":
    unittest.main()
