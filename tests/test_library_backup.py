"""The weekly copy of the notes, against a real local git repository."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import library_backup as backup  # noqa: E402


OWN = "# Nota\n\n- Nota criada pelo ciclo da Technology Library. Estado: automática.\n".encode()


class FakeDrive:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.projects: dict[tuple[str, str], object] = {}
        self.hashes: dict[tuple[str, str], str] = {}

    def list_sources(self, folder: str) -> list[dict]:
        return [{"path": n[len(folder) + 1:], "size": len(r), "sha256": hashlib.sha256(r).hexdigest()}
                for n, r in self.files.items() if n.startswith(folder + "/")]

    def read(self, name: str):
        return self.files.get(name, False)

    def project_read(self, folder: str, path: str):
        return self.projects.get((folder, path), False)

    def project_sha256(self, folder: str, path: str):
        return self.hashes.get((folder, path)) or hashlib.sha256(self.projects[(folder, path)]).hexdigest()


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
        self.assertEqual(counts, {"library": 2, "projects": 1, "foreign": 0, "changed": 1, "restored": 5})
        self.assertEqual(self.copy(), {".gitattributes", "LEIA-ME.md", "00_LIBRARY/MASTER_INDEX.md",
                                       "00_LIBRARY/A/tool.md", "Referências/P08/Nota (a).md"})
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
        self.assertLessEqual({"Referências/P08/Nota (a).md", "Referências/P08/Nota (b).md"}, self.copy())

    def test_the_short_id_in_the_name_becomes_the_whole_id(self) -> None:
        self.receipt("4f324939d5d4", "P08", "Referências/Alfa (4f324939).md")
        self.drive.projects[("folder", "Referências/Alfa (4f324939).md")] = OWN
        backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertIn("Referências/P08/Alfa (4f324939d5d4).md", self.copy())

    def test_file_of_the_owner_under_the_name_of_a_note_is_never_copied(self) -> None:
        self.drive.projects[("folder", "Referências/Nota.md")] = b"# private notes\n"
        counts = backup.backup(self.drive, self.repository, "2026-12-28")
        self.assertEqual((counts["projects"], counts["foreign"]), (0, 1))
        self.assertNotIn("Referências/P08/Nota (a).md", self.copy())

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
        self.drive.projects[("folder", "Referências/Nota.md")] = None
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


if __name__ == "__main__":
    unittest.main()
