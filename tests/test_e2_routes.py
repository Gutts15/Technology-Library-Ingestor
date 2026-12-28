"""A slip of the model in the name of a folder never opens a twin of that folder."""
from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import e2_gemini_decide as e2
from e1_lote_prepare import LOTES, encode

ROUTES = ["01_GAME_DEVELOPMENT/ANIMATION", "02_WEB_DEVELOPMENT/UI_COMPONENTS", "04_AI_AGENTS/MODELS",
          "04_AI_AGENTS/WORKFLOWS", "11_GAMING/2_TOOL", "SOURCES/AI_AGENTS"]


def fixed(route, record_type="TECHNOLOGY", routes=ROUTES):
    return e2.fix_route(route, record_type, routes)


class FolderNameTests(unittest.TestCase):
    def test_almost_the_name_of_an_existing_domain_is_that_domain(self):
        for slip in ("04_AI_AI_AGENTS", "04_AI_AGENST", "04_AI_AGENTSS", "04_AI_AI_AGENST", "04_AI_AI_AI_AI_AGENTS", "04_AI_AGENT", "05_AI_AGENTS", "04_AI_AGNETS",
                     "04_AI_GAENTS", "04_AI_AGEENTS", "04_AI_AGENTS_AI_AGENTS", "AI_AI_AGENTS"):
            with self.subTest(slip=slip):
                self.assertEqual(fixed(slip + "/WORKFLOWS"), "04_AI_AGENTS/WORKFLOWS")

    def test_almost_the_name_of_an_existing_category_is_that_category(self):
        for slip in ("WORKFLOW", "WORKFLOWS_WORKFLOWS", "WORKFLOW_WORKFLOWS_WORKFLOWS_WORKFLOWS"):
            with self.subTest(slip=slip):
                self.assertEqual(fixed("04_AI_AGENTS/" + slip), "04_AI_AGENTS/WORKFLOWS")
        self.assertEqual(fixed("04_AI_AI_AGENTS/MODEL"), "04_AI_AGENTS/MODELS")
        self.assertEqual(fixed("02_WEB_DEVELOPMENT/APIS", routes=["02_WEB_DEVELOPMENT/API"]), "02_WEB_DEVELOPMENT/API")

    def test_a_domain_without_its_number_is_found_even_beside_a_twin(self):
        routes = ["04_AI_AGENTS/MODELS", "04_AI_AI_AGENTS/WORKFLOWS"]
        self.assertEqual(fixed("AI_AGENTS/MODELS", routes=routes), "04_AI_AGENTS/MODELS")
        self.assertEqual(fixed("AI_AI_AGENTS/WORKFLOWS", routes=routes), "04_AI_AI_AGENTS/WORKFLOWS")

    def test_a_category_is_compared_only_inside_its_own_domain(self):
        self.assertEqual(fixed("02_WEB_DEVELOPMENT/WORKFLOW"), "02_WEB_DEVELOPMENT/WORKFLOW")

    def test_what_exists_stays_even_beside_a_twin(self):
        routes = [*ROUTES, "04_AI_AI_AGENTS/WORKFLOWS"]
        for route in routes[:-2] + routes[-1:]:
            with self.subTest(route=route):
                self.assertEqual(fixed(route, routes=routes), route)

    def test_a_different_subject_still_gets_its_own_folder(self):
        for route in ("12_MUSIC_PRODUCTION/MIXING", "05_AI_MODELS/VISION", "12_GAMES/CODE",
                      "03_DEVELOPMENT/TOOLS", "11_GAMING/3_TOOL", "01_GAME_DEVELOPMENT/3D_ANIMATION",
                      "02_WEB_DEVELOPMENT/UX_COMPONENTS", "04_AI_AGENTS/MODALS", "04_AI_AGENTS/IMAGE_TO_TEXT",
                      "11_GAMING/32_BIT", "11_GAMING/10800P", "02_WEB_DEVELOPMENT/LAYERS",
                      "02_WEB_DEVELOPMENT/CHARTS", "02_WEB_DEVELOPMENT/FORUMS", "02_WEB_DEVELOPMENT/PAINTER",
                      "02_WEB_DEVELOPMENT/WINDOWS_API", "01_GAME_DEVELOPMENT/UNREAL_ENGINE_5_5",
                      "02_WEB_DEVELOPMENT/HTTPS", "02_WEB_DEVELOPMENT/LDAPS", "02_WEB_DEVELOPMENT/POP3S",
                      "11_GAMING/TRIALS", "01_GAME_DEVELOPMENT/DESSERT", "02_WEB_DEVELOPMENT/CANVAS",
                      "02_WEB_DEVELOPMENT/TRACING", "02_WEB_DEVELOPMENT/TRACKINGS_AND_LOGS", "04_AI_AGENTS/TEXT_TO_IMAGE_TO_TEXT"):
            with self.subTest(route=route):
                self.assertEqual(fixed(route, routes=[
                    *ROUTES, "04_AI_AGENTS/TEXT_TO_IMAGE", "11_GAMING/16_BIT", "11_GAMING/1080P",
                    "02_WEB_DEVELOPMENT/PLAYERS", "02_WEB_DEVELOPMENT/CHATS", "02_WEB_DEVELOPMENT/FORMS",
                    "02_WEB_DEVELOPMENT/PAINTE", "02_WEB_DEVELOPMENT/HTTP", "02_WEB_DEVELOPMENT/LDAP", "02_WEB_DEVELOPMENT/POP3",
                    "11_GAMING/TRAILS", "01_GAME_DEVELOPMENT/DESERT",
                    "02_WEB_DEVELOPMENT/WINDOW_API", "01_GAME_DEVELOPMENT/UNREAL_ENGINE_5",
                    "02_WEB_DEVELOPMENT/CANVA", "02_WEB_DEVELOPMENT/TRACKING"]), route)

    def test_research_is_protected_too(self):
        self.assertEqual(fixed("RESEARCH/WORKFLOW", routes=["RESEARCH/WORKFLOWS"]), "RESEARCH/WORKFLOWS")

    def test_between_two_likely_folders_the_number_decides_and_else_nothing_is_guessed(self):
        routes = ["03_AI_AGENT/TOOLS", "04_AI_AGENTS/MODELS"]
        self.assertEqual(fixed("04_AI_AI_AGENTS/MODELS", routes=routes), "04_AI_AGENTS/MODELS")
        self.assertEqual(fixed("05_AI_AI_AGENTS/MODELS", routes=routes), "05_AI_AI_AGENTS/MODELS")

    def test_a_strange_route_never_stops_the_lot(self):
        for route in ("", "/", "_/_", "04_", "04_AI_AI_AGENTS", "04_/X", "A" * 30000 + "/" + "AB_" * 30000):
            with self.subTest(route=route[:20]):
                fixed(route, routes=[*ROUTES, "04_AI_AGENTS", "04_AI_AGENTS/X/Y"])
        long = "04_AI_AGENTS/" + "AB_" * 30000 + "C"
        self.assertEqual(fixed("04_AI_AGENTS/WORKFLOW", routes=[*ROUTES, long]), "04_AI_AGENTS/WORKFLOWS")

    def test_an_empty_library_takes_any_name(self):
        self.assertEqual(fixed("04_AI_AI_AGENTS/WORKFLOWS", routes=[]), "04_AI_AI_AGENTS/WORKFLOWS")

    def test_sources_go_on_as_before(self):
        self.assertEqual(fixed("SOURCES/AI_AGENT", "SOURCE"), "SOURCES/AI_AGENT")
        # A note that is no source is never led into SOURCES by a similar name.
        self.assertEqual(fixed("12_SOURCE/X"), "12_SOURCE/X")


class TwoNotesOfOneLotTests(unittest.TestCase):
    def test_the_second_note_uses_the_folder_the_first_one_opens(self):
        with tempfile.TemporaryDirectory() as temp:
            store = e2.DecisionStore(Path(temp))
            items = []
            for n in "12":
                pid, rev, sha = "0" * 19 + n, "0" * 19 + "3", n * 64
                items.append({
                    "item_id": hashlib.sha256(f"e1|{pid}|{rev}|{sha}".encode()).hexdigest()[:20],
                    "package_id": pid, "revision_key": rev, "evidence_sha256": sha, "kind": "text",
                    "evidence_assessment": {"state": "ELIGIBLE"}, "matches": [],
                    "evidence_compact": {"evidence": {"samples": ["um resumo de teste"]}}})
            store.create(LOTES + "/2026-10-27/lote.json", encode({
                "schema_version": 1, "lote_id": "2026-10-27-01", "created_at_utc": "2026-10-27T10:00:00+00:00",
                "created_date_brt": "2026-10-27", "status": "PRONTO", "itens": items,
                "items_sha256": hashlib.sha256(encode(items)).hexdigest()}))
            names = iter(("05_DATA_SCIENCE/CHARTS", "05_DATA_DATA_SCIENCE/CHART"))

            def ask(item, *_, **__):
                return {"decisoes": [{
                    "item_id": item["item_id"], "acao": "CREATE", "motivo": None, "confianca": 0.9,
                    "record_type": "PATTERN", "route": next(names), "target_record_id": None,
                    "record_markdown": "TITLE: Resumo\n# Resumo\n\n## SUMMARY\nUm resumo de teste.\n",
                    "claims": [{"text": "Fato", "evidence_quote": "um resumo de teste"}]}]}

            with patch.object(e2, "MIN_CALL_GAP_SECONDS", 0), patch.object(e2, "ask_gemini", side_effect=ask):
                self.assertEqual(e2.decide(store, api_key="k", apply=True), (2, 1))
            rows = e2.strict_json(store.read(LOTES + "/2026-10-27/decisoes.json"))["decisoes"]
            self.assertEqual([r["route"] for r in rows], ["05_DATA_SCIENCE/CHARTS"] * 2)
            self.assertIn("DOMAIN: 05_DATA_SCIENCE\nCATEGORY: CHARTS\n", rows[1]["record_markdown"])


if __name__ == "__main__":
    unittest.main()
