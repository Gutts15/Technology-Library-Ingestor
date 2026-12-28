"""DROP_HERE becomes knowledge and empties itself, end to end over a fake Drive.

Real decoders (ffmpeg) and real engines; only the two model calls are stand-ins.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import candidate_production_coordinator as coord  # noqa: E402
import drop_exit  # noqa: E402
import e1_source_extract  # noqa: E402
import e123_cloud_cycle as cycle  # noqa: E402
import e2_gemini_decide as e2  # noqa: E402
import media_reader  # noqa: E402
import note_state  # noqa: E402
import project_references  # noqa: E402
import review_frames  # noqa: E402
import review_decisions  # noqa: E402
import visual_originals  # noqa: E402
from library_index_build import planned_indexes, validate_record  # noqa: E402
from test_e123_cloud_cycle import COORD, PRIOR, DirRemote  # noqa: E402

CREATE_ROUTE = "SOURCES/AI_AGENTS"


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def picture(path: Path, color: str = "testsrc") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    source = "color=c=black:s=320x480" if color == "black" else "testsrc=s=320x480:d=9"
    ff("-ss", color if color.isdigit() else "0", "-f", "lavfi", "-i", source, "-frames:v", "1", str(path))


def decision(item, acao, motivo=None, confianca=0.9, **fields):
    row = {"item_id": item["item_id"], "acao": acao, "motivo": motivo, "confianca": confianca,
           "record_type": None, "route": None, "target_record_id": None, "record_markdown": None,
           "claims": []}
    return {"decisoes": [{**row, **fields}]}


def create(item, title, quote, route=CREATE_ROUTE, record_type="SOURCE"):
    return decision(item, "CREATE", record_type=record_type, route=route,
                    record_markdown=f"TITLE: {title}\n# {title}\n\n## SUMMARY\nResumo do post.\n",
                    claims=[{"text": "Fato do post", "evidence_quote": quote}])


class FlowCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.drive = DirRemote(self.tmp / "drive")
        baseline = ("RECORD_ID: 0123456789abcdef0123\nTYPE: TECHNOLOGY\nSTATUS: REFERENCE\n"
                    "DOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\nTITLE: Prior Tool\n"
                    "# Prior Tool\n\n## SUMMARY\nPrior Tool retains existing knowledge.\n").encode()
        for rel, raw in {PRIOR: baseline, **planned_indexes([validate_record(PRIOR, baseline)])}.items():
            self.drive.write(rel, raw)
        saved = coord._drive_ops
        self.addCleanup(setattr, coord, "_drive_ops", saved)
        coord._drive_ops = self.drive
        self.drop = self.drive.base / cycle.DROP
        self.drop.mkdir(parents=True)
        self.enterContext(patch.object(e2, "MIN_CALL_GAP_SECONDS", 0))
        self.enterContext(patch.object(drop_exit, "CONFIRM_WAIT_SECONDS", 0))
        # Most tests are about what happens after the gate; GateTests closes it.
        self.enterContext(patch.object(drop_exit, "direct", lambda path: True))
        self.visual, self.visual_prompts = (False, 0.9), []

        def ask_visual(prompt, key):
            self.visual_prompts.append(json.dumps(prompt))
            return {"items": [{"item_id": i["item_id"], "visual": self.visual[0],
                               "confidence": self.visual[1]} for i in prompt["items"]]}

        self.enterContext(patch.object(visual_originals, "ask", ask_visual))
        self.runs = 0
        self.seen: list = []        # what the reader received
        self.answers = lambda parts, count: [([*range(1, count + 1)], self.reading("Ferramenta Alfa"))]
        self.decide = lambda item: create(item, "Alfa para agentes", "Ferramenta Alfa faz agentes")

    @staticmethod
    def reading(name: str) -> dict:
        return {"about": f"Post mostra {name}.", "visible_text": [f"{name} faz agentes", "Passo 1: instalar"]}

    def run_cycle(self, day: str, *, exits: str = "apply") -> dict:
        self.runs += 1

        def reader(parts, count):
            self.seen.append((count, parts))
            return self.answers(parts, count)

        with patch.object(e2, "ask_gemini", side_effect=lambda item, key, timeout=60: self.decide(item)):
            return cycle.run_cycle(self.tmp / f"m{self.runs}", self.drive, COORD, day=day,
                                   api_key="test", reader=reader, exits=exits)

    def left(self) -> list[str]:
        return sorted(p.name for p in self.drop.rglob("*") if p.is_file())

    def trash(self) -> list[str]:
        return sorted(p.name for p in (self.drive.base / ".trash").rglob("*") if p.is_file())

    def analyzed(self) -> list[str]:
        """Names in "Analisados", without the tag the exit adds."""
        return sorted(re.sub(r"__[0-9a-f]{8}", "", p.name)
                      for p in (self.drive.base / drop_exit.ANALYZED_FOLDER).rglob("*") if p.is_file())

    def review(self) -> list[Path]:
        return sorted(p for p in (self.drive.base / drop_exit.REVIEW).rglob("*") if p.is_file())

    def notes(self) -> list[Path]:
        return [p for p in (self.drive.base / "00_LIBRARY").rglob("*.md")
                if b"\nSOURCE_FILE_ID: " in p.read_bytes()]

    def receipts(self) -> list[dict]:
        return [json.loads(p.read_bytes()) for p in (self.drive.base / drop_exit.EXITS).glob("*.json")]


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
class DropHereFlowTests(FlowCase):
    def test_carousel_is_read_together_becomes_one_note_and_leaves(self) -> None:
        for second in (6, 12, 18):
            picture(self.drop / f"Screenshot_20261124_0936{second:02d}_Instagram.jpg", str(second // 6))
        r = self.run_cycle("2026-12-28")
        self.assertEqual([count for count, _ in self.seen], [3])
        images = [p for p in self.seen[0][1] if p.get("mime") == "image/jpeg"]
        self.assertEqual(len(images), 3)
        self.assertTrue(all(p["data"].startswith(b"\xff\xd8") for p in images))  # the real picture
        self.assertEqual((r["records_created"], r["exit_analyzed"], r["exit_unconfirmed"], r["drop_remaining"]),
                         (1, 3, 0, 0))
        self.assertEqual((self.left(), self.trash()), ([], []))
        self.assertEqual(len(self.analyzed()), 3)
        note = self.notes()[0]
        self.assertIn("00_LIBRARY/SOURCES/", note.as_posix())
        self.assertIn(b"Screenshot_20261124_093606_Instagram.jpg", note.read_bytes())
        self.assertEqual({(x["state"], x["day"]) for x in self.receipts()}, {("DONE", "2026-12-28")})
        r2 = self.run_cycle("2026-12-29")
        self.assertEqual((r2["drop_files"], r2["e2_decisions"], r2["exit_trash"], len(self.seen)), (0, 0, 0, 1))

    def test_screenshots_far_apart_or_of_other_apps_are_separate_posts(self) -> None:
        rows = [{"path": p, "sha256": str(i), "mtime": "2026-11-24T00:00:00Z"} for i, p in enumerate(
            ["Screenshot_20261124_093606_Instagram.jpg", "Screenshot_20261124_093630_Instagram.jpg",
             "Screenshot_20261124_093640_YouTube.jpg", "Screenshot_20261124_101010_Instagram.jpg", "foto.jpg"])]
        self.assertEqual(sorted(len(g) for g in cycle.group_posts(rows, {})), [1, 1, 1, 2])
        self.assertEqual(max(len(g) for g in cycle.group_posts(rows, {"0": 1})), 1)  # failed once: alone

    def test_cycle_limit_never_cuts_a_post(self) -> None:
        for i in range(18):
            (self.drop / f"A{i:02d}.txt").write_text(f"Nota pessoal sem utilidade número {i} de hoje.\n")
        for second in (6, 12, 18):
            picture(self.drop / f"Screenshot_20261124_0936{second:02d}_Instagram.jpg", str(second // 6))
        self.decide = lambda item: decision(item, "REJECT", "IRRELEVANT")
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["e1_extracted"], r["drop_remaining"], self.seen), (18, 3, []))
        self.assertEqual((self.run_cycle("2026-12-28")["drop_remaining"], [c for c, _ in self.seen]), (0, [3]))
        self.assertEqual(self.left(), [])

    def test_black_picture_leaves_without_any_model_call(self) -> None:
        picture(self.drop / "preta.png", "black")
        r = self.run_cycle("2026-12-28")
        self.assertEqual((self.seen, r["e2_decisions"], r["exit_trash"]), ([], 0, 1))
        self.assertEqual((self.left(), self.trash()), ([], ["preta.png"]))

    def test_video_reaches_the_reader_with_frames_and_sound(self) -> None:
        ff("-f", "lavfi", "-i", "mandelbrot=s=320x640:r=10,trim=duration=6,negate=enable='gt(t,3)'", "-f", "lavfi", "-i", "sine=440:d=6",
           "-shortest", str(self.drop / "reel.mp4"))
        r = self.run_cycle("2026-12-28")
        mimes = [p["mime"] for p in self.seen[0][1] if "mime" in p]
        self.assertGreaterEqual(mimes.count("image/jpeg"), 2)
        self.assertEqual(mimes.count("audio/mp3"), 1)
        self.assertEqual((r["records_created"], self.left()), (1, []))

    def test_text_too_big_for_one_item_is_read_by_the_model(self) -> None:
        (self.drop / "lista.txt").write_text("a b\n" * 1200)  # few bytes, many lines
        self.run_cycle("2026-12-28")
        self.assertEqual((len(self.seen), self.left()), (1, []))

    def test_audio_reaches_the_reader(self) -> None:
        ff("-f", "lavfi", "-i", "sine=440:d=3", str(self.drop / "nota.m4a"))
        self.run_cycle("2026-12-28")
        self.assertEqual([p["mime"] for p in self.seen[0][1] if "mime" in p], ["audio/mp3"])
        self.assertEqual(self.left(), [])

    def test_refusal_and_doubt_go_to_review_never_to_the_trash(self) -> None:
        (self.drop / "compras.txt").write_text("Lista de compras: leite, ovos e pão amanhã cedo.\n")
        (self.drop / "duvida.txt").write_text("Talvez exista um truque de duvida com a impressora.\n")
        self.decide = lambda item: (decision(item, "HOLD", "WEAK_EVIDENCE") if "duvida" in json.dumps(item)
                                    else decision(item, "REJECT", "IRRELEVANT"))
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_trash"], r["exit_review"], self.left(), self.trash()), (0, 2, [], []))
        self.assertEqual([(p.parent.name, p.name.split("__")[0]) for p in self.review()],
                         [("TEXT", "compras"), ("TEXT", "duvida")])

    def test_already_known_counts_only_when_one_note_is_identified(self) -> None:
        self.decide = lambda item: decision(item, "UNCHANGED", "NO_NEW_INFORMATION")
        (self.drop / "conhecida.txt").write_text("Prior Tool retains existing knowledge, as before.\n")
        (self.drop / "qual.txt").write_text("Algo que o modelo diz conhecer, sem dizer de onde.\n")
        self.run_cycle("2026-12-28")
        self.assertEqual((self.analyzed(), [p.name.split("__")[0] for p in self.review()], self.trash()),
                         (["conhecida.txt"], ["qual"], []))
        self.assertEqual({x["path"]: x["record_id"] for x in self.receipts()},
                         {"conhecida.txt": "0123456789abcdef0123", "qual.txt": None})

    def test_service_down_leaves_everything_waiting_and_uncounted(self) -> None:
        picture(self.drop / "a.jpg", "1")

        def down(parts, count):
            raise media_reader.ReaderError("model_quota_blocked")

        e2.HOLD_CODES.clear()  # outside the tests, one process runs one cycle
        good, self.answers = self.answers, down
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["drop_remaining"], r["exit_trash"], self.left()), (1, 0, ["a.jpg"]))
        attention = cycle._attention(None, r)
        self.assertEqual((attention["gemini_failures"], attention["waiting_in_drop_here"]),
                         ({"model_quota_blocked": 1}, 1))
        self.assertFalse((self.drive.base / cycle.e1_source_prepare.ATTEMPTS).exists())
        self.answers = good
        self.assertEqual(self.run_cycle("2026-12-28")["records_created"], 1)
        self.assertEqual(self.left(), [])

    def test_broken_file_stays_for_retry_then_goes_to_review(self) -> None:
        (self.drop / "quebrada.mp4").write_bytes(b"not a picture at all" * 50)
        picture(self.drop / "boa.jpg", "1")
        r = self.run_cycle("2026-12-28")
        self.assertEqual((self.left(), r["e1_failed"], r["drop_remaining"]), (["quebrada.mp4"], 1, 1))
        self.run_cycle("2026-12-28")  # same day: not counted twice
        self.run_cycle("2026-12-29")
        self.assertEqual(self.left(), ["quebrada.mp4"])
        self.run_cycle("2026-12-30")
        self.assertEqual((self.left(), len(self.review())), ([], 1))

    def test_unusable_model_answer_keeps_the_file_until_it_is_decided(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        good = self.decide
        self.decide = lambda item: {"decisoes": []}
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["action_hold"], self.left()), (1, ["a.txt"]))
        self.decide = good
        r = self.run_cycle("2026-12-29")
        self.assertEqual((r["records_created"], self.left()), (1, []))

    def test_refused_answer_is_corrected_in_the_same_cycle(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        good, asked = self.decide, []

        def ask(item):
            asked.append(item.get("repair"))
            return good(item) if item.get("repair") else create(item, "Alfa", "frase que não está lá")

        self.decide = ask
        self.assertEqual(self.run_cycle("2026-12-28")["records_created"], 1)
        self.assertEqual(asked, [None, "claim_not_grounded"])

    def test_title_already_in_library_never_blocks_the_lot(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        (self.drop / "b.txt").write_text("Ferramenta Beta faz agentes de IA em Rust.\n")

        def ask(item):
            beta = "Beta" in json.dumps(item["evidence_compact"])
            title = "Mesmo titulo" if not item.get("repair") else "Titulo proprio da Beta"
            return create(item, title, f"Ferramenta {'Beta' if beta else 'Alfa'} faz agentes")

        self.decide = ask
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["records_created"], r["e3"], self.left()), (2, {"COMMITTED_RELEASED": 1}, []))

    def test_repeated_subject_improves_the_note_it_points_at(self) -> None:
        prior = "0123456789abcdef0123"
        (self.drop / "a.txt").write_text("A ferramenta anterior exporta tudo em PDF e guarda o que existe.\n")
        asked = []

        def ask(item):
            asked.append((item.get("library_titles"), item.get("existing_note")))
            return decision(item, "UPDATE", record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
                            target_record_id=prior, record_markdown="TITLE: Prior Tool",
                            claims=[{"text": t, "evidence_quote": "ferramenta anterior exporta tudo em PDF"}
                                    for t in ("Prior Tool retains existing knowledge.", "Exporta tudo em PDF")])

        self.decide = ask
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["records_updated"], r["records_created"], self.left()), (1, 0, []))
        self.assertEqual([titles for titles, _ in asked], [{prior: "Prior Tool"}] * 2)
        self.assertIsNone(asked[0][1])
        self.assertIn("retains existing knowledge", asked[1][1])  # second look, with the note in sight
        note = (self.drive.base / PRIOR).read_text(encoding="utf-8")
        self.assertIn("- Exporta tudo em PDF", note)
        self.assertEqual(note.count("retains existing knowledge"), 1)  # the repeated claim did not stop the new one

    def test_answer_about_a_note_it_did_not_see_is_not_accepted(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        self.decide = lambda item: create(item, "Ferramenta Alfa", "Ferramenta Alfa faz agentes")
        self.run_cycle("2026-12-28")
        prior, asked = "0123456789abcdef0123", []
        (self.drop / "b.txt").write_text("A ferramenta anterior exporta tudo em PDF e guarda o que existe.\n")

        def ask(item):
            other = next(k for k in item["library_titles"] if k != prior)
            asked.append(item.get("existing_note") or "")
            return decision(item, "UNCHANGED", "NO_NEW_INFORMATION",
                            target_record_id=other if len(asked) == 1 else prior)

        self.decide = ask
        self.run_cycle("2026-12-29")
        self.assertEqual(len(asked), 3)
        self.assertIn("Alfa", asked[1])
        self.assertIn("retains existing knowledge", asked[2])  # the one it ended up pointing at

    def test_every_word_of_a_command_is_checked(self) -> None:
        seen = "Rode npm install pacote e pronto. Depois npm install react lodash e docker run --name web nginx"
        for line, bad in (("npm install pacote outro", True), ("`npm install pacote outro`", True),
                          ("npm install pacote e pronto", False), ("npm install react lodash", False),
                          ("npm install react lodash express", True),
                          ("npm install pacote on-finished", True),
                          ("docker run --name web nginx:alpine", True), ("(docker run --name web nginx)", False),
                          ("docker run --name web nginx -v ./dados:/dados", True),
                          ("npm install pacote . --force", True), ("npm install pacote. Depois rode", False),
                          ("docker run --name web nginx, depois", False),
                          ("npm install pacote para instalar", False), ("npm install pacote.", False),
                          ("npm install pacote .", True), ("`npm install pacote .`", True),
                          ("(npm install pacote .)", True), ("npm install pacote ..", True),
                          ("npm install pacote ./", True), ("npm install pacote...", False),
                          ("npm install pacote", False)):
            self.assertEqual(bool(e2.foreign_terms(line, seen)), bad, line)
        for line, bad in (("git clone repo-1 .", False), ("`git clone repo-1 .`", False), ("git clone repo-1", False),
                          ("git clone repo-1 ..", True), ("git clone repo-1 ./", True)):
            self.assertEqual(bool(e2.foreign_terms(line, "Rode git clone repo-1 . e entre na pasta")), bad, line)
        for line, bad in (("npm install pacote ./lib", False), ("npm install pacote . /lib", True),
                          ("`npm install pacote . /lib`", True), ("npm install .", False),
                          ("npm install . --force", True), ("npm install pacotelongo", False)):
            self.assertEqual(bool(e2.foreign_terms(
                line, "npm install pacote ./lib ou npm install . ou npm install pacote\nlongo")), bad, line)
        for line, bad in (("npm install pacote ./lib", True), ("npm install pacote . /lib", False),
                          ("npm install ..", False), ("npm install .. --force", True)):
            self.assertEqual(bool(e2.foreign_terms(line, "npm install pacote . /lib ou npm install .. e fim")), bad, line)
        for line, bad in (("npm install .. --force", True), ("npm install .. --force=false", False),
                          ("npm install react", False), ("npm install react@18", False), ("npm install .., depois", False),
                          ("npm install vue", True), ("npm install vue@3", False), ("npm install lodash.", False)):
            self.assertEqual(bool(e2.foreign_terms(
                line, "npm install .. --force=false; npm install react, npm install react@18. npm install vue@3 "
                      "e npm install lodash: fim")), bad, line)
        for line, seen in (("npm install .., depois", "npm install react"), ("npm install react .!", "npm install react"),
                           ("pip install requests", "pip install requests[socks]"),
                           ("pip install requests", "pip install requests!=2.32.0"),
                           ("npm install react --prefix /", "npm install react --prefix /tmp"),
                           ("npm install react --prefix ~/", "npm install react --prefix ~/tmp"),
                           ("npm install pacote --prefix=..", "npm install pacote --prefix=."),
                           ("npm install pacote --prefix=.. --force", "npm install pacote --prefix=.."),
                           ("npm install pacote --prefix=. --force", "npm install pacote --prefix=."),
                           ("npm install pacote --prefix=/", "npm install pacote --prefix=/tmp"),
                           ("npm install pacote --prefix C:/", "npm install pacote --prefix C:/tmp"),
                           ("docker build app", "docker build app/../outro"), ("docker build app", "docker build app/.."),
                           ("docker build app", "docker build app/./x"), ("npm install a", "npm install a,b"),
                           ("docker build app/. --no-cache", "docker build app/."),
                           ("npm install a/..", "npm install a"), ("npm install a/*", "npm install a"),
                           ("docker build ../.. --no-cache", "docker build ."),
                           ("npm install ../.. --force", "npm install ../.."),
                           ("npm install ../..", "npm install .."), ("npm install ..", "npm install ../.."),
                           ("npm install react", "npm install react,vue"), ("npm install react", "npm install react~18")):
            self.assertTrue(e2.foreign_terms(line, seen), line)
        for line in ("npm install pacote --prefix=..", "npm install pacote --prefix=.", "npm install a/..",
                     "npm install pacote --prefix C:/", "npm install a/.", "npm install a/", "npm install a...",
                     "npm install react --prefix /", "npm install react --prefix ~/", "npm install ../..",
                     "pip install requests!"):
            self.assertFalse(e2.foreign_terms(line, f"Rode {line} e pronto"), line)

    def test_nothing_new_points_at_the_note(self) -> None:
        (self.drop / "a.txt").write_text("A ferramenta anterior guarda o que existe, como sempre.\n")
        self.decide = lambda item: decision(item, "UNCHANGED", "NO_NEW_INFORMATION",
                                            target_record_id="0123456789abcdef0123")
        self.run_cycle("2026-12-28")
        self.assertEqual((self.analyzed(), self.receipts()[0]["record_id"]), (["a.txt"], "0123456789abcdef0123"))

    def test_indexes_show_the_state_and_the_cycle_still_accepts_them(self) -> None:
        plain = {p: p.read_bytes() for p in note_state.indexes(self.drive.base)}
        self.run_cycle("2026-12-28")
        master = self.drive.base / note_state.MASTER
        self.assertIn(") [REFERENCE] - automática\n", master.read_text(encoding="utf-8"))
        self.assertEqual({p: note_state.without_layer(p.read_bytes()) for p in plain}, plain)
        writes = self.drive.writes
        self.assertEqual(self.run_cycle("2026-12-28")["indexes_shown"], 0)
        self.assertEqual(self.drive.writes, writes)
        # A person validated the note by hand: the next cycles go on and show it.
        note = self.drive.base / PRIOR
        note.write_bytes(note.read_bytes().replace(b"TITLE: Prior Tool\n", "TITLE: Prior Tool\nvalidado_por: André\n".encode()))
        (self.drop / "a.txt").write_text("A ferramenta anterior exporta tudo em PDF e guarda o que existe.\n")
        self.decide = lambda item: decision(
            item, "UPDATE", record_type="TECHNOLOGY", route="02_WEB_DEVELOPMENT/UI_COMPONENTS",
            target_record_id="0123456789abcdef0123", record_markdown="TITLE: Prior Tool",
            claims=[{"text": "Exporta tudo em PDF", "evidence_quote": "ferramenta anterior exporta tudo em PDF"}])
        self.assertEqual(self.run_cycle("2026-12-29")["records_updated"], 1)
        self.assertIn(") [REFERENCE] - validada por André, com acréscimo automático\n", master.read_text(encoding="utf-8"))
        text = note.read_text(encoding="utf-8")
        self.assertEqual((text.count("validado_por: André\n"), text.count("\nacrescimo: automático")), (1, 1))
        reading = re.search(r"SOURCE_READING: (\S+?/evidence-summary\.json)", text)[1]
        self.assertTrue((self.drive.base / reading).is_file())

    def test_only_a_plain_signature_is_a_validation(self) -> None:
        for value, state in (("ciclo (automática, ainda não conferida)", note_state.AUTOMATIC), ("", note_state.AUTOMATIC),
                             (None, note_state.AUTOMATIC), ("André ainda não conferiu", note_state.AUTOMATIC),
                             ("André (falta ver)", note_state.AUTOMATIC), ("André (aguardando validação)", note_state.AUTOMATIC), ("Andréa", note_state.AUTOMATIC),
                             ("André", note_state.VALIDATED), ("André, 2026-12-10", note_state.VALIDATED),
                             ("Claude (conferida com o original em 2026-12-28)", note_state.CHECKED)):
            self.assertEqual(note_state.signed(value), state, value)

    def test_what_came_after_the_validation_is_never_said_to_be_validated(self) -> None:
        head = "RECORD_ID: x\nvalidado_por: André\n"
        checked, automatic = "acrescimo: conferido pelo Claude em 2026-12-28\n", "acrescimo: automático\n"
        for lines, state in (("", ""), (checked, note_state.ADDED_CHECKED), (automatic, note_state.ADDED),
                             (checked + automatic, note_state.ADDED)):
            self.assertEqual(note_state.note_state(head + lines + "\n# T\n"), note_state.VALIDATED + state)
            line = f"- [T](a.md) [TEST] - {note_state.VALIDATED}{state}"
            self.assertEqual(note_state.without_layer(line.encode()), b"- [T](a.md) [TEST]")

    def test_new_note_says_where_its_reading_is(self) -> None:
        picture(self.drop / "a.jpg", "1")
        self.run_cycle("2026-12-28")
        found = note_state.header(self.notes()[0].read_text(encoding="utf-8"))
        self.assertTrue((self.drive.base / found["source_reading"]).is_file())
        self.assertIn("automática", found["validado_por"])

    def test_missing_place_is_created(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        self.decide = lambda item: create(item, "Alfa", "Ferramenta Alfa faz agentes",
                                          route="12_novo tema/Ideias de app", record_type="PATTERN")
        self.run_cycle("2026-12-28")
        self.assertIn("00_LIBRARY/12_NOVO_TEMA/IDEIAS_DE_APP/", self.notes()[0].as_posix())
        self.assertIn(b"12_NOVO_TEMA", (self.drive.base / "00_LIBRARY/MASTER_INDEX.md").read_bytes())

    def test_plan_mode_only_counts(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        r = self.run_cycle("2026-12-28", exits="plan")
        self.assertEqual((r["exit_analyzed"], self.left(), self.receipts()), (1, ["a.txt"], []))
        self.assertEqual(self.run_cycle("2026-12-29")["exit_analyzed"], 1)
        self.assertEqual(self.left(), [])

    def test_interrupted_exit_is_finished_and_not_repeated(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        real = drop_exit.confirm
        with patch.object(drop_exit, "confirm", side_effect=[0, cycle.UncertainRemote()]):
            with self.assertRaises(cycle.UncertainRemote):
                self.run_cycle("2026-12-28")
        self.assertIs(drop_exit.confirm, real)
        self.assertEqual((self.left(), [x["state"] for x in self.receipts()]), ([], ["PLANNED"]))
        self.run_cycle("2026-12-29")
        self.assertEqual([x["state"] for x in self.receipts()], ["DONE"])

    def test_nothing_leaves_when_the_receipt_is_not_on_drive(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        with patch.object(drop_exit, "proven", return_value=False):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_unconfirmed"], self.left()), (1, ["a.txt"]))

    def test_move_that_drive_did_not_do_is_not_marked_done(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        with patch.object(self.drive, "move"):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_unconfirmed"], self.left()), (1, ["a.txt"]))
        self.assertEqual([x["state"] for x in self.receipts()], ["PLANNED"])
        self.run_cycle("2026-12-29")
        self.assertEqual((self.left(), [x["state"] for x in self.receipts()]), ([], ["DONE"]))

    def test_other_bytes_at_the_destination_are_not_marked_done(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        real = self.drive.move

        def swapped(rel, destination, folder=cycle.DROP):
            real(rel, destination, folder)
            (self.drive.base / destination).write_bytes(b"outro conteudo")

        with patch.object(self.drive, "move", swapped):
            self.assertEqual(self.run_cycle("2026-12-28")["exit_unconfirmed"], 1)
        self.assertEqual(self.receipts()[0]["state"], "PLANNED")

    def test_same_name_with_different_answers_goes_to_review(self) -> None:
        receipt = {"extractor_version": 99, "package_id": "p"}
        listing = [{"sha256": c * 64, "id": "id-" + c, "path": "a.jpg"} for c in "ab"]
        for c in "ab":
            for rel in (f"{cycle.e1_source_prepare.RECEIPTS}/{c * 64}.json", f"{cycle.FILE_ROOT}/p{c}.json"):
                path = self.tmp / "x" / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({**receipt, "package_id": "p" + c, "kind": "image"}))
        for answers, want in ((("TRASH", "ANALYZED"), "TO_REVIEW"), (("KEEP", "ANALYZED"), "KEEP"),
                              (("TRASH", "TRASH"), "TRASH")):
            with patch.object(drop_exit, "destination", side_effect=[(a, "x") for a in answers]), \
                    patch.object(drop_exit.e1_source_prepare, "item_key", return_value="i"):
                rows = drop_exit.plan(self.tmp / "x", listing)
            self.assertEqual([r["destination"] for r in rows], [want, want])

    def test_slow_drive_listing_is_looked_at_again(self) -> None:
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        real, looks = drop_exit.placed, []

        def slow(remote, folder):
            looks.append(1)
            return real(remote, folder) if len(looks) > 2 else {}

        with patch.object(drop_exit, "placed", side_effect=slow):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_unconfirmed"], [x["state"] for x in self.receipts()]), (0, ["DONE"]))

    def test_same_picture_dropped_again_leaves_without_new_analysis(self) -> None:
        picture(self.drop / "a.jpg", "1")
        self.run_cycle("2026-12-28")
        kept, = (self.drive.base / drop_exit.ANALYZED_FOLDER).iterdir()
        shutil.copyfile(kept, self.drop / "copia.jpg")
        r = self.run_cycle("2026-12-29")
        self.assertEqual((len(self.seen), r["records_created"], self.left()), (1, 0, []))

    def test_file_brought_back_is_read_again_by_a_newer_version(self) -> None:
        text = "Arte de jogo em pixel art com monstro de vento.\n"
        versions = (cycle.e1_source_prepare, e1_source_extract)
        for second in ("CREATE", "REJECT"):
            with self.subTest(second=second):
                name, body = f"arte_{second}.txt", text + second + " fica aqui\n"
                (self.drop / name).write_text(body)
                self.decide = lambda item: decision(item, "REJECT", "IRRELEVANT", confianca=1.0)
                with patch.object(versions[0], "EXTRACTOR_VERSION", 3), patch.object(versions[1], "EXTRACTOR_VERSION", 3):
                    self.run_cycle("2026-12-28")
                self.assertEqual(self.left(), [])
                next(p for p in self.review() if p.name.startswith(name[:-4])).rename(self.drop / name)
                if second == "CREATE":
                    self.decide = lambda item: create(item, "Monstro de vento", "pixel art com monstro de vento")
                r = self.run_cycle("2026-12-29")
                self.assertEqual((r["e2_decisions"], r["exit_unconfirmed"], self.left()), (1, 0, []))
                last = [x for x in self.receipts() if x["path"] == name][0]
                self.assertEqual(last["state"], "DONE")
                self.assertEqual([x["reason"] for x in last["earlier"]], ["REJECT_IRRELEVANT"])
                self.assertEqual(last["destination"], "ANALYZED" if second == "CREATE" else "TO_REVIEW")
        self.assertEqual((len(self.notes()), len(self.review())), (1, 1))

    def test_only_a_file_checked_by_a_person_skips_the_strip_doubt(self) -> None:
        for name, top in (("a_Instagram.png", "0x101010"), ("b_Instagram.png", "0x111111")):
            ff("-f", "lavfi", "-i", f"color=c={top}:s=1080x2400", "-f", "lavfi", "-i", "testsrc=s=1080x1200",
               "-filter_complex", "[0][1]overlay=0:1200", "-frames:v", "1", str(self.drop / name))
        sha = hashlib.sha256((self.drop / "a_Instagram.png").read_bytes()).hexdigest()
        self.drive.write(cycle.CLEARED, json.dumps({"schema_version": 1, "sha256": [sha]}).encode())
        r = self.run_cycle("2026-12-28")
        self.assertEqual((len(self.seen), r["records_created"], self.analyzed()), (1, 1, ["a_Instagram.png"]))
        self.assertEqual([p.name[:11] for p in self.review()], ["b_Instagram"])
        with tempfile.TemporaryDirectory() as temp:  # its top and bottom bars are cut all the same
            path = Path(temp) / "sent.jpg"
            path.write_bytes(next(p["data"] for p in self.seen[0][1] if p.get("mime") == "image/jpeg"))
            size = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of",
                                   "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
        width, height = map(int, size.strip().split(","))
        self.assertAlmostEqual(height / width, 2400 * 0.815 / 1080, places=1)

    def test_link_and_unknown_format_go_to_review(self) -> None:
        (self.drop / "site.url").write_text("[InternetShortcut]\nURL=https://example.com/\n")
        (self.drop / "coisa.xyz").write_bytes(b"\x00\x01binario")
        self.run_cycle("2026-12-28")
        self.assertEqual((self.left(), self.trash()), ([], []))
        self.assertEqual({p.parent.name for p in self.review()}, {"LINKS", "OTHER"})

    def test_origin_never_reaches_the_model(self) -> None:
        (self.drop / "nome-secreto.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        good, prompts = self.decide, []

        def ask(item):
            prompts.append(json.dumps(e2.build_prompt(item)))
            return good(item)

        self.decide = ask
        self.run_cycle("2026-12-28")
        self.assertNotIn("nome-secreto", prompts[0])
        self.assertIn(b"nome-secreto.txt", self.notes()[0].read_bytes())


class ReviewDecisionTests(FlowCase):
    """What the reviewer wrote about a waiting file is applied once by the cycle."""

    TEXT = "Ferramenta Alfa faz agentes de IA em Python e mostra cada passo na tela."

    def setUp(self) -> None:
        super().setUp()
        self.waiting = self.drive.base / drop_exit.REVIEW / "VIDEOS/video.mp4"
        self.waiting.parent.mkdir(parents=True)
        self.waiting.write_bytes(b"conteudo que ninguem pode abrir")
        self.file_id = self.drive._id(self.waiting)

    def decide_file(self, name: str, choice: str, **fields) -> None:
        body = {"schema_version": 1, "file_id": self.file_id, "decisao": choice, "titulo": "Ferramenta Alfa",
                "descricao": self.TEXT, "tipo": "ferramenta", "fonte_publica": "https://example.com/alfa", **fields}
        self.drive.write(f"{review_decisions.DECISIONS}/{name}.json", json.dumps(body).encode())

    def states(self) -> list[str]:
        return sorted(json.loads(p.read_bytes())["state"]
                      for p in (self.drive.base / review_decisions.RECEIPTS).glob("*.json"))

    def test_useful_becomes_a_note_from_the_text_and_leaves_once(self) -> None:
        self.decide_file("a", "SERVE")
        prompts, good = [], self.decide

        def ask(item):
            prompts.append(json.dumps(e2.build_prompt(item)))
            return good(item)

        self.decide = ask
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["records_created"], r["review_saved"], r["review_unconfirmed"]), (1, 1, 0))
        self.assertEqual((self.review(), self.trash(), self.analyzed(), self.states(), self.seen),
                         ([], [], ["video.mp4"], ["DONE"], []))
        self.assertIn(b"video.mp4", self.notes()[0].read_bytes())
        self.assertNotIn("video.mp4", prompts[0])
        self.assertNotIn("ninguem pode abrir", prompts[0])
        r = self.run_cycle("2026-12-29")
        self.assertEqual((r["records_created"], r["review_saved"], r["review_pending"]), (0, 0, 0))

    def test_visual_answer_keeps_the_original_and_links_it(self) -> None:
        self.decide_file("a", "SERVE", schema_version=2, referencia_visual=True)
        r = self.run_cycle("2026-12-28")
        kept, = (p for p in (self.drive.base / visual_originals.FOLDER).rglob("*") if p.is_file())
        self.assertEqual((r["review_saved"], self.drive._id(kept), self.analyzed(), self.trash()),
                         (1, self.file_id, [], []))
        note, = self.notes()
        self.assertIn(f"video.mp4: {self.file_id}", note.read_text(encoding="utf-8"))
        self.assertEqual(self.visual_prompts, [])  # the reviewer already answered
        self.assertEqual(self.run_cycle("2027-12-28")["expired"], 0)

    def test_not_visual_answer_goes_to_analyzed_and_expires_later(self) -> None:
        self.decide_file("a", "SERVE", schema_version=2, referencia_visual=False)
        self.run_cycle("2026-12-28")
        self.assertEqual(self.analyzed(), ["video.mp4"])
        self.assertEqual(self.run_cycle("2027-03-27")["expired"], 0)
        self.assertEqual(self.run_cycle("2027-03-28")["expired"], 1)
        self.assertEqual((self.analyzed(), self.states()), ([], ["EXPIRED"]))

    def test_useless_goes_to_the_recoverable_trash(self) -> None:
        self.decide_file("a", "SEM_USO", titulo="", descricao="", tipo="", fonte_publica=None)
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_unused"], self.trash(), self.states()), (1, ["video.mp4"], ["DONE"]))

    def test_unreadable_decision_suspends_all_and_is_read_later(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.decide_file("b", "PERGUNTAR")
        real = self.drive.read
        with patch.object(self.drive, "read", lambda rel: None if rel.endswith("/b.json") else real(rel)):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_unread"], r["review_unused"], self.states()), (1, 0, []))
        self.assertEqual((self.run_cycle("2026-12-29")["review_asked"], self.waiting.is_file()), (1, True))

    def test_decision_that_was_not_fetched_never_lets_an_older_one_act(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.decide_file("b", "PERGUNTAR")
        real = self.drive.list_decisions
        lost = lambda: [r if r["path"] == "a.json" else {**r, "sha256": None, "unread": True} for r in real()]
        with patch.object(self.drive, "list_decisions", lost):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_unread"], r["review_unused"], self.states()), (1, 0, []))
        self.assertTrue(self.waiting.is_file())

    def test_newest_decision_read_back_empty_never_lets_an_older_one_act(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.decide_file("b", "PERGUNTAR")
        real = self.drive.read
        with patch.object(self.drive, "read", lambda rel: b"" if rel.endswith("/b.json") else real(rel)):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_unread"], r["review_unused"], self.states()), (1, 0, []))
        self.assertTrue(self.waiting.is_file())

    def test_two_decisions_with_one_name_suspend_that_file_only(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.decide_file(self.file_id, "PERGUNTAR")
        real = self.drive.list_decisions
        with patch.object(self.drive, "list_decisions", lambda: real() + real()[1:]):
            self.assertEqual((self.run_cycle("2026-12-28")["review_unused"], self.waiting.is_file()), (0, True))

    def test_unusable_newer_decision_does_not_revive_an_older_one(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.decide_file("b", "SERVE", titulo="")
        self.drive.write(review_decisions.DECISIONS + "/c.json", b"[" * 15000)
        for day in ("2026-12-28", "2026-12-29"):
            self.assertEqual((self.run_cycle(day)["review_unused"], self.waiting.is_file()), (0, True))
        self.assertEqual(self.states(), ["INVALID"] * 2 + ["OPEN"])

    def test_idle_decisions_do_not_use_up_the_read_limit(self) -> None:
        other = self.waiting.with_name("outro.mp4")
        other.write_bytes(b"outro conteudo")
        self.decide_file("c", "PERGUNTAR")
        self.decide_file("b", "SEM_USO", file_id="id-que-sumiu")
        self.decide_file("a", "SEM_USO", file_id=self.drive._id(other))
        with patch.object(review_decisions, "MAX_DECISIONS", 1):
            done = [self.run_cycle(f"2026-12-{day}")["review_unused"] for day in (28, 29, 30)]
        self.assertEqual((done, self.waiting.is_file(), other.is_file()), ([0, 0, 1], True, False))
        r = self.run_cycle("2026-12-31")
        self.assertEqual((r["review_asked"], r["review_missing"], self.states()), (1, 1, ["DONE", "OPEN", "OPEN"]))

    def test_only_a_confirmed_arrival_binds_the_bytes(self) -> None:
        row = {"file_id": "x1", "sha256": "a" * 64, "destination": drop_exit.TO_REVIEW, "day": "2026-12-28"}
        for state, found in (("PLANNED", {}), ("DONE", {"x1": "a" * 64})):
            self.drive.write(drop_exit.EXITS + "/x.json", json.dumps({**row, "state": state}).encode())
            self.assertEqual(review_decisions.arrived(self.drive.base), found)

    def test_the_same_invalid_bytes_protect_every_file_they_name(self) -> None:
        self.decide_file("a", "SEM_USO")
        for name in ("zz-outro-id", self.file_id):
            self.drive.write(f"{review_decisions.DECISIONS}/{name}__2026-12-28.json", b"[")
        real = self.drive.list_decisions
        late = lambda: [{**r, "mtime": "0" if r["path"] == "a.json" else "1"} for r in real()]
        with patch.object(self.drive, "list_decisions", late):
            for day in ("2026-12-28", "2026-12-29"):
                self.assertEqual((self.run_cycle(day)["review_unused"], self.waiting.is_file()), (0, True))

    def test_file_changed_since_it_arrived_waits(self) -> None:
        (self.drop / "nota.pdf").write_bytes(b"primeira versao")
        with patch.object(drop_exit, "direct", return_value=False):
            self.run_cycle("2026-12-28")
        file, = (p for p in self.review() if p.name.startswith("nota"))
        self.decide_file("a", "SEM_USO", file_id=self.drive._id(file))
        file.write_bytes(b"segunda versao")
        self.assertEqual((self.run_cycle("2026-12-29")["review_stale"], file.is_file()), (1, True))
        file.write_bytes(b"primeira versao")
        self.assertEqual((self.run_cycle("2026-12-30")["review_unused"], file.is_file()), (1, False))

    def test_question_invalid_or_unknown_file_touch_nothing(self) -> None:
        self.decide_file("z", "PERGUNTAR")
        self.decide_file("b", "APAGAR")
        self.decide_file("c", "SERVE", extra=1)
        self.decide_file("d", "SEM_USO", file_id="id-de-outro-lugar")
        self.decide_file("e", "SERVE", schema_version=2, referencia_visual="sim")
        self.decide_file("f", "SERVE", schema_version=2)
        self.decide_file("g", [])
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_asked"], r["review_invalid"], r["review_missing"]), (1, 5, 1))
        self.assertEqual((self.waiting.is_file(), self.trash(), self.states()), (True, [], ["INVALID"] * 5 + ["OPEN"] * 2))

    def test_newest_decision_wins(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.decide_file("b", "PERGUNTAR")  # the fake Drive orders by name
        self.assertEqual((self.run_cycle("2026-12-28")["review_unused"], self.waiting.is_file()), (0, True))

    def test_older_decision_never_comes_back(self) -> None:
        self.decide_file("b", "SERVE")
        self.decide = lambda item: decision(item, "REJECT", "IRRELEVANT")
        self.run_cycle("2026-12-28")
        self.decide_file("a", "SEM_USO")  # older by date, seen later
        self.assertEqual((self.run_cycle("2026-12-29")["review_unused"], self.waiting.is_file()), (0, True))

    def test_file_changed_after_the_decision_waits(self) -> None:
        self.decide_file("a", "SEM_USO")
        self.drive.changed = "z"
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_stale"], r["review_unused"], self.waiting.is_file()), (1, 0, True))

    def test_note_refused_by_the_normal_path_keeps_the_file(self) -> None:
        self.decide_file("a", "SERVE")
        self.decide = lambda item: decision(item, "REJECT", "IRRELEVANT")
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["review_not_saved"], self.waiting.is_file(), self.states()), (1, True, ["NOT_SAVED"]))

    def test_interrupted_move_is_finished_next_time(self) -> None:
        self.decide_file("a", "SEM_USO")
        with patch.object(self.drive, "trash"):
            self.assertEqual(self.run_cycle("2026-12-28")["review_unconfirmed"], 1)
        self.assertEqual((self.waiting.is_file(), self.states()), (True, ["PLANNED"]))
        self.assertEqual(self.run_cycle("2026-12-29")["review_unused"], 1)
        self.decide_file("b", "SEM_USO", tipo="outra")
        self.assertEqual(self.run_cycle("2026-12-30")["review_missing"], 1)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
class VisualOriginalTests(FlowCase):
    """Something to look at keeps its original; the rest keeps only the text."""

    NAME = "Screenshot_20261227_100000_Instagram.jpg"

    def setUp(self) -> None:
        super().setUp()
        picture(self.drop / self.NAME)

    def kept(self) -> list[Path]:
        return sorted(p for p in (self.drive.base / visual_originals.FOLDER).rglob("*") if p.is_file())

    def test_visual_reference_is_kept_whole_and_the_note_links_to_it(self) -> None:
        self.visual = (True, 0.9)
        raw = (self.drop / self.NAME).read_bytes()
        identity = self.drive._id(self.drop / self.NAME)
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_kept"], r["exit_trash"], r["exit_unconfirmed"]), (1, 0, 0))
        path, = self.kept()
        self.assertEqual((path.read_bytes(), self.drive._id(path)), (raw, identity))
        self.assertEqual((self.left(), self.trash()), ([], []))
        note, = self.notes()
        self.assertIn(f"{self.NAME}: {identity}", note.read_text(encoding="utf-8"))
        receipt, = self.receipts()
        self.assertEqual((receipt["state"], receipt["destination"]), ("DONE", "KEEP"))
        self.assertNotIn(self.NAME, self.visual_prompts[0])
        self.assertNotIn(identity, self.visual_prompts[0])
        self.run_cycle("2026-12-29")
        self.assertEqual((self.kept(), len(self.visual_prompts)), ([path], 1))

    def test_what_the_text_says_in_full_does_not_stay_for_ever(self) -> None:
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_kept"], r["exit_analyzed"], self.kept()), (0, 1, []))
        self.assertNotIn(visual_originals.MARK, self.notes()[0].read_text(encoding="utf-8"))

    def test_doubt_or_no_answer_keeps_the_original(self) -> None:
        self.visual = (False, 0.5)
        self.assertEqual(self.run_cycle("2026-12-28")["exit_kept"], 1)

    def test_service_failure_keeps_the_original(self) -> None:
        with patch.object(visual_originals, "ask", side_effect=e2.DecisionError("model_server_failed")):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_kept"], r["visual_not_asked"]), (1, 1))

    def test_reference_of_one_project_links_to_the_same_kept_file(self) -> None:
        self.visual = (True, 1)
        game = "folder-of-a-game-0000001"
        self.drive.write(project_references.MAP, json.dumps({
            "schema_version": 1, "projects": [{"key": "P01", "folder_id": game, "about": "a game"}],
            "file_link": "https://example.com/f/{id}/view",
            "books": {"folder_id": "folder-of-books-00000001"}}).encode())
        answer = lambda prompt, key: {"destinations": [  # noqa: E731
            {"item_id": n["item_id"], "destination": "P01", "confidence": 1} for n in prompt["notes"]
            if "example.com" not in n["note"] and self.NAME not in n["note"]]}
        with patch.object(project_references, "ask", answer):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["refs_project"], r["exit_kept"], r["exit_unconfirmed"]), (1, 1, 0))
        note, = (self.drive.base.parent / "projects" / game).rglob("*.md")
        self.assertIn(f"https://example.com/f/{self.drive._id(self.kept()[0])}/view", note.read_text(encoding="utf-8"))

    def test_interrupted_move_is_finished_by_the_next_cycle(self) -> None:
        self.visual = (True, 1)
        with patch.object(drop_exit, "placed", return_value={}):
            self.assertEqual(self.run_cycle("2026-12-28")["exit_unconfirmed"], 1)
        self.run_cycle("2026-12-29")
        self.assertEqual((self.receipts()[0]["state"], len(self.kept())), ("DONE", 1))


class ProjectReferenceTests(FlowCase):
    """A note for one project lives in that project's folder, not in the library."""

    GAME, BOOKS = "folder-of-a-game-0000001", "folder-of-books-00000001"

    def setUp(self) -> None:
        super().setUp()
        self.projects = self.drive.base.parent / "projects"
        self.drive.write(project_references.MAP, json.dumps({
            "schema_version": 1, "projects": [{"key": "P01", "folder_id": self.GAME, "about": "a game"}],
            "books": {"folder_id": self.BOOKS}, "folder_link": "https://drive.example/{id}"}).encode())
        (self.drop / "post.txt").write_text("Ferramenta Alfa faz agentes de IA e mostra cada passo.")
        self.where, self.prompts = ("P01", 0.9), []

        def ask(prompt, key):
            self.prompts.append(json.dumps(prompt))
            return {"destinations": [{"item_id": n["item_id"], "destination": self.where[0],
                                      "confidence": self.where[1]} for n in prompt["notes"]]}

        self.enterContext(patch.object(project_references, "ask", ask))

    def files(self) -> list[Path]:
        return sorted(p for p in self.projects.rglob("*") if p.is_file())

    def test_note_of_one_project_is_only_there_and_the_file_leaves(self) -> None:
        good = self.decide
        def quoting(item):
            reply = good(item)
            reply["decisoes"][0]["record_markdown"] += "- Estado: validada por André.\n"
            return reply
        self.decide = quoting
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["records_created"], r["refs_project"], r["exit_analyzed"], r["exit_unconfirmed"]), (0, 1, 1, 0))
        path, = self.files()
        self.assertEqual(path.parent, self.projects / self.GAME / "Referências")
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Alfa para agentes") and "post.txt" in text)
        self.assertEqual((self.notes(), self.left()), ([], []))
        line, = [x for x in (self.drive.base / note_state.MASTER).read_text(encoding="utf-8").splitlines()
                 if self.GAME in x]
        self.assertEqual(line, f"- [Alfa para agentes](https://drive.example/{self.GAME}) "
                               f"`Referências/{path.name}` - automática")
        kept, = [json.loads(p.read_bytes()) for p in (self.drive.base / project_references.RECEIPTS).glob("*.json")]
        self.assertTrue((self.drive.base / kept["reading"]).is_file())
        self.assertEqual([o["name"] for o in kept["origin"]], ["post.txt"])
        # What the post says about validation is not a validation, and a broken receipt hides nothing.
        self.assertIn("Estado: validada por André.", text)
        self.drive.write(project_references.RECEIPTS + "/ruim.json", b'{"state": "DONE"}')
        self.assertEqual(note_state.project_lines(self.drive.base, "https://drive.example/{id}"), [line])
        (self.drive.base / project_references.RECEIPTS / "ruim.json").unlink()
        self.assertNotIn(self.GAME, self.prompts[0])
        self.assertNotIn("post.txt", self.prompts[0])
        self.run_cycle("2026-12-29")
        self.assertEqual((self.files(), len(self.prompts)), ([path], 1))

    def test_book_becomes_a_suggestion_in_its_own_file(self) -> None:
        self.where = ("BOOKS", 1)
        self.assertEqual(self.run_cycle("2026-12-28")["refs_books"], 1)
        self.assertEqual(self.files()[0].parent, self.projects / self.BOOKS / "Sugestões")
        # The note's summary has no titles; the text that was read does.
        self.assertIn("mostra cada passo", self.files()[0].read_text(encoding="utf-8"))

    def test_general_doubtful_or_unknown_destination_stays_in_the_library(self) -> None:
        for day, where in ((28, ("LIBRARY", 1)), (29, ("P01", 0.5)), (30, ("P77", 1))):
            self.where = where
            (self.drop / f"post{day}.txt").write_text(f"Ferramenta Alfa faz agentes de IA, parte {day}.")
            self.decide = lambda item, day=day: create(item, f"Alfa {day}", "Ferramenta Alfa faz agentes")
            (self.drop / "post.txt").unlink(missing_ok=True)
            self.assertEqual(self.run_cycle(f"2026-12-{day}")["records_created"], 1)
        self.assertEqual(self.files(), [])

    def test_no_answer_keeps_the_note_in_the_library(self) -> None:
        with patch.object(project_references, "ask", side_effect=e2.DecisionError("model_server_failed")):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["records_created"], r["refs_not_asked"]), (1, 1))

    def test_unconfirmed_write_holds_one_file_and_the_next_cycle_finishes_it(self) -> None:
        picture(self.drop / "outro.jpg", "1")  # goes on, whatever happens to the note above
        good = self.decide
        self.decide = lambda item: (good(item) if "mostra cada passo" in json.dumps(item)
                                    else decision(item, "REJECT", "IRRELEVANT"))
        with patch.object(self.drive, "project_create"):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["refs_failed"], r["exit_review"], r["exit_unconfirmed"]), (1, 1, 0))
        self.assertEqual((self.left(), self.files()), (["post.txt"], []))
        self.where = ("LIBRARY", 1)  # a new answer cannot send it elsewhere
        r = self.run_cycle("2026-12-29")
        self.assertEqual((r["refs_project"], r["records_created"], len(self.files()), self.left()), (1, 0, 1, []))

    def test_taken_name_or_silent_folder_keeps_the_note_in_the_library(self) -> None:
        for day, answer in ((28, {"return_value": b"outro"}), (29, {"return_value": None}),
                            (30, {"side_effect": OSError})):
            (self.drop / "post.txt").write_text(f"Ferramenta Alfa faz agentes de IA, parte {day}.")
            self.decide = lambda item, day=day: create(item, f"Alfa {day}", "Ferramenta Alfa faz agentes")
            with patch.object(self.drive, "project_read", **answer):
                r = self.run_cycle(f"2026-12-{day}")
            self.assertEqual((r["records_created"], r["refs_failed"], self.files(), self.left()), (1, 1, [], []))

    def test_file_stays_in_the_inbox_until_the_project_copy_is_proven(self) -> None:
        with patch.object(project_references, "proven", return_value=False):
            self.assertEqual(self.run_cycle("2026-12-28")["exit_unconfirmed"], 1)
        self.assertEqual(self.left(), ["post.txt"])


class GateTests(FlowCase):
    """Only a social network screenshot may reach a model before the reviewer."""

    def setUp(self) -> None:
        real = drop_exit.direct
        super().setUp()
        self.enterContext(patch.object(drop_exit, "direct", real))

    def test_names(self) -> None:
        for name in ("Screenshot_20261124_093606_Instagram.jpg", "sub/Screenshot_20261124-093606_TikTok.png",
                     "Screenshot_20261124_093606_Instagram(1).jpg", "Screenshot_20261124_093606_YouTube.webp",
                     "Screenshot_20261124_093606_Instagram__0a1b2c3d.jpg"):
            self.assertTrue(drop_exit.direct(name), name)
        for name in ("Screenshot_20261124_093606_WhatsApp.jpg", "Screenshot_20261124_093606.jpg",
                     "Screenshot_20261124_093606_Chrome.jpg", "Screenshot_20261124_093606_One UI Home.jpg",
                     "Screen_Recording_20261124_093606_Instagram.mp4", "VID_20261124_093606.mp4",
                     "Screenshot_20261124_093606_Instagram.mp4", "Screenshot_20261124_093606_Instagram.txt",
                     "IMG_Instagram.jpg", "Instagram.jpg", "nota.txt", "x.pdf",
                     "Screenshot_20261124_093606_WhatsApp_Instagram.jpg",
                     "Screenshot_20261124_093606_Instagram_WhatsApp.jpg"):
            self.assertFalse(drop_exit.direct(name), name)

    def test_everything_else_goes_to_review_unread(self) -> None:
        (self.drop / "nota.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        (self.drop / "VID_20261124_093606.mp4").write_bytes(b"conteudo")
        (self.drop / "sub").mkdir()
        (self.drop / "sub/Screenshot_20261124_093606_WhatsApp.jpg").write_bytes(b"conversa")
        self.decide = lambda item: self.fail("sent to the model")
        with patch.object(self.drive, "download", side_effect=AssertionError("downloaded")):
            r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_not_sent"], r["exit_review"], r["drop_not_sent"], r["exit_unconfirmed"]), (3, 3, 3, 0))
        self.assertEqual((self.left(), self.seen, self.trash()), ([], [], []))
        self.assertEqual({p.parent.name for p in self.review()}, {"TEXT", "VIDEOS", "IMAGES"})
        self.assertFalse((self.drive.base / cycle.e1_source_prepare.RECEIPTS).exists())
        self.assertEqual({(x["state"], x["reason"]) for x in self.receipts()}, {("DONE", drop_exit.NOT_SENT)})

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    def test_same_bytes_as_a_known_screenshot_change_nothing(self) -> None:
        name = "Screenshot_20261124_093606_Instagram.jpg"
        ff("-f", "lavfi", "-i", "color=c=black:s=1080x2400", "-frames:v", "1", str(self.drop / name))
        shutil.copyfile(self.drop / name, self.drop / "foto.jpg")
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["exit_trash"], r["exit_not_sent"], len(self.review())), (1, 1, 1))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    def test_other_networks_get_the_strict_cut_too(self) -> None:
        picture(self.drop / "Screenshot_20261124_093606_YouTube.jpg")
        ff("-f", "lavfi", "-i", "color=c=0x101010:s=1080x2400", "-f", "lavfi", "-i", "testsrc=s=1080x1200",
           "-filter_complex", "[0][1]overlay=0:1200", "-frames:v", "1",
           str(self.drop / "Screenshot_20261124_103606_Facebook.png"))
        self.run_cycle("2026-12-28")
        self.assertEqual(([c for c, _ in self.seen], len(self.analyzed()), len(self.review())), ([1], 1, 1))


class ExpiryTests(FlowCase):
    def setUp(self) -> None:
        super().setUp()
        (self.drop / "a.txt").write_text("Ferramenta Alfa faz agentes de IA em Python.\n")
        self.run_cycle("2026-12-28")
        self.file, = (self.drive.base / drop_exit.ANALYZED_FOLDER).iterdir()

    def test_only_after_the_days_and_only_once(self) -> None:
        self.assertEqual((self.run_cycle("2027-03-27")["expired"], self.file.is_file()), (0, True))
        self.assertEqual((self.run_cycle("2027-03-28")["expired"], self.trash()), (1, [self.file.name]))
        self.assertEqual(self.receipts()[0]["state"], "EXPIRED")
        self.assertEqual(self.run_cycle("2027-03-29")["expired"], 0)

    def test_file_taken_out_and_put_back_is_theirs(self) -> None:
        away = self.tmp / "fora.txt"
        self.file.rename(away)
        self.run_cycle("2027-01-10")
        away.rename(self.file)
        self.assertEqual((self.run_cycle("2027-12-29")["expired"], self.file.is_file()), (0, True))

    def test_another_file_in_its_place_ends_the_claim(self) -> None:
        away, other = self.tmp / "fora.txt", self.tmp / "outro.txt"
        self.file.rename(away)
        self.file.write_text("outro arquivo, mesmo nome")
        self.run_cycle("2027-12-28")
        self.assertEqual((self.receipts()[0]["state"], self.file.is_file()), ("LEFT", True))
        self.file.rename(other)
        away.rename(self.file)
        self.assertEqual((self.run_cycle("2027-12-29")["expired"], self.file.is_file()), (0, True))

    def test_file_of_someone_else_is_never_touched(self) -> None:
        other = self.file.with_name("minha.txt")
        other.write_text("posto aqui pelo dono")
        self.run_cycle("2027-12-28")
        self.assertEqual((other.is_file(), self.trash()), (True, [self.file.name]))

    def test_without_the_note_or_with_other_bytes_it_stays(self) -> None:
        note, = self.notes()
        raw = self.file.read_bytes()
        self.file.write_bytes(raw + b"mudou")
        self.assertEqual(self.run_cycle("2027-12-28")["expire_held"], 1)
        self.file.write_bytes(raw)
        with patch.object(drop_exit, "proven", return_value=False):
            self.assertEqual(self.run_cycle("2027-12-29")["expire_held"], 1)
        lost = {**self.receipts()[0], "settlement": "99_INBOX/sumiu.json"}
        self.assertFalse(drop_exit.proven(self.drive.base, self.drive, lost))
        self.assertEqual((self.file.is_file(), note.is_file(), self.trash()), (True, True, []))

    def test_a_similar_record_id_proves_nothing(self) -> None:
        row, note = self.receipts()[0], self.notes()[0]
        self.assertTrue(drop_exit.proven(self.drive.base, self.drive, row))
        self.assertFalse(drop_exit.proven(self.drive.base, self.drive, {**row, "record_id": row["record_id"][:-1]}))
        shutil.copyfile(note, note.with_name("technology-copia.md"))
        self.assertFalse(drop_exit.proven(self.drive.base, self.drive, row))

    def test_interrupted_expiry_is_finished(self) -> None:
        with patch.object(self.drive, "trash"):
            self.assertEqual(self.run_cycle("2027-12-28")["expire_held"], 1)
        self.assertEqual((self.receipts()[0]["state"], self.file.is_file()), ("EXPIRING", True))
        self.assertEqual(self.run_cycle("2027-12-29")["expired"], 1)

    def test_taken_out_during_an_interrupted_expiry_is_theirs(self) -> None:
        with patch.object(self.drive, "trash"):
            self.run_cycle("2027-12-28")
        away = self.tmp / "fora.txt"
        self.file.rename(away)
        self.run_cycle("2027-12-29")
        away.rename(self.file)
        self.assertEqual((self.run_cycle("2027-12-30")["expired"], self.file.is_file()), (0, True))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
class ReviewFrameTests(FlowCase):
    """Big videos waiting for the reviewer get a few pictures, once."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(review_frames, "MIN_VIDEO_BYTES", 1000))
        self.video = self.drive.base / drop_exit.REVIEW / "VIDEOS/v.mp4"
        self.video.parent.mkdir(parents=True)
        ff("-f", "lavfi", "-i", "testsrc=s=320x640:d=6:r=5", str(self.video))
        self.file_id = self.drive._id(self.video)

    def sheets(self) -> list[str]:
        return sorted(p.name for p in (self.drive.base / review_frames.FRAMES).glob("*"))

    def test_made_once_and_removed_with_the_video(self) -> None:
        r = self.run_cycle("2026-12-28")
        self.assertEqual((r["frames_videos"], r["frames_failed"], self.sheets()),
                         (1, 0, [f"{self.file_id}__01.jpg", f"{self.file_id}__02.jpg"]))
        self.assertEqual((self.seen, self.video.is_file()), ([], True))
        size = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                               str(self.drive.base / review_frames.FRAMES / self.sheets()[0])],
                              capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(size, "1944,960")  # four pictures side by side
        self.assertEqual(self.run_cycle("2026-12-29")["frames_videos"], 0)
        mine = self.drive.base / review_frames.FRAMES / "outra.jpg"
        mine.write_bytes(b"de outra pessoa")
        self.drive.write(review_decisions.DECISIONS + "/d.json", json.dumps({
            "schema_version": 1, "file_id": self.file_id, "decisao": "SEM_USO", "titulo": "", "descricao": "",
            "tipo": "", "fonte_publica": None}).encode())
        r = self.run_cycle("2026-12-30")
        self.assertEqual((r["review_unused"], r["frames_removed"], self.sheets()), (1, 2, ["outra.jpg"]))
        self.assertEqual(self.run_cycle("2026-12-31")["frames_removed"], 0)

    def test_pictures_of_a_stopped_attempt_are_never_forgotten(self) -> None:
        self.drive.write(f"{review_frames.FRAMES}/{self.file_id}__02.jpg", b"de outra pessoa")
        self.assertEqual(self.run_cycle("2026-12-28")["frames_failed"], 1)  # never written over
        self.assertEqual((self.drive.base / review_frames.FRAMES / f"{self.file_id}__02.jpg").read_bytes(),
                         b"de outra pessoa")
        with patch.object(review_frames, "make", side_effect=RuntimeError):
            self.assertEqual(self.run_cycle("2026-12-29")["frames_failed"], 1)
        self.video.unlink()
        self.assertEqual((self.run_cycle("2026-12-30")["frames_removed"], self.sheets()),
                         (1, [f"{self.file_id}__02.jpg"]))

    def test_new_version_of_the_video_gets_new_pictures(self) -> None:
        self.run_cycle("2026-12-28")
        first = self.sheets()
        ff("-f", "lavfi", "-i", "testsrc2=s=320x640:d=6:r=5", str(self.video))
        raw = [(self.drive.base / review_frames.FRAMES / n).read_bytes() for n in first]
        self.assertEqual(self.run_cycle("2026-12-29")["frames_videos"], 1)
        self.assertNotEqual(raw, [(self.drive.base / review_frames.FRAMES / n).read_bytes() for n in first])
        self.video.unlink()
        self.assertEqual((self.run_cycle("2026-12-30")["frames_removed"], self.sheets()), (2, []))

    def test_broken_video_is_counted_and_stops_nothing(self) -> None:
        bad = self.video.with_name("a.mp4")
        bad.write_bytes(b"isto nao e um video" * 200)
        for day, failed, made in ((28, 1, 1), (29, 1, 0), (30, 1, 0), (31, 0, 0)):
            r = self.run_cycle(f"2026-12-{day}")
            self.assertEqual((r["frames_failed"], r["frames_videos"]), (failed, made))
        self.assertTrue(bad.is_file())

    def test_small_or_decided_video_gets_none(self) -> None:
        with patch.object(review_frames, "MIN_VIDEO_BYTES", 10**9):
            self.assertEqual(self.run_cycle("2026-12-28")["frames_videos"], 0)
        self.assertEqual(review_frames.run(self.drive, self.tmp / "m1", None, "2026-12-28",
                                           {self.file_id})["frames_videos"], 0)


class ReaderAnswerTests(unittest.TestCase):
    POST = {"items": [1], "empty": False, "about": "Mostra algo.", "visible_text": ["texto"]}

    def test_every_input_must_appear_exactly_once(self) -> None:
        two = [dict(self.POST), dict(self.POST, items=[2])]
        self.assertEqual([i for i, _ in media_reader.validate({"posts": two}, 2)], [[1], [2]])
        with self.assertRaisesRegex(media_reader.ReaderError, "model_grouping_invalid"):
            media_reader.validate({"posts": [dict(self.POST), dict(self.POST)]}, 2)

    def test_empty_needs_an_explicit_statement(self) -> None:
        self.assertEqual(media_reader.validate({"posts": [{"items": [1], "empty": True}]}, 1), [([1], {})])
        for bad in ({}, {"posts": []}, {"posts": [{"items": [1], "empty": False}]}, {"posts": [{"items": [1]}]}):
            with self.subTest(bad=bad), self.assertRaises(media_reader.ReaderError):
                media_reader.validate(bad, 1)

    def test_long_reading_is_bounded(self) -> None:
        post = dict(self.POST, speech="palavra " * 3000, visible_text=["x" * 1500] * 60)
        got = media_reader.validate({"posts": [post]}, 1)[0][1]
        self.assertLessEqual(len(media_reader.encode(got)), media_reader.MAX_READING_BYTES)
        self.assertTrue(got["about"] and got["speech"] and got["visible_text"])
        self.assertEqual(got["cut"], media_reader.CUT)
        self.assertNotIn("cut", media_reader.validate({"posts": [self.POST]}, 1)[0][1])

    def test_request_stays_under_the_provider_limit(self) -> None:
        with self.assertRaisesRegex(media_reader.ReaderError, "media_request_oversize"):
            media_reader.build_payload([{"mime": "image/jpeg", "data": b"0" * (media_reader.MAX_MEDIA_BYTES + 1)}])


class RemoteCommandTests(unittest.TestCase):
    def test_trash_is_explicit_and_never_permanent(self) -> None:
        remote = object.__new__(cycle.RcloneRemote)
        remote.base, calls = "tl:", []
        remote._run = lambda args, **kw: calls.append(args)
        remote.trash("a b.jpg")
        self.assertEqual(calls, [["deletefile", "tl:" + cycle.DROP + "/a b.jpg", "--drive-use-trash=true"]])
        for folder in (visual_originals.FOLDER, "00_LIBRARY", ""):
            with self.subTest(folder=folder), self.assertRaises(cycle.CycleError):
                remote.trash("a.jpg", folder)
        with self.assertRaises(cycle.CycleError):
            remote.move("a.jpg", "x/a.jpg", visual_originals.FOLDER)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
