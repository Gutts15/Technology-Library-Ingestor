#!/usr/bin/env python3
"""Weekly copy of the text of the notes to a private git repository.

Copies the .md files of 00_LIBRARY and the cycle's own notes in the "Referências"
folders, and nothing else: no originals, no receipts, no Google Docs. Drive is only
read. A note deleted on Drive leaves the newest copy but stays in the git history.

Every run ends with a restore: the repository is cloned again, into an empty
folder, and each file is compared with the SHA-256 that Drive reports. Prints
counts and fixed codes only; the project folders go by their neutral keys.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from e123_cloud_cycle import CycleError, RcloneRemote  # noqa: E402
from project_references import KEY, PROJECT_FOLDER, RECEIPTS  # noqa: E402

LIBRARY = "00_LIBRARY"
OWN = {".gitattributes": b"* -text\n", "LEIA-ME.md": (
    "# Cópia das notas da Technology Library\n\n"
    "Feita toda semana, só com o texto das notas. A biblioteca de verdade fica no Google Drive.\n\n"
    "- Para recuperar uma nota: abra o arquivo aqui e copie o texto de volta para o Drive.\n"
    "- Para recuperar uma nota apagada ou uma versão antiga: veja o histórico (\"Commits\").\n").encode("utf-8")}
# The section the cycle writes at the end of each note of a project folder.
OWN_NOTE = re.compile(r"(?m)^## ORIGEM[ \t]*$(?:\n(?!#).*)*\n- Nota criada pelo ciclo da Technology Library\.")
FENCED = re.compile(r"(?ms)^(```|~~~).*?^\1[`~]*[ \t]*$")  # an example of a note is not a note
COPIED = re.compile(r"^" + PROJECT_FOLDER + r"/.* \[([0-9a-f]{12})\]\.md$")
MAX_FILES, MAX_FILE_BYTES = 5000, 16 * 1024 * 1024
SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# Published by GitHub at https://api.github.com/meta
GITHUB_HOST = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n"


class BackupError(Exception):
    pass


class Drive(RcloneRemote):
    """The cycle's own connection, plus two ways to read the folder of a project."""

    def project_list(self, folder_id: str) -> list[dict[str, Any]] | None:
        """The .md files straight in "Referências"; None when the project folder does not answer."""
        start = ["--files-only", "--drive-skip-gdocs", "--hash", "--hash-type", "sha256",
                 "--drive-root-folder-id"]
        try:
            top = self._run(["lsjson", "tl:", "--dirs-only", "--drive-root-folder-id", folder_id])
            if top.returncode != 0:
                return None
            out = []
            for place in [r["ID"] for r in json.loads(top.stdout or b"[]") if r["Name"] == PROJECT_FOLDER]:
                listed = self._run(["lsjson", "tl:", *start, place])  # by ID: two folders may share the name
                if listed.returncode != 0:
                    return None
                out += [{"name": r["Name"], "id": r["ID"], "size": r["Size"],
                         "sha256": (r.get("Hashes") or {}).get("sha256")}
                        for r in json.loads(listed.stdout or b"[]") if r["Name"].endswith(".md")]
            return out
        except (ValueError, KeyError, TypeError):
            return None

    def by_id(self, file_id: str) -> bytes | None:
        """One exact file, whatever its name is now."""
        with tempfile.TemporaryDirectory(prefix="tl-note-") as temp:
            target = Path(temp) / "note.md"
            got = self._run(["backend", "copyid", "tl:", file_id, str(target)])
            return target.read_bytes() if got.returncode == 0 and target.is_file() else None


def safe(path: str) -> str:
    parts = PurePosixPath(path).parts
    if not parts or path.startswith("/") or "\\" in path or "\n" in path or any(
            p == ".." or p.casefold() == ".git" for p in parts):
        raise BackupError("path_refused")
    return "/".join(fit(p) for p in parts)


def fit(name: str) -> str:
    """File names end at 255 bytes; a longer one is cut and marked, so that two never become one."""
    raw = name.encode("utf-8")
    if len(raw) <= 255:
        return name
    end = ".md" if name.endswith(".md") else ""
    return raw[:200].decode("utf-8", "ignore") + f" [{hashlib.sha256(raw).hexdigest()[:12]}]" + end


def library_notes(remote: Any) -> tuple[dict[str, bytes], int]:
    """The notes, and how many files were too big to be copied."""
    rows = [r for r in remote.list_sources(LIBRARY) if r["path"].endswith(".md")]
    if not rows:
        raise BackupError("library_empty")  # never a reason to empty the copy
    if len(rows) > MAX_FILES:
        raise BackupError("library_too_big")
    out, names = {}, [r["path"] for r in rows]
    fits = [r for r in rows if r["size"] <= MAX_FILE_BYTES]
    for row in fits:
        name = f"{LIBRARY}/{row['path']}"
        if row["sha256"] and names.count(row["path"]) == 1:
            raw = remote.read(name)
            if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise BackupError("note_not_read")
        else:  # no hash on Drive, or two files under one name: read by its ID, and both are kept
            raw = exact(remote, row, "note_not_read")
            if names.count(row["path"]) > 1:
                name = f"{name[:-3]} [{code(row['id'])}].md"
        if safe(name) in out:
            raise BackupError("name_collision")  # one would take the place of the other
        out[safe(name)] = raw
    return out, len(rows) - len(fits)


def exact(remote: Any, row: dict[str, Any], error: str) -> bytes:
    """One file by its ID, as Drive describes it; without a hash there, two readings must agree."""
    raw = remote.by_id(row["id"]) if row["id"] else None
    if raw is None or len(raw) != row["size"] or (
            hashlib.sha256(raw).hexdigest() != row["sha256"] if row["sha256"] else remote.by_id(row["id"]) != raw):
        raise BackupError(error)
    return raw


def project_folders(remote: Any) -> tuple[dict[str, str], set[tuple[str, str]]]:
    """Drive folder -> neutral key, where the cycle has put notes, and the exact names with its ID."""
    folders, named = {}, set()
    rows = remote.list_sources(RECEIPTS)
    names = [r["path"] for r in rows]
    for row in rows:
        twin = names.count(row["path"]) > 1  # told apart by their IDs only
        raw = exact(remote, row, "receipt_not_read") if twin else remote.read(f"{RECEIPTS}/{row['path']}")
        if not isinstance(raw, bytes):
            raise BackupError("receipt_not_read")
        try:
            note = json.loads(raw)
            parts = note["path"].split("/")
            if (note["state"] == "DONE" and KEY.fullmatch(note["key"]) and len(parts) == 2
                    and parts[0] == PROJECT_FOLDER and parts[1].endswith(".md")):
                folders[note["folder_id"]] = note["key"]
                if f"({row['path'][:8]})" in parts[1]:  # "Alfa (4f324939).md"
                    named.add((note["folder_id"], parts[1]))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise BackupError("receipt_invalid") from None
    return folders, named


def code(file_id: str) -> str:
    """Fixed mark of one file on Drive, whatever its name or text is."""
    return hashlib.sha256(file_id.encode("utf-8")).hexdigest()[:12]


def project_notes(remote: Any, known: set[str]) -> tuple[dict[str, bytes], int, int]:
    """The cycle's own notes, also when renamed; how many other .md files were left out, and how
    many were too big to be looked into.

    A note is told by its ORIGEM section, by the exact name the cycle gave it, with its ID,
    or by having been copied before: whatever the owner edits in it, it goes on being copied.
    """
    out, foreign, too_big = {}, 0, 0
    folders, named = project_folders(remote)
    for folder, key in folders.items():
        rows = remote.project_list(folder)
        if rows is None:
            raise BackupError("project_folder_silent")
        for row in rows:
            note = code(row["id"]) in known or (folder, row["name"]) in named
            if not note and row["size"] > MAX_FILE_BYTES:
                too_big += 1  # it may be a renamed note: the others are copied, and the run says INCOMPLETE
                continue
            raw = exact(remote, row, "project_note_not_read")
            text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
            if not note and not OWN_NOTE.search(FENCED.sub("", text)):
                foreign += 1
                continue
            # Named by the file's own ID on Drive: two notes never share a name.
            name = row["name"][:-3].encode("utf-8")[:200].decode("utf-8", "ignore")  # file names end at 255 bytes
            out[safe(f"{PROJECT_FOLDER}/{key}/{name} [{code(row['id'])}].md")] = raw
    return out, foreign, too_big


class Repository:
    def __init__(self, url: str, env: dict[str, str]) -> None:
        self.url, self.env = url, env

    def git(self, *args: str, cwd: Path | None = None) -> bytes:
        try:
            done = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args], cwd=cwd,
                                  env=self.env, capture_output=True, timeout=300, check=False)
        except (subprocess.TimeoutExpired, OSError):
            raise BackupError("git_" + args[0] + "_failed") from None
        if done.returncode != 0:
            raise BackupError("git_" + args[0] + "_failed")  # its message may name files
        return done.stdout

    def clone(self, folder: Path) -> None:
        self.git("clone", "--quiet", self.url, str(folder))

    def names(self, folder: Path) -> list[str]:
        return [n for n in self.git("ls-files", "-z", cwd=folder).decode("utf-8").split("\0") if n]

    def ever(self, folder: Path) -> list[str]:
        """Every name the copy ever had."""
        if not self.names(folder):
            return []  # a new repository has no history to ask for
        return self.git("log", "-z", "--name-only", "--format=", cwd=folder).decode("utf-8").split("\0")

    def store(self, folder: Path, files: dict[str, bytes], day: str) -> bool:
        for old in folder.iterdir():  # written anew: a folder may have become a file
            if old.name != ".git":
                shutil.rmtree(old) if old.is_dir() else old.unlink()
        for name, raw in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(raw)
        self.git("add", "--all", cwd=folder)
        if not self.git("status", "--porcelain", cwd=folder).strip():
            return False
        self.git("-c", "user.name=Technology Library", "-c", "user.email=backup@users.noreply.github.com",
                 "commit", "--quiet", "-m", f"Cópia de {day}", cwd=folder)
        self.git("push", "--quiet", "origin", "HEAD:main", cwd=folder)
        return True


def restored(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file() and ".git" not in p.relative_to(folder).parts}


def backup(remote: Any, repository: Repository, day: str) -> dict[str, int]:
    with tempfile.TemporaryDirectory(prefix="tl-backup-") as temp:
        work = Path(temp) / "work"
        repository.clone(work)
        known = {m[1] for n in repository.ever(work) if (m := COPIED.search(n))}
        library, big = library_notes(remote)
        projects, foreign, too_big = project_notes(remote, known)
        files = {**OWN, **library, **projects}
        changed = repository.store(work, files, day)
        repository.clone(Path(temp) / "restore")
        if restored(Path(temp) / "restore") != {n: hashlib.sha256(r).hexdigest() for n, r in files.items()}:
            raise BackupError("restore_differs")
    return {"library": len(library), "projects": len(projects), "foreign": foreign, "too_big": big + too_big,
            "changed": int(changed), "restored": len(files)}


def main() -> int:
    from datetime import datetime, timezone

    slug, key = os.environ.pop("TL_BACKUP_REPO", ""), os.environ.pop("TL_BACKUP_DEPLOY_KEY", "")
    if not SLUG.fullmatch(slug) or not key:
        print("library_backup status=SECRET_MISSING")
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix="tl-key-") as temp:
            (Path(temp) / "hosts").write_text(GITHUB_HOST)
            secret = Path(temp) / "key"
            secret.touch(mode=0o600)
            secret.write_text(key.strip() + "\n")
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": (
                f"ssh -i {secret} -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes "
                f"-o UserKnownHostsFile={Path(temp) / 'hosts'}")}
            counts = backup(Drive("tl:"), Repository(f"git@github.com:{slug}.git", env),
                            datetime.now(timezone.utc).date().isoformat())
    except (BackupError, CycleError) as exc:
        print("library_backup status=FAILED code=" + str(exc))
        return 1
    except Exception:  # its text could name a file
        print("library_backup status=FAILED code=unexpected")
        return 1
    status = "INCOMPLETE" if counts["too_big"] else "OK"
    print(f"library_backup status={status} " + " ".join(f"{k}={v}" for k, v in counts.items()))
    return 1 if counts["too_big"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
