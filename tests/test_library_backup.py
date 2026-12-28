"""The weekly copy of the notes, against a real local git repository."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import library_backup as backup  # noqa: E402


OWN = "# Nota\n\n## ORIGEM\n\n- a.jpg\n- Nota criada pelo ciclo da Technology Library. Estado: automática.\n".encode()


class FakeDrive:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.projects: dict[tuple[str, str], object] = {}
        self.hashes: dict[tuple[str, str], str] = {}
        self.silent: set[str] = set()
        self.opened: list[str] = []
        self.ids: dict[tuple[str, str], str] = {}  # a renamed file keeps its ID

    def list_sources(self, folder: str) -> list[dict]:
        return [{"path": n[len(folder) + 1:], "size": len(r), "sha256": hashlib.sha256(r).hexdigest()}
                for n, r in self.files.items() if n.startswith(folder + "/")]

    def read(self, name: str):
        return self.files.get(name, False)

    def project_list(self, folder: str):
        if folder in self.silent:
            return None
        return [{"name": p.split("/")[1], "id": self.ids.get((f, p), f"id:{f}:{p}"), "size": len(r),
                 "sha256": self.hashes[(f, p)] if (f, p) in self.hashes else hashlib.sha256(r).hexdigest()}
                for (f, p), r in self.projects.items()
                if f == folder and p.count("/") == 1 and p.startswith("Referências/") and p.endswith(".md")]

    def by_id(self, file_id: str):
        found = next(k for k in self.projects if self.ids.get(k, "id:" + ":".join(k)) == file_id)
        self.opened.append(found[1])
        return self.projects[found]


def kept(name: str, folder: str = "folder", path: str = "") -> str:
    """The name in the copy."""
    short = hashlib.sha256(f"id:{folder}:Referências/{path or name}.md".encode()).hexdigest()[:12]
    return f"Referências/P08/{name} [{short}].md"


class BackupTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.bare = self.base / "copy.git"
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(self.bare)], check=True)
        self.repository = backup.Repository(str(self.bare), dict(os.environ))
        self.drive = FakeDrive()
        self.drive.files = {
            "00_LIBRARY/MASTER_INDEX.md": b"# index\r\nmixed\n",
            "00_LIBRARY/A/tool.md": "# Nota é assim\n".encode(),
            "00_LIBRARY/A/picture.png": b"\x89PNG",
            "99_INBOX/DROP_HERE/private.md": b"never",
        }
        self.receipt("a", "P08", "Referências/Nota.md")
        self.drive.projects[("folder", "Referências/Nota.md")] = OWN

    def receipt(self, name: str, key: str, path: str, state: str = "DONE",
                folder: str = "folder") -> None:
        self.drive.files[f"{backup.RECEIPTS}/{name}.json"] = json.dumps(
            {"key": key, "path": path, "folder_id": folder, "state": state, "text": "x"}).encode()

    def copy(self) -> set[str]:
        out = subprocess.run(["git", "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "main"],
                             cwd=self.bare, capture_output=True, check=True).stdout.decode("utf-8")
        return set(out.split("\n")) - {""}

    def test_only_notes_are_copied_and_restored_byte_for_byte(self) -> None:
        self.receipt("b", "BOOKS", "Sugestões/Livro.md")
        self.receipt("c", "P01", "Referências/Pendente.md", "PLANNED")
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual(counts, {"library": 2, "projects": 1, "foreign": 0, "too_big": 0, "changed": 1, "restored": 5})
        self.assertEqual(self.copy(), {".gitattributes", "LEIA-ME.md", "00_LIBRARY/MASTER_INDEX.md",
                                       "00_LIBRARY/A/tool.md", kept("Nota")})
        self.assertEqual(backup.backup(self.drive, self.repository, "2027-01-04")["changed"], 0)

    def test_other_files_and_subfolders_are_left_out(self) -> None:
        self.receipt("b", "P08", "Referências/Original.pdf")
        self.receipt("c", "P08", "Referências/Sub/Nota.md")
        self.drive.projects[("folder", "Referências/Original.pdf")] = b"%PDF"
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["projects"], 1)

    def test_same_name_and_text_in_two_folders_keeps_both_under_fixed_names(self) -> None:
        self.receipt("b", "P08", "Referências/Nota.md", folder="other")
        self.drive.projects[("other", "Referências/Nota.md")] = OWN
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["projects"], 2)
        self.assertLessEqual({kept("Nota"), kept("Nota", "other")}, self.copy())

    def move(self, old: str, new: str, raw: bytes) -> None:
        del self.drive.projects[("folder", old)]
        self.drive.projects[("folder", new)] = raw
        self.drive.ids[("folder", new)] = f"id:folder:{old}"

    def test_renamed_note_keeps_its_mark_and_its_later_edits_are_copied(self) -> None:
        backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertIn(kept("Nota"), self.copy())
        # Also without the ORIGEM section: the mark in the copy tells it is a note.
        self.move("Referências/Nota.md", "Referências/Outro nome.md", b"# Texto do dono\n")
        self.assertEqual(backup.backup(self.drive, self.repository, "2027-01-04")["projects"], 1)
        self.assertIn(kept("Outro nome", path="Nota"), self.copy())
        self.assertNotIn(kept("Nota"), self.copy())

    def test_note_edited_before_the_first_copy_is_told_by_the_id_in_its_name(self) -> None:
        self.receipt("4f324939d5d4", "P08", "Referências/Alfa (4f324939).md")
        self.drive.projects = {("folder", "Referências/Alfa (4f324939).md"): b"# Texto do dono\n",
                               ("folder", "Referências/Cópia de Alfa (4f324939).md"): b"# private\n"}
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual((counts["projects"], counts["foreign"]), (1, 1))
        self.assertIn(kept("Alfa (4f324939)"), self.copy())

    def test_file_too_big_to_be_read_is_said_and_never_stops_the_others(self) -> None:
        self.drive.projects[("folder", "Referências/Renomeada.md")] = OWN + b"x" * backup.MAX_FILE_BYTES
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual((counts["library"], counts["projects"], counts["too_big"]), (2, 1, 1))
        self.assertEqual(self.drive.opened, ["Referências/Nota.md"])  # it is not even read
        for too_big, said, code in ((1, "status=INCOMPLETE", 1), (0, "status=OK", 0)):
            with patch.dict(os.environ, {"TL_BACKUP_REPO": "a/b", "TL_BACKUP_DEPLOY_KEY": "test"}), \
                    patch.object(backup, "backup", return_value={"too_big": too_big}), \
                    patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(backup.main(), code)
            self.assertIn(said, out.getvalue())

    def test_two_library_files_under_one_name_are_both_kept(self) -> None:
        real = self.drive.list_sources
        texts = {"one": b"# um\n", "two": b"# dois\n"}
        self.drive.list_sources = lambda folder: real(folder) + [
            {"path": "A/dup.md", "size": len(r), "sha256": None, "id": i} for i, r in texts.items()
            if folder == backup.LIBRARY]
        self.drive.by_id = lambda i: texts.get(i, OWN)
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["library"], 4)
        self.assertEqual(len([n for n in self.copy() if n.startswith("00_LIBRARY/A/dup [")]), 2)

    def test_a_name_never_takes_the_place_of_another(self) -> None:
        self.test_two_library_files_under_one_name_are_both_kept()
        self.drive.files[f"00_LIBRARY/A/dup [{backup.code('one')}].md"] = b"# outra\n"
        with self.assertRaisesRegex(backup.BackupError, "name_collision"):
            backup.backup(self.drive, self.repository, "2027-01-04")

    def test_long_library_name_without_a_hash_is_read_by_its_id(self) -> None:
        real, raw = self.drive.list_sources, b"# x\n"
        self.drive.list_sources = lambda folder: real(folder) + [
            {"path": "ã" * 140 + ".md", "size": len(raw), "sha256": None, "id": "long"}] * (folder == backup.LIBRARY)
        self.drive.by_id = lambda i: raw if i == "long" else OWN
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["library"], 3)

    def test_example_of_a_note_in_a_file_of_the_owner_is_not_a_note(self) -> None:
        for mark in (b"```", b"~~~"):
            self.drive.projects = {("folder", "Referências/Meu.md"): b"# Meu\n\n" + mark + b"\n" + OWN + mark + b"\n"}
            counts = backup.backup(self.drive, self.repository, "2026-12-28")
            self.assertEqual((counts["projects"], counts["foreign"]), (0, 1))

    def test_big_library_note_is_said_and_never_stops_the_others(self) -> None:
        self.drive.files["00_LIBRARY/A/big.md"] = b"x" * (backup.MAX_FILE_BYTES + 1)
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual((counts["library"], counts["projects"], counts["too_big"]), (2, 1, 1))

    def test_folder_that_became_a_file_is_copied(self) -> None:
        self.drive.files["00_LIBRARY/X.md/note.md"] = b"# x\n"
        backup.backup(self.drive, self.repository, "2026-12-28")
        self.drive.files["00_LIBRARY/X.md"] = self.drive.files.pop("00_LIBRARY/X.md/note.md")
        self.assertEqual(backup.backup(self.drive, self.repository, "2027-01-04")["library"], 3)
        self.assertIn("00_LIBRARY/X.md", self.copy())

    def test_receipts_under_one_name_are_told_apart(self) -> None:
        self.receipt("b", "P09", "Referências/Nota.md", folder="other")
        self.drive.projects[("other", "Referências/Nota.md")] = OWN
        real, second = self.drive.list_sources, self.drive.files.pop(f"{backup.RECEIPTS}/b.json")
        first, by_id = self.drive.files[f"{backup.RECEIPTS}/a.json"], self.drive.by_id
        texts = {"one": first, "two": second}
        self.drive.list_sources = lambda folder: real(folder) if folder != backup.RECEIPTS else [
            {"path": "a.json", "size": len(r), "sha256": None, "id": i} for i, r in texts.items()]
        self.drive.by_id = lambda i: texts[i] if i in texts else by_id(i)
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["projects"], 2)

    def test_two_folders_of_one_name_are_both_listed(self) -> None:
        drive = backup.Drive("tl:")
        def run(args, **_):
            place = args[-1]
            rows = ([{"Name": "Referências", "ID": i} for i in ("one", "two")] if place == "folder" else
                    [{"Name": f"{place}.md", "ID": "id-" + place, "Size": 1}] if place in ("one", "two") else [])
            return subprocess.CompletedProcess(args, 0, json.dumps(rows).encode(), b"")
        drive._run = run
        self.assertEqual([r["name"] for r in drive.project_list("folder")], ["one.md", "two.md"])

    def test_long_library_name_fits(self) -> None:
        for end in "ab":
            self.drive.files["00_LIBRARY/A/" + "ã" * 140 + end + ".md"] = b"# x\n"
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["library"], 4)
        self.assertLessEqual(max(len(n.rsplit("/", 1)[-1].encode()) for n in self.copy()), 255)

    def test_note_without_a_hash_must_be_read_twice_the_same(self) -> None:
        self.drive.hashes[("folder", "Referências/Nota.md")] = None
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["projects"], 1)
        reads = iter([OWN, OWN.replace(b"a.jpg", b"b.jpg")])
        self.drive.by_id = lambda i: next(reads)
        with self.assertRaisesRegex(backup.BackupError, "project_note_not_read"):
            backup.backup(self.drive, self.repository, "2027-01-04")

    def test_big_notes_are_copied_too(self) -> None:
        big = b"x" * (2 * 1024 * 1024)
        self.drive.files["00_LIBRARY/A/tool.md"] = big
        self.drive.projects = {("folder", "Referências/Renomeada.md"): OWN + big}
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual((counts["library"], counts["projects"]), (2, 1))

    def test_note_that_left_and_came_back_edited_and_big_is_copied(self) -> None:
        note = ("folder", "Referências/Nota.md")
        backup.backup(self.drive, self.repository, "2026-12-28")
        del self.drive.projects[note]
        self.assertEqual(backup.backup(self.drive, self.repository, "2027-01-04")["projects"], 0)
        self.drive.projects[note] = b"x" * (backup.MAX_FILE_BYTES + 1)
        self.assertEqual(backup.backup(self.drive, self.repository, "2027-01-11")["projects"], 1)
        self.assertIn(kept("Nota"), self.copy())

    def test_file_put_in_the_place_of_a_note_is_not_the_note(self) -> None:
        backup.backup(self.drive, self.repository, "2026-12-28")
        self.drive.projects[("folder", "Referências/Nota.md")] = b"# private\n"
        self.drive.ids[("folder", "Referências/Nota.md")] = "id:other-file"
        counts = backup.backup(self.drive, self.repository, "2027-01-04")
        self.assertEqual((counts["projects"], counts["foreign"]), (0, 1))

    def test_long_name_still_fits(self) -> None:
        name = "Referências/" + "ã" * 120 + ".md"
        self.drive.projects = {("folder", name): OWN}
        self.assertEqual(backup.backup(self.drive, self.repository, "2026-12-28")["projects"], 1)
        self.assertLessEqual(max(len(n.rsplit("/", 1)[-1].encode()) for n in self.copy()), 255)

    def test_file_of_the_owner_is_never_copied(self) -> None:
        quoted = b"# private\n\nEla diz: - Nota criada pelo ciclo da Technology Library.\n\n## ORIGEM\n\nminha\n"
        self.drive.projects = {("folder", "Referências/Nota.md"): quoted}
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual((counts["projects"], counts["foreign"]), (0, 1))
        self.assertFalse([n for n in self.copy() if n.startswith("Referências/")])

    def test_a_note_cut_in_the_middle_is_refused(self) -> None:
        self.drive.hashes[("folder", "Referências/Nota.md")] = "0" * 64
        with self.assertRaisesRegex(backup.BackupError, "^project_note_not_read$"):
            backup.backup(self.drive, self.repository, "2026-12-28")

    def test_deleted_note_stays_in_the_history(self) -> None:
        backup.backup(self.drive, self.repository, "2026-12-28")
        del self.drive.files["00_LIBRARY/A/tool.md"]
        backup.backup(self.drive, self.repository, "2027-01-04")
        self.assertNotIn("00_LIBRARY/A/tool.md", self.copy())
        old = subprocess.run(["git", "show", "main~1:00_LIBRARY/A/tool.md"], cwd=self.bare, capture_output=True)
        self.assertEqual(old.stdout.decode("utf-8"), "# Nota é assim\n")

    def test_what_is_not_whole_changes_nothing(self) -> None:
        backup.backup(self.drive, self.repository, "2026-12-28")
        before = self.copy()
        self.drive.silent = {"folder"}
        with self.assertRaisesRegex(backup.BackupError, "^project_folder_silent$"):
            backup.backup(self.drive, self.repository, "2027-01-04")
        self.drive.files = {}
        with self.assertRaisesRegex(backup.BackupError, "^library_empty$"):
            backup.backup(self.drive, self.repository, "2027-01-04")
        self.assertEqual(self.copy(), before)

    def test_a_copy_that_differs_is_reported(self) -> None:
        real = backup.restored
        self.addCleanup(setattr, backup, "restored", real)
        backup.restored = lambda folder: {**real(folder), "00_LIBRARY/A/tool.md": "0"}
        with self.assertRaisesRegex(backup.BackupError, "^restore_differs$"):
            backup.backup(self.drive, self.repository, "2026-12-28")

    def test_strange_paths_are_refused(self) -> None:
        for path in ("../x.md", "/x.md", "a/.git/x.md", "a/.GIT/x.md", "a\\b.md", ""):
            with self.assertRaises(backup.BackupError):
                backup.safe(path)


class DriveCommandTests(unittest.TestCase):
    def drive(self, answers: dict[str, tuple[int, bytes]]) -> backup.Drive:
        drive = backup.Drive("tl:")

        def run(args, data=None, timeout=120):
            code, out = answers[" ".join(args[:2]) + ("" if args[0] == "backend" else args[-1])]
            if args[:2] == ["backend", "copyid"] and code == 0:
                Path(args[4]).write_bytes(out)
            return subprocess.CompletedProcess(args, code, out, b"")
        drive._run = run
        return drive

    def test_only_md_files_are_listed_and_a_silent_folder_is_told_apart(self) -> None:
        top = json.dumps([{"Name": "Referências", "ID": "r"}, {"Name": "Outra", "ID": "o"}]).encode()
        rows = json.dumps([{"Name": "a.md", "ID": "1", "Size": 2, "Hashes": {"sha256": "h"}},
                           {"Name": "b.md", "ID": "2", "Size": 3}, {"Name": "c.pdf", "ID": "3", "Size": 4}]).encode()
        listed = self.drive({"lsjson tl:f": (0, top), "lsjson tl:r": (0, rows)}).project_list("f")
        self.assertEqual([(r["name"], r["id"], r["sha256"]) for r in listed], [("a.md", "1", "h"), ("b.md", "2", None)])
        self.assertEqual(self.drive({"lsjson tl:f": (0, b"[]")}).project_list("f"), [])
        self.assertIsNone(self.drive({"lsjson tl:f": (1, b"")}).project_list("f"))
        self.assertIsNone(self.drive({"lsjson tl:f": (0, top), "lsjson tl:r": (1, b"")}).project_list("f"))

    def test_a_file_is_read_by_its_id(self) -> None:
        self.assertEqual(self.drive({"backend copyid": (0, b"ok")}).by_id("1"), b"ok")
        self.assertIsNone(self.drive({"backend copyid": (1, b"")}).by_id("1"))


if __name__ == "__main__":
    unittest.main()
