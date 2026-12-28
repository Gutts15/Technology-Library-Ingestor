"""The reviewer's decisions about notes: checked, or corrected with new text."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import e123_cloud_cycle as cycle  # noqa: E402
import note_review  # noqa: E402
import note_state  # noqa: E402
import project_references  # noqa: E402
from e2_gemini_decide import CUT_NOTICE, NOTICE  # noqa: E402
from test_drop_here_flow import FlowCase, decision  # noqa: E402
from test_e123_cloud_cycle import PRIOR  # noqa: E402

PRIOR_ID = "0123456789abcdef0123"
NEW = "# Prior Tool\n\n## SUMMARY\nTexto novo, com `npx prior@latest`.\n\n## HOW TO USE\n1. Passo um.\n2. Passo dois.\n"


class NoteReviewTests(FlowCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.drive.base / PRIOR
        self.day = date(2026, 12, 27)

    def decide_note(self, name="a", choice="CONFERIDA", text=None, note_id=PRIOR_ID, seen=None, **more):
        self.drive.write(f"{note_review.DECISIONS}/{name}.json", json.dumps({
            "schema_version": 1, "nota_id": note_id, "nota_modificada": seen or self.path.name,
            "decisao": choice, "texto": text, "motivo": name, **more}).encode())

    def cycle(self) -> dict:
        self.day += timedelta(days=1)
        r = self.run_cycle(self.day.isoformat())
        return {k[6:]: v for k, v in r.items() if k.startswith("notes_") and v}

    def text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def states(self) -> list[str]:
        return sorted(json.loads(p.read_bytes())["state"]
                      for p in (self.drive.base / note_review.RECEIPTS).glob("*.json"))

    def test_checked_note_changes_only_its_state(self) -> None:
        before = self.text()
        self.decide_note()
        self.assertEqual(self.cycle(), {"checked": 1})
        line = "validado_por: Claude (conferida com o original em 2026-12-28)\n"
        self.assertEqual(self.text().replace(line, ""), before)
        master = (self.drive.base / note_state.MASTER).read_text(encoding="utf-8")
        self.assertIn(") [REFERENCE] - conferida pelo Claude\n", master)
        self.assertEqual((self.cycle(), self.states()), ({}, ["DONE"]))  # once

    def test_corrected_text_is_stored_as_it_came_and_the_old_version_kept(self) -> None:
        old = self.path.read_bytes().replace(b"TITLE: Prior Tool\n", "TITLE: Prior Tool\nvalidado_por: André\nacrescimo: x\n".encode())
        old += b"\n## EVIDENCE ADDITIONS\n- Fato\n- Origem: SOURCE_FILE_ID: abc\n\n## Links\n\n- [I](../INDEX.md)\n"
        self.path.write_bytes(old)
        self.decide_note(choice="CORRIGIR", text=NEW)
        with patch.object(cycle.project_references.e2, "post_gemini", side_effect=AssertionError("model called")):
            self.assertEqual(self.cycle(), {"corrected": 1})
        text = self.text()
        self.assertIn(NEW.split("\n", 1)[1].strip(), text)
        self.assertIn("# Prior Tool\n\n" + NOTICE, text)
        self.assertTrue(text.startswith("RECORD_ID: " + PRIOR_ID))
        self.assertIn("- Origem: SOURCE_FILE_ID: abc", text)
        self.assertIn("## Links\n\n- [I](../INDEX.md)", text)
        self.assertNotIn("retains existing knowledge", text)
        self.assertEqual(note_state.note_state(text), note_state.CHECKED)
        kept, = (self.drive.base / note_review.VERSIONS / PRIOR_ID).iterdir()
        self.assertEqual(kept.read_bytes(), old)

    def test_what_does_not_fit_changes_nothing(self) -> None:
        before = self.path.read_bytes()
        self.decide_note("other-title", "CORRIGIR", NEW.replace("# Prior Tool", "# Outra coisa"))
        self.assertEqual(self.cycle(), {"invalid": 1})
        self.decide_note("header", "CORRIGIR", NEW + "TITLE: Outra\nDOMAIN: 99_X\n")
        self.assertEqual(self.cycle(), {"invalid": 1})
        self.decide_note("no-text", "CORRIGIR")
        self.assertEqual(self.cycle(), {"invalid": 1})
        self.decide_note("text-too", "CONFERIDA", NEW)
        self.assertEqual(self.cycle(), {"invalid": 1})
        for odd in ({"decisao": []}, {"motivo": "\ud800"}):
            row = {"schema_version": 1, "nota_id": PRIOR_ID, "nota_modificada": self.path.name,
                   "decisao": "CONFERIDA", "texto": None, "motivo": "", **odd}
            self.drive.write(f"{note_review.DECISIONS}/odd.json", json.dumps(row).encode())
            self.assertEqual(self.cycle(), {"invalid": 1})
        self.decide_note("extra", autor="eu")
        self.assertEqual(self.cycle(), {"invalid": 1})
        self.decide_note("late", seen="2026-01-01T00:00:00Z")
        self.assertEqual(self.cycle(), {"stale": 1})
        self.decide_note("nobody", note_id="f" * 20)
        self.assertEqual(self.cycle(), {"missing": 1})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse((self.drive.base / note_review.VERSIONS).exists())

    def test_newest_decision_wins_and_unread_ones_stop_all(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW)
        self.decide_note("b")
        real = self.drive.read
        with patch.object(self.drive, "read", side_effect=lambda rel: None if rel.endswith("/a.json") else real(rel)):
            self.assertEqual((self.cycle(), self.states()), ({"unread": 1}, []))
        self.assertEqual(self.cycle(), {"checked": 1, "superseded": 1})
        self.assertIn("retains existing knowledge", self.text())

    def test_decision_that_was_not_fetched_never_lets_an_older_one_act(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW)
        self.decide_note("b")
        real = self.drive.list_texts
        lost = lambda *a: [r if r["path"] == "a.json" else {**r, "sha256": None, "unread": True} for r in real(*a)]
        with patch.object(self.drive, "list_texts", lost):
            self.assertEqual((self.cycle(), self.states()), ({"unread": 1}, []))

    def test_two_decisions_under_one_name_hold_the_older_ones(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW)
        self.decide_note("b")
        real = self.drive.list_texts
        twins = lambda *a: [t for r in real(*a) for t in ([r] if r["path"] != "b.json" else [{**r, "sha256": None}] * 2)]
        with patch.object(self.drive, "list_texts", twins):
            self.assertEqual((self.cycle(), self.states()), ({"unread": 2}, []))

    def test_decision_waits_when_the_note_was_not_read(self) -> None:
        self.decide_note()
        real = self.drive.list_texts
        silent = lambda folder, limit: [
            {**r, "sha256": None, "unread": True} if folder == note_state.LIBRARY else r for r in real(folder, limit)]
        with patch.object(self.drive, "list_texts", silent):
            self.assertEqual((self.cycle(), self.states()), ({"unconfirmed": 1}, []))
        self.assertEqual(self.cycle(), {"checked": 1})

    def test_two_decisions_under_one_name_hold_their_own_note_only(self) -> None:
        for note_id, expected in ((PRIOR_ID, {"unread": 2}), ("f" * 20, {"unread": 2, "corrected": 1})):
            self.setUp()
            self.decide_note("a", "CORRIGIR", NEW)
            twin = f"2026-12-28_{note_id}"
            self.decide_note(twin)
            real = self.drive.list_texts
            twins = lambda *a: [t for r in real(*a) for t in (
                [r] if r["path"] != twin + ".json" else [{**r, "sha256": None}] * 2)]
            with patch.object(self.drive, "list_texts", twins):
                self.assertEqual(self.cycle(), expected)

    def test_newest_decision_read_back_empty_never_lets_an_older_one_act(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW)
        self.decide_note("b")
        real = self.drive.read
        with patch.object(self.drive, "read", side_effect=lambda rel: b"" if rel.endswith("/b.json") else real(rel)):
            self.assertEqual((self.cycle(), self.states()), ({"unread": 1}, []))

    def test_edit_made_during_the_cycle_is_never_written_over(self) -> None:
        self.decide_note(choice="CORRIGIR", text=NEW)
        real = self.drive.read
        with patch.object(self.drive, "read", side_effect=lambda rel: b"edited" if rel == PRIOR else real(rel)):
            self.assertEqual((self.cycle(), self.states()), ({"stale": 1}, ["STALE"]))
        self.assertIn("retains existing knowledge", self.text())

    def test_sections_written_by_code_cannot_be_replaced(self) -> None:
        old = "# T\n\nx\n\n## ORIGEM\n\n- a.jpg\n\n## TEXTO LIDO\n\n- Livro\n"
        text = note_review.with_kept(old, "# T\n\ny\n\n## ORIGEM\n\n- outro.jpg\n\n## MAIS\n\nz\n",
                                     ("## TEXTO LIDO", "## ORIGEM"))
        self.assertNotIn("outro.jpg", text)
        for kept in ("- a.jpg", "- Livro", "## MAIS\n\nz", "\ny\n"):
            self.assertIn(kept, text)

    def test_newer_decision_replaces_one_that_wrote_nothing(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW)
        real = self.drive.write
        with patch.object(self.drive, "write", side_effect=lambda rel, raw: rel != PRIOR and real(rel, raw)):
            with self.assertRaises(SystemExit):
                self.cycle()
        self.decide_note("b", "CORRIGIR", NEW.replace("Texto novo", "Texto mais novo"))
        self.assertEqual((self.cycle(), self.states()), ({"corrected": 1, "superseded": 1}, ["DONE", "SUPERSEDED"]))
        self.assertIn("Texto mais novo", self.text())

    def test_older_decision_never_replaces_a_started_newer_one(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW.replace("Texto novo", "Texto velho"))
        self.decide_note("b", "CORRIGIR", NEW)
        real = self.drive.write
        with patch.object(self.drive, "write", side_effect=lambda rel, raw: rel != PRIOR and real(rel, raw)):
            with self.assertRaises(SystemExit):
                self.cycle()
        self.assertEqual((self.cycle(), self.states()), ({"corrected": 1, "superseded": 1}, ["DONE", "SUPERSEDED"]))
        self.assertIn("Texto novo", self.text())

    def test_check_never_turns_an_addition_into_a_validation_by_andre(self) -> None:
        self.path.write_bytes(self.path.read_bytes().replace(
            b"TITLE: Prior Tool\n", "TITLE: Prior Tool\nvalidado_por: André\nacrescimo: automático\n".encode()))
        self.decide_note()
        self.assertEqual(self.cycle(), {"checked": 1})
        self.assertEqual(note_state.note_state(self.text()), note_state.VALIDATED + note_state.ADDED_CHECKED)
        master = self.drive.base / note_state.MASTER
        self.assertIn("- validada por André, com acréscimo conferido pelo Claude\n", master.read_text(encoding="utf-8"))
        self.path.write_bytes(self.path.read_bytes() + b"\nOutra linha.\n")
        self.cycle()
        self.assertIn(") [REFERENCE] - automática\n", master.read_text(encoding="utf-8"))

    def test_note_changed_by_hand_is_not_called_checked_any_more(self) -> None:
        self.decide_note()
        self.cycle()
        master = self.drive.base / note_state.MASTER
        self.assertIn("- conferida pelo Claude\n", master.read_text(encoding="utf-8"))
        checked = self.path.read_bytes()
        self.path.write_bytes(checked + b"\nMinha linha.\n")
        for _ in range(2):  # also when the changed text is all the cycle has seen
            self.cycle()
            self.assertIn("- automática\n", master.read_text(encoding="utf-8"))
        self.path.write_bytes(checked)
        self.cycle()
        self.assertIn("- conferida pelo Claude\n", master.read_text(encoding="utf-8"))

    def test_addition_of_the_cycle_keeps_the_check_only_over_a_checked_text(self) -> None:
        for edit, shown in ((b"", "- conferida pelo Claude, com acréscimo automático\n"),
                            (b"\nMinha linha.\n", "- automática\n")):
            self.setUp()
            self.decide_note()
            self.cycle()
            self.path.write_bytes(self.path.read_bytes() + edit)
            (self.drop / "a.txt").write_text("A ferramenta anterior exporta tudo em PDF e guarda o que existe.\n")
            self.decide = lambda item: decision(
                item, "UPDATE", record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                target_record_id=PRIOR_ID, record_markdown="TITLE: Prior Tool",
                claims=[{"text": "Exporta tudo em PDF", "evidence_quote": "ferramenta anterior exporta tudo em PDF"}])
            self.cycle()
            self.assertIn("Exporta tudo em PDF", self.text())
            self.assertIn(shown, (self.drive.base / note_state.MASTER).read_text(encoding="utf-8"))

    def sign(self, line: str | None) -> None:
        kept = [x for x in self.text().split("\n") if not x.startswith("validado_por:")]
        if line:
            kept.insert(1, "validado_por: " + line)
        self.path.write_bytes("\n".join(kept).encode())

    def shown(self) -> str:
        master = (self.drive.base / note_state.MASTER).read_text(encoding="utf-8")
        line, = [x for x in master.split("\n") if ") [REFERENCE] - " in x]
        return line.partition(") [REFERENCE] - ")[2]

    def test_validated_note_that_changes_is_automatic_until_andre_signs_again(self) -> None:
        self.sign("André")
        self.cycle()
        self.assertEqual(self.shown(), note_state.VALIDATED)
        signed = self.path.read_bytes()
        self.path.write_bytes(signed + b"\nOutra linha.\n")
        for _ in range(2):
            self.cycle()
            self.assertEqual(self.shown(), note_state.AUTOMATIC)
        self.path.write_bytes(signed)  # the text he validated came back
        self.cycle()
        self.assertEqual(self.shown(), note_state.VALIDATED)
        self.path.write_bytes(signed + b"\nOutra linha.\n")
        self.sign("André (2027-01-05)")
        self.cycle()
        self.assertEqual(self.shown(), note_state.VALIDATED)
        self.path.write_bytes(self.path.read_bytes() + b"\nMais uma.\n")
        self.cycle()
        self.assertEqual(self.shown(), note_state.AUTOMATIC)
        for line, shown in ((None, note_state.AUTOMATIC), ("André (2027-01-05)", note_state.VALIDATED)):
            self.sign(line)  # taken off, seen by a cycle, and written again
            self.cycle()
            self.assertEqual(self.shown(), shown)

    def test_check_of_a_changed_note_is_not_said_as_the_word_of_andre(self) -> None:
        self.sign("André")
        self.cycle()
        self.path.write_bytes(self.path.read_bytes() + b"\nOutra linha.\n")
        self.decide_note()
        self.assertEqual(self.cycle(), {"checked": 1})
        self.assertEqual((self.shown(), note_state.note_state(self.text())), (note_state.CHECKED, note_state.CHECKED))
        self.assertIn("Outra linha.", self.text())

    def test_work_of_the_cycle_keeps_the_validation(self) -> None:
        self.sign("André")
        self.cycle()
        (self.drop / "a.txt").write_text("A ferramenta anterior exporta tudo em PDF e guarda o que existe.\n")
        self.decide = lambda item: decision(
            item, "UPDATE", record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
            target_record_id=PRIOR_ID, record_markdown="TITLE: Prior Tool",
            claims=[{"text": "Exporta tudo em PDF", "evidence_quote": "ferramenta anterior exporta tudo em PDF"}])
        self.cycle()
        self.assertEqual(self.shown(), note_state.VALIDATED + note_state.ADDED)
        self.decide_note()
        self.assertEqual(self.cycle(), {"checked": 1})
        self.assertEqual(self.shown(), note_state.VALIDATED + note_state.ADDED_CHECKED)
        self.path.write_bytes(self.path.read_bytes() + b"\nOutra linha.\n")
        self.cycle()
        self.assertEqual(self.shown(), note_state.AUTOMATIC)

    def test_notice_of_a_cut_reading_stays(self) -> None:
        old = "# T\n\n" + NOTICE + "\n>\n> " + CUT_NOTICE + "\n\nx\n"
        for body in ("# T\n\ny\n", "# T\n\n" + NOTICE + "\n\ny\n"):
            self.assertEqual(note_review.with_kept(old, body, ()).count(CUT_NOTICE), 1)

    def test_started_ones_never_take_the_place_of_new_ones(self) -> None:
        self.decide_note("a", "CORRIGIR", NEW)
        real = self.drive.write
        with patch.object(self.drive, "write", side_effect=lambda rel, raw: rel != PRIOR and real(rel, raw)):
            with self.assertRaises(SystemExit):
                self.cycle()
        self.decide_note("nobody", note_id="f" * 20)
        with patch.object(note_review, "MAX_DECISIONS", 1):
            self.assertEqual(self.cycle(), {"corrected": 1, "missing": 1})

    def test_index_tells_the_correction_even_if_the_cycle_fails_later(self) -> None:
        self.path.write_bytes(self.path.read_bytes().replace(
            b"TITLE: Prior Tool\n", "TITLE: Prior Tool\nvalidado_por: André\n".encode()))
        self.cycle()
        master = self.drive.base / note_state.MASTER
        self.assertIn("- validada por André\n", master.read_text(encoding="utf-8"))
        self.decide_note(choice="CORRIGIR", text=NEW)
        with patch("e2_gemini_decide.decide", side_effect=RuntimeError("model down")):
            with self.assertRaises(RuntimeError):
                self.cycle()
        self.assertIn("- conferida pelo Claude\n", master.read_text(encoding="utf-8"))
        self.assertEqual(self.cycle(), {})

    def validated_in_index(self) -> Path:
        self.path.write_bytes(self.path.read_bytes().replace(
            b"TITLE: Prior Tool\n", "TITLE: Prior Tool\nvalidado_por: André\n".encode()))
        self.cycle()
        master = self.drive.base / note_state.MASTER
        self.assertIn("- validada por André\n", master.read_text(encoding="utf-8"))
        self.decide_note(choice="CORRIGIR", text=NEW)
        return master

    def test_word_taken_back_during_the_cycle_never_returns_to_the_index(self) -> None:
        self.validated_in_index()
        master, real = self.drive.base / note_state.MASTER, self.drive.pull

        def pull(root):  # André takes his word back right after the cycle read the library
            real(root)
            self.path.write_bytes(self.path.read_bytes().replace("validado_por: André\n".encode(), b""))
        with patch.object(self.drive, "pull", pull):
            self.assertEqual(self.cycle(), {"stale": 1})
        self.assertNotIn("validada por André", master.read_text(encoding="utf-8"))
        self.assertIn("- automática\n", master.read_text(encoding="utf-8"))

    def test_note_waits_while_the_index_cannot_drop_the_word_of_andre(self) -> None:
        master, before = self.validated_in_index(), self.text()
        with patch.object(note_state, "publish", side_effect=cycle.CycleError("silent")):
            self.assertEqual((self.cycle(), self.states()), ({"unconfirmed": 1}, []))
        self.assertEqual(self.text(), before)
        self.assertEqual(self.cycle(), {"corrected": 1})
        self.assertIn("- conferida pelo Claude\n", master.read_text(encoding="utf-8"))

    def test_index_never_gives_the_word_of_andre_to_a_new_text(self) -> None:
        master, real = self.validated_in_index(), note_state.publish

        def only_before(root, remote, shipper, lowered=()):
            if not lowered:  # Drive stops answering right after the correction
                raise cycle.CycleError("silent")
            return real(root, remote, shipper, lowered)
        with patch.object(note_state, "publish", only_before):
            self.assertEqual(self.cycle(), {"corrected": 1})
        self.assertNotIn("validada por André", master.read_text(encoding="utf-8"))
        self.cycle()
        self.assertIn("- conferida pelo Claude\n", master.read_text(encoding="utf-8"))

    def test_interrupted_write_is_finished(self) -> None:
        self.decide_note(choice="CORRIGIR", text=NEW)
        real = self.drive.write
        with patch.object(self.drive, "write", side_effect=lambda rel, raw: rel != PRIOR and real(rel, raw)):
            with self.assertRaises(SystemExit):
                self.cycle()
        self.assertEqual(self.states(), ["PLANNED"])
        self.assertEqual((self.cycle(), self.states()), ({"corrected": 1}, ["DONE"]))
        self.assertIn("em 2026-12-28)", self.text())

    def test_times_of_drive_match_exactly(self) -> None:
        self.assertTrue(note_review.same_time("2026-12-28T03:38:01.717Z", "2026-12-28T03:38:01.717+00:00"))
        self.assertFalse(note_review.same_time("2026-12-28T03:38:01Z", "2026-12-28T03:38:01.717Z"))
        self.assertFalse(note_review.same_time("2026-12-28T03:38:01Z", "2026-12-28T03:39:01Z"))
        self.assertFalse(note_review.same_time("2026-12-28T03:38:01.100Z", "2026-12-28T03:38:01.900Z"))
        self.assertFalse(note_review.same_time("ontem", "2026-12-28T03:39:01Z"))


class ProjectNoteReviewTests(NoteReviewTests):
    """The same for a note kept in a project folder: file and receipt go together."""

    ITEM, FOLDER = "a" * 20, "folder-of-a-game-0000001"
    OLD = "# Alfa\n\nTexto.\n\n## ORIGEM\n\n- a.jpg\n- Nota criada pelo ciclo da Technology Library. Ainda não validada por André.\n"
    for _name in [n for n in dir(NoteReviewTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self) -> None:
        super().setUp()
        self.file = self.drive.base.parent / "projects" / self.FOLDER / "Referências/Alfa.md"
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(self.OLD.encode())
        self.row(self.OLD)

    def row(self, text: str) -> None:
        self.drive.write(f"{project_references.RECEIPTS}/{self.ITEM}.json", json.dumps({
            "schema_version": 1, "item_id": self.ITEM, "key": "P01", "folder_id": self.FOLDER,
            "path": "Referências/Alfa.md", "text": text, "state": "DONE"}).encode())

    def ask(self, name="a", choice="CORRIGIR", text="# Alfa\n\nTexto novo e completo, com o endereço certo.\n"):
        self.decide_note(name, choice, text, self.ITEM, "Alfa.md")

    def test_project_note_is_corrected_with_its_receipt(self) -> None:
        self.ask()
        self.assertEqual(self.cycle(), {"corrected": 1})
        text = self.file.read_text(encoding="utf-8")
        self.assertIn("Texto novo e completo", text)
        self.assertIn("## ORIGEM\n\n- a.jpg\n", text)
        self.assertIn("Estado: conferida pelo Claude, em 2026-12-28.", text)
        self.assertNotIn("Ainda não validada", text)
        self.assertTrue(project_references.proven(self.drive.base, self.drive, self.ITEM))
        self.assertIn("`Referências/Alfa.md` - conferida pelo Claude\n",
                      (self.drive.base / note_state.MASTER).read_text(encoding="utf-8"))
        self.assertEqual(self.cycle(), {})

    def test_index_never_gives_the_word_of_andre_to_a_new_project_text(self) -> None:
        path = self.drive.base / project_references.RECEIPTS / f"{self.ITEM}.json"
        path.write_bytes(json.dumps({**json.loads(path.read_bytes()), "validado_por": "André"}).encode())
        self.cycle()
        master, real = self.drive.base / note_state.MASTER, note_state.publish
        self.assertIn("`Referências/Alfa.md` - validada por André\n", master.read_text(encoding="utf-8"))
        self.ask()

        def only_before(root, remote, shipper, lowered=()):
            if not lowered:
                raise cycle.CycleError("silent")
            return real(root, remote, shipper, lowered)
        with patch.object(note_state, "publish", only_before):
            self.assertEqual(self.cycle(), {"corrected": 1})
        self.assertNotIn("validada por André", master.read_text(encoding="utf-8"))

    def test_project_note_checked(self) -> None:
        self.ask(choice="CONFERIDA", text=None)
        self.assertEqual(self.cycle(), {"checked": 1})
        self.assertIn("Texto.\n", self.file.read_text(encoding="utf-8"))

    def test_note_saved_with_windows_line_breaks_keeps_its_sections(self) -> None:
        old = (self.file.read_text(encoding="utf-8").rstrip("\n") + "\n\n## TEXTO LIDO\n\nlido\n").replace("\n", "\r\n")
        self.file.write_bytes(old.encode())
        self.ask()
        self.assertEqual(self.cycle(), {"corrected": 1})
        new = self.file.read_bytes().decode()
        self.assertIn("## TEXTO LIDO\n\nlido\n", new)
        self.assertEqual((new.count("## ORIGEM"), "\r" in new), (old.count("## ORIGEM"), False))

    def test_check_never_replaces_the_word_of_andre_on_a_project_note(self) -> None:
        path = self.drive.base / project_references.RECEIPTS / f"{self.ITEM}.json"
        path.write_bytes(json.dumps({**json.loads(path.read_bytes()), "validado_por": "André"}).encode())
        self.ask(choice="CONFERIDA", text=None)
        self.assertEqual((self.cycle(), self.states()), ({"checked": 1}, ["DONE"]))
        self.assertEqual(self.file.read_bytes(), self.OLD.encode())
        self.assertIn("`Referências/Alfa.md` - validada por André\n",
                      (self.drive.base / note_state.MASTER).read_text(encoding="utf-8"))
        self.assertEqual(self.cycle(), {})

    def test_version_changed_by_hand_can_be_checked_again(self) -> None:
        self.ask(choice="CONFERIDA", text=None)
        self.cycle()
        edited = self.file.read_text(encoding="utf-8").replace("Texto.", "Texto do dono.")
        self.file.write_bytes(edited.encode())
        self.cycle()
        master = self.drive.base / note_state.MASTER
        self.assertIn("`Referências/Alfa.md` - automática\n", master.read_text(encoding="utf-8"))
        self.ask("b", "CONFERIDA", None)
        self.assertEqual(self.cycle(), {"checked": 1})
        self.assertIn("Texto do dono.", self.file.read_text(encoding="utf-8"))
        self.assertIn("`Referências/Alfa.md` - conferida pelo Claude\n", master.read_text(encoding="utf-8"))
        self.assertTrue(project_references.proven(self.drive.base, self.drive, self.ITEM))

    def test_file_changed_after_the_reviewer_read_it_is_never_written_over(self) -> None:
        self.file.write_text("mexido pelo dono", encoding="utf-8")
        self.decide_note("a", "CORRIGIR", "# Alfa\n\nTexto novo e completo, com o endereço certo.\n", self.ITEM,
                         "2026-01-01T00:00:00Z")
        self.assertEqual((self.cycle(), self.file.read_text(encoding="utf-8")), ({"stale": 1}, "mexido pelo dono"))

    def test_other_title_is_refused(self) -> None:
        self.ask(text="# Beta\n\nTexto de outra nota, que não é esta aqui.\n")
        self.assertEqual((self.cycle(), self.file.read_bytes()), ({"invalid": 1}, self.OLD.encode()))

    def test_newer_decision_waits_and_hand_edit_ends_a_started_one(self) -> None:
        self.ask()
        with patch.object(self.drive, "project_replace"):
            self.cycle()
        self.decide_note("b", "CONFERIDA", None, self.ITEM, "2026-01-01T00:00:00Z")
        with patch.object(self.drive, "project_replace"):
            self.assertEqual((self.cycle(), self.states()), ({"unconfirmed": 1}, ["PLANNED"]))
        self.file.write_text("mexido pelo dono", encoding="utf-8")
        self.assertEqual((self.cycle(), self.states()), ({"stale": 1, "superseded": 1}, ["STALE", "SUPERSEDED"]))
        self.assertEqual(self.file.read_text(encoding="utf-8"), "mexido pelo dono")
        row = json.loads((self.drive.base / project_references.RECEIPTS / f"{self.ITEM}.json").read_bytes())
        self.assertEqual((row["state"], row["text"], "previous" in row), ("DONE", self.OLD, False))
        self.assertEqual(self.cycle(), {})

    def test_hand_edit_at_the_last_moment_is_not_a_correction(self) -> None:
        self.ask()
        real = self.drive.project_modified

        def edited(folder, path):
            when = real(folder, path)
            self.file.write_text("mexido pelo dono", encoding="utf-8")
            return when

        with patch.object(self.drive, "project_modified", side_effect=edited):
            self.assertEqual((self.cycle(), self.states()), ({"stale": 1}, ["STALE"]))
        self.assertEqual(self.file.read_text(encoding="utf-8"), "mexido pelo dono")

    def test_silent_folder_waits_and_failed_write_is_finished(self) -> None:
        self.ask()
        with patch.object(self.drive, "project_modified", return_value=None):
            self.assertEqual((self.cycle(), self.states()), ({"unconfirmed": 1}, []))
        with patch.object(self.drive, "project_replace"):
            self.assertEqual((self.cycle(), self.states()), ({"unconfirmed": 1}, ["PLANNED"]))
        self.assertEqual((self.cycle(), self.states()), ({"corrected": 1}, ["DONE"]))
        self.assertIn("Texto novo", self.file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
