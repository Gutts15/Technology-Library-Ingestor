#!/usr/bin/env python3
"""Marco 3: one cloud E1 -> E2 -> E3 cycle over private Drive.

Reuses the existing, tested engines unchanged in behaviour:
  E1 prepare_sources -> E2 decide (Gemini free tier) -> E3 exercise_commit.

How it runs (GitHub Actions, no PC):
  1. Pull a bounded private mirror (00_LIBRARY, LOTES, receipts, evidence,
     recovery journals) into a temp dir OUTSIDE the git checkout.
  2. Recovery first: if the Drive lease is ACTIVE, settle or stop.
  3. Download up to 20 new DROP_HERE files. The multimodal reader (Gemini free
     tier) sees pictures and video frames, hears audio and reads the
     screenshots of one post together.
  4. Run E1/E2/E3 locally; every durable write the engines make is shipped to
     Drive synchronously and read back byte for byte. Any uncertain remote
     write stops the cycle (exit 75) WITHOUT retry, rollback or lease release.

  5. Exit (drop_exit): a source whose outcome is final and proven on Drive
     leaves DROP_HERE for "Analisados", or for TO_REVIEW when in doubt.
     Anything not analysed yet, or that failed, stays.

Only screenshots of a social network are read by the model (drop_exit.direct).
Every other file goes to TO_REVIEW without being downloaded or sent.

Single writer: workflow concurrency group + private Drive lease (Marco 2).
Logs carry counts only: no file names, IDs, paths or content.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cycle_day
import drop_exit
import e1_lote_prepare
import e1_source_prepare
import e3_commit_fixture
import e3_recovery_fixture
import note_review
import note_state
import project_references
import review_decisions
import review_frames
import visual_originals
from candidate_production_coordinator import read_state, release_prewrite_abort
from e2_gemini_decide import ANSWERS
from e1_lote_prepare import FILE_ROOT, LOTES
from e1_source_extract import CLEARED_MARK, INSTAGRAM_MARK, MAX_INPUT_BYTES
from e3_lote_state import related_paths
from e3_terminal_receipt import RECORD_COUNT_KEYS

DROP = "99_INBOX/DROP_HERE"
LEASE_DIR = "99_INBOX/CURATION/COORDINATOR"
LAST_RUN = LEASE_DIR + "/E123_LAST_RUN.json"
# Private list of the exact files (SHA-256) a person checked for private strips.
CLEARED = "99_INBOX/CURATION/PRIVATE_STRIP_CLEARED.json"
MIRROR_FILTER = [
    "+ /00_LIBRARY/**",
    "+ /" + LOTES + "/**",
    "+ /" + e1_source_prepare.RECEIPTS + "/**",
    "+ /" + FILE_ROOT + "/**",
    "+ /99_INBOX/CANDIDATES/PRODUCTION_RECOVERY/**",
    "+ /" + e1_source_prepare.ATTEMPTS + "/**",
    "+ /" + drop_exit.EXITS + "/**",
    "+ /" + review_decisions.RECEIPTS + "/**",
    "+ /" + project_references.RECEIPTS + "/**",
    "+ /" + review_frames.RECEIPTS + "/**",
    "+ /" + note_review.RECEIPTS + "/**",
    "+ /" + note_state.VALIDATIONS + "/**",
    "+ /" + ANSWERS + "/**",
    "+ /99_INBOX/READY_FOR_ANALYSIS/*/evidence-summary.json",
    "- **",
]
# Local gates only; never shipped to Drive.
LOCAL_ONLY = {e1_source_prepare.MARKER, e3_recovery_fixture.MARKER}
MAX_LISTING = 20000         # "Analisados" holds 90 days and "Referências visuais" everything
MOVE_FROM = {DROP, drop_exit.REVIEW}
TRASH_FROM = {DROP, drop_exit.REVIEW, drop_exit.ANALYZED_FOLDER, review_frames.FRAMES}
MAX_FILE = 16 * 1024 * 1024
EXIT_UNCERTAIN = 75
READ_SECONDS = 35 * 60      # time for reading new sources in one cycle
MAX_SERVICE_FAILURES = 2    # then the reader rests until the next cycle
SCREENSHOT = re.compile(r"(?i)^screenshot[_-](\d{8})[_-](\d{6})(?:[_-](.+))?\.(?:jpe?g|png|webp)$")
SAME_POST_SECONDS = 30


class CycleError(Exception):
    pass


class UncertainRemote(SystemExit):
    """A remote write may have landed: stop, never retry or release."""

    def __init__(self) -> None:
        super().__init__(EXIT_UNCERTAIN)


class RcloneRemote:
    """Bounded rclone transport. stderr is never surfaced (public logs)."""

    def __init__(self, base: str) -> None:
        # base is "tl:" (production) or "tl:<synthetic prefix>/" (proof).
        if not base.startswith("tl:") or (base != "tl:" and not base.endswith("/")):
            raise CycleError("remote_base_invalid")
        self.base = base

    def _run(self, args: list[str], data: bytes | None = None, timeout: int = 120):
        command = ["rclone", *args, "--log-level", "ERROR", "--retries", "1",
                   "--low-level-retries", "2", "--contimeout", "15s", "--timeout", "60s"]
        try:
            return subprocess.run(command, input=data, capture_output=True,
                                  timeout=timeout, check=False)
        except (subprocess.TimeoutExpired, OSError):
            return subprocess.CompletedProcess(command, 124, b"", b"")

    def pull(self, root: Path) -> None:
        with tempfile.TemporaryDirectory(prefix="tl-filter-") as temp:
            rules = Path(temp) / "filter.txt"
            rules.write_text("\n".join(MIRROR_FILTER) + "\n")
            got = self._run(["copy", self.base, str(root), "--filter-from", str(rules),
                             "--drive-skip-gdocs", "--stats", "0"], timeout=900)
        if got.returncode != 0:
            raise CycleError("mirror_pull_failed")

    def _list(self, relative: str, *flags: str) -> list[dict[str, Any]]:
        got = self._run(["lsjson", self.base + relative, "--recursive", "--files-only",
                         "--drive-skip-gdocs", *flags])
        if got.returncode == 3:
            return []
        if got.returncode != 0:
            raise CycleError("drop_listing_failed")
        try:
            rows = json.loads(got.stdout or b"[]")
        except ValueError:
            raise CycleError("drop_listing_invalid") from None
        if not isinstance(rows, list) or len(rows) > MAX_LISTING:
            raise CycleError("drop_listing_invalid")
        return rows

    def ids(self, folder: str, *flags: str) -> set[str]:
        return {r["ID"] for r in self._list(folder, *flags)
                if isinstance(r, dict) and isinstance(r.get("ID"), str)}

    def trashed_ids(self, folder: str = DROP) -> set[str]:
        return self.ids(folder, "--drive-trashed-only")

    def trash(self, relative: str, folder: str = DROP) -> None:
        if folder not in TRASH_FROM:
            raise CycleError("trash_folder_forbidden")
        # Explicit flag: a config file can never turn this into a permanent delete.
        self._run(["deletefile", self.base + folder + "/" + relative, "--drive-use-trash=true"])

    def move(self, relative: str, destination: str, folder: str = DROP) -> None:
        if folder not in MOVE_FROM:
            raise CycleError("move_folder_forbidden")
        # Server-side rename: the file keeps its Drive ID and its bytes.
        self._run(["moveto", self.base + folder + "/" + relative, self.base + destination,
                   "--ignore-existing", "--stats", "0"], timeout=300)

    def list_review(self) -> list[dict[str, Any]]:
        return [r for r in self.list_sources(drop_exit.REVIEW) if r["id"]]

    def list_decisions(self) -> list[dict[str, Any]]:
        return self.list_texts(review_decisions.DECISIONS, review_decisions.MAX_DECISION_BYTES)

    def list_texts(self, folder: str, limit: int) -> list[dict[str, Any]]:
        """list_sources for small texts. Drive gives no hash for files made by some
        apps, the reviewer's among them: those are fetched and hashed here. One that
        did not come whole is "unread": it may be the newest word about something.
        Two under one name cannot be told apart: they stay without a hash."""
        rows = self.list_sources(folder)
        names = [r["path"] for r in rows]
        bare = [r for r in rows if r["sha256"] is None and 0 <= r["size"] <= limit and names.count(r["path"]) == 1]
        if bare:
            with tempfile.TemporaryDirectory(prefix="tl-texts-") as temp:
                wanted, there = Path(temp) / "names.txt", Path(temp) / "files"
                wanted.write_text("".join(r["path"] + "\n" for r in bare), encoding="utf-8")
                copied = self._run(["copy", self.base + folder, str(there), "--files-from-raw", str(wanted),
                                    "--stats", "0"], timeout=300)
                for row in bare:
                    raw = (there / row["path"]).read_bytes() if (there / row["path"]).is_file() else None
                    if copied.returncode == 0 and raw is not None and len(raw) == row["size"]:
                        row["sha256"] = hashlib.sha256(raw).hexdigest()
                    else:
                        row["unread"] = True
        return rows

    def list_sources(self, folder: str = DROP) -> list[dict[str, Any]]:
        rows = self._list(folder, "--hash", "--hash-type", "sha256")
        out = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("Path"), str):
                raise CycleError("drop_listing_invalid")
            sha = (row.get("Hashes") or {}).get("sha256")
            out.append({"path": row["Path"], "size": row.get("Size", -1),
                        "sha256": sha if isinstance(sha, str) else None,
                        "id": row.get("ID") if isinstance(row.get("ID"), str) else None,
                        "mtime": str(row.get("ModTime", ""))})
        return out

    def download(self, relative: str, destination: Path, folder: str = DROP) -> None:
        got = self._run(["copyto", self.base + folder + "/" + relative, str(destination),
                         "--stats", "0"], timeout=600)
        if got.returncode != 0:
            raise CycleError("source_download_failed")

    def read(self, relative: str) -> bytes | bool | None:
        """bytes when present, False when absent, None when unreachable."""
        path = self.base + relative
        listed = self._run(["lsjson", path])
        if listed.returncode == 3 or (listed.returncode == 0 and listed.stdout.strip() in (b"", b"[]")):
            return False
        if listed.returncode != 0:
            return None
        got = self._run(["cat", path], timeout=300)
        return got.stdout if got.returncode == 0 else None

    def write(self, relative: str, raw: bytes) -> bool:
        return self._run(["rcat", self.base + relative], raw, timeout=300).returncode == 0

    # Project folders: the same connection, starting at another folder. Read one
    # file, create one, or write over the cycle's own note; nothing here removes any.
    def project_read(self, folder_id: str, relative: str) -> bytes | bool | None:
        start = ["--drive-root-folder-id", folder_id]
        folder, name = relative.split("/")
        top = self._run(["lsjson", "tl:", "--dirs-only", *start])
        if top.returncode != 0:
            return None  # the project folder itself must answer
        try:
            if folder not in [r["Name"] for r in json.loads(top.stdout or b"[]")]:
                return False
            listed = self._run(["lsjson", "tl:" + folder, "--files-only", *start])
            if listed.returncode != 0:
                return None
            if name not in [r["Name"] for r in json.loads(listed.stdout or b"[]")]:
                return False
        except (ValueError, KeyError, TypeError):
            return None
        got = self._run(["cat", "tl:" + relative, *start])
        return got.stdout if got.returncode == 0 else None

    def project_create(self, folder_id: str, relative: str, raw: bytes) -> None:
        # The caller has just seen that the name is free; the readback decides.
        self._run(["rcat", "tl:" + relative, "--immutable", "--drive-root-folder-id", folder_id], raw)

    def project_replace(self, folder_id: str, relative: str, raw: bytes) -> None:
        # The caller has just seen the exact old bytes; Drive keeps the file ID and its versions.
        self._run(["rcat", "tl:" + relative, "--drive-root-folder-id", folder_id], raw)

    def project_modified(self, folder_id: str, relative: str) -> str | None:
        folder, name = relative.split("/")
        listed = self._run(["lsjson", "tl:" + folder, "--files-only", "--drive-root-folder-id", folder_id])
        try:
            rows = json.loads(listed.stdout or b"[]") if listed.returncode == 0 else []
            return next((str(r["ModTime"]) for r in rows if r["Name"] == name), None)
        except (ValueError, KeyError, TypeError):
            return None


class Shipper:
    """Replicates each local durable write to Drive with byte readback."""

    def __init__(self, root: Path, remote: Any) -> None:
        self.root, self.remote = root.resolve(), remote
        self.writes = 0
        self.local_sync = e3_recovery_fixture.sync_write

    def relative(self, path: Path) -> str:
        resolved = Path(os.path.abspath(path))
        if self.root not in resolved.parents:
            raise CycleError("write_outside_mirror")
        rel = resolved.relative_to(self.root).as_posix()
        if ".." in rel.split("/") or "//" in rel or "\\" in rel:
            raise CycleError("unsafe_relative")
        return rel

    def ship(self, path: Path, raw: bytes, *, immutable: bool) -> None:
        rel = self.relative(path)
        if rel in LOCAL_ONLY or rel.endswith(".lock"):
            return
        if immutable:
            current = self.remote.read(rel)
            if current is None:
                raise CycleError("remote_unreachable_before_write")
            if current is not False:
                if current == raw:
                    return  # already durable (resumed cycle)
                raise CycleError("remote_immutable_conflict")
        if not self.remote.write(rel, raw):
            raise UncertainRemote()
        self.writes += 1
        if self.remote.read(rel) != raw:
            raise UncertainRemote()

    def sync_write(self, path: Path, raw: bytes, *, new_only: bool = False) -> None:
        self.local_sync(path, raw, new_only=new_only)
        self.ship(path, raw, immutable=new_only)

    def install(self):
        from contextlib import ExitStack
        from unittest.mock import patch
        stack = ExitStack()
        for module in (e3_recovery_fixture, e1_source_prepare, e3_commit_fixture):
            stack.enter_context(patch.object(module, "sync_write", self.sync_write))
        original = e1_lote_prepare.Storage.create
        shipper = self

        def create(store, path, data):
            original(store, path, data)
            if store.root is not None:
                shipper.ship(Path(store.root) / path, data, immutable=True)

        stack.enter_context(patch.object(e1_lote_prepare.Storage, "create", create))
        return stack


def _write_markers(root: Path) -> None:
    for relative, raw in ((e1_source_prepare.MARKER, e1_source_prepare.MARKER_BYTES),
                          (e3_recovery_fixture.MARKER, e3_recovery_fixture.MARKER_BYTES)):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)


def _known_sources(root: Path) -> set[str]:
    """Sources already read by the CURRENT extractor version."""
    base = root / e1_source_prepare.RECEIPTS
    known = set()
    for p in (base.glob("*.json") if base.is_dir() else []):
        try:
            version = json.loads(p.read_bytes()).get("extractor_version", 1)
        except ValueError:
            continue
        if version >= e1_source_prepare.EXTRACTOR_VERSION:
            known.add(p.stem)
    return known


def _lots(root: Path) -> list[str]:
    store = e1_lote_prepare.Storage(root)
    return store.past_lotes() if (root / LOTES).is_dir() else []


def _lot_for_batch(root: Path, batch_id: str) -> str | None:
    for relative in _lots(root):
        try:
            if json.loads((root / LOTES / relative).read_bytes()).get("lote_id") == batch_id:
                return relative
        except ValueError:
            continue
    return None


def recover_first(root: Path, coordinator: str) -> str:
    _, state, errors = read_state(coordinator)
    if errors == ["coordinator_ref_missing"]:
        return "FREE"  # first ever cycle; acquire() seeds the lease
    if errors or not isinstance(state, dict):
        raise CycleError("coordinator_unavailable")
    if state.get("state") != "ACTIVE":
        return "FREE"
    if state.get("canonical_write_performed") is False:
        # Remote truth says no canonical byte was written: release the
        # pre-write lease exactly once; a failed release stops the cycle.
        identity = {k: state.get(k) for k in ("transaction_id", "batch_id", "owner", "journal_path")}
        if release_prewrite_abort(coordinator, **identity):
            raise UncertainRemote()
        return "PREWRITE_RELEASED"
    relative = _lot_for_batch(root, str(state.get("batch_id")))
    if relative is None:
        raise CycleError("recovery_lot_missing")
    decisions, _ = related_paths(relative)
    raw_lot = (root / LOTES / relative).read_bytes()
    raw_decisions = (root / LOTES / decisions).read_bytes()
    try:
        return e3_commit_fixture.resume_terminal_commit(
            root, coordinator, raw_lot, relative, raw_decisions)
    except e3_commit_fixture.CommitFixtureError:
        # Started but not committed: needs the recovery engine; stop closed.
        raise CycleError("recovery_required") from None


def select_sources(remote: Any, known: set[str], limit: int | None,
                   allowed: Any = lambda path: True) -> tuple[list[dict], dict[str, int]]:
    rows = remote.list_sources()
    stats = {"drop_files": len(rows), "drop_new": 0, "drop_oversize": 0, "drop_no_hash": 0, "drop_not_sent": 0}
    fresh = []
    for row in rows:
        if not isinstance(row["size"], int) or row["size"] < 0 or row["size"] > MAX_INPUT_BYTES:
            stats["drop_oversize"] += 1
            continue
        if row["sha256"] is None:
            stats["drop_no_hash"] += 1
            continue
        if row["sha256"] in known:
            continue
        if not allowed(row["path"]):
            stats["drop_not_sent"] += 1
            continue
        fresh.append(row)
    stats["drop_new"] = len(fresh)
    unique, seen = [], set()
    for row in sorted(fresh, key=lambda r: (r["mtime"], r["sha256"])):
        if row["sha256"] not in seen:
            seen.add(row["sha256"])
            unique.append(row)
    stats["drop_unique"] = len(unique)
    return unique[:limit], stats


def group_posts(rows: list[dict], tried: dict[str, int]) -> list[list[dict]]:
    """Screenshots of the same app taken within seconds are pages of one post.

    A file that already failed once is read alone, so one bad picture cannot
    hold back the others.
    """
    groups: list[list[dict]] = []
    last: tuple[str, datetime] | None = None
    def order(row):
        match = SCREENSHOT.match(row["path"].rsplit("/", 1)[-1])
        return (row["mtime"][:10], match[1] + match[2] if match else "", row["mtime"], row["sha256"])
    for row in sorted(rows, key=order):
        match = SCREENSHOT.match(row["path"].rsplit("/", 1)[-1])
        stamp = None
        if match and not tried.get(row["sha256"]):
            try:
                stamp = ((match[3] or "").casefold(), datetime.strptime(match[1] + match[2], "%Y%m%d%H%M%S"))
            except ValueError:
                stamp = None
        if (stamp and last and groups and stamp[0] == last[0] and len(groups[-1]) < e1_source_prepare.MAX_SOURCES
                and 0 <= (stamp[1] - last[1]).total_seconds() <= SAME_POST_SECONDS):
            groups[-1].append(row)
        else:
            groups.append([row])
        last = stamp
    return groups


def cleared_sources(remote: Any) -> set[str]:
    """Files checked one by one; without a readable list, none."""
    raw = remote.read(CLEARED)
    try:
        rows = json.loads(raw)["sha256"] if isinstance(raw, bytes) else []
        return {r for r in rows if isinstance(r, str) and re.fullmatch(r"[0-9a-f]{64}", r)}
    except (ValueError, KeyError, TypeError):
        return set()


def read_each(root: Path, remote: Any, chosen: list[dict], day: str, reader: Any) -> dict[str, int]:
    """Read new sources post by post; what fails stays in DROP_HERE for later."""
    from media_reader import ReaderError
    totals = {"extracted": 0, "duplicates": 0, "held": 0, "lotes_written": 0, "failed": 0,
              "posts": 0, "service_failures": 0, "service_codes": {}}
    deadline = time.monotonic() + READ_SECONDS
    started = 0
    cleared = cleared_sources(remote) if chosen else set()
    for group in group_posts(chosen, e1_source_prepare.attempts(root)):
        # Whole posts only: a post is never cut by the cycle limit.
        if started + len(group) > e1_source_prepare.MAX_SOURCES:
            break
        started += len(group)
        if time.monotonic() >= deadline or totals["service_failures"] >= MAX_SERVICE_FAILURES:
            break
        with tempfile.TemporaryDirectory(prefix="tl-sources-") as temp:
            paths, origins = [], {}
            for index, row in enumerate(group):
                name = row["path"].rsplit("/", 1)[-1]
                # The strict cut, whatever the app: a screen that cannot be cut is not sent.
                mark = (CLEARED_MARK if row["sha256"] in cleared else "") + INSTAGRAM_MARK
                local = Path(temp) / f"{index:02d}{mark}{Path(name).suffix.lower()[:12]}"
                remote.download(row["path"], local)
                if e1_source_prepare.source_checksum(local) != row["sha256"]:
                    raise CycleError("source_changed_during_download")
                paths.append(local)
                origins[row["sha256"]] = {"name": name, "file_id": row.get("id") or "",
                                          "dropped": row["mtime"][:10]}
            try:
                got = e1_source_prepare.read_group(root, paths, day, reader, origins, budget_seconds=600)
            except ReaderError as exc:
                totals["service_failures"] += 1
                totals["service_codes"][str(exc)] = totals["service_codes"].get(str(exc), 0) + 1
                continue
        totals["posts"] += 1
        for key in ("extracted", "held", "failed"):
            totals[key] += got.get(key, 0)
    totals["lotes_written"] = e1_source_prepare.prepare_sources(root, [], day)["lotes_written"]
    return totals


def _whisper_model() -> Path | None:
    value = os.environ.get("TL_WHISPER_MODEL")
    return Path(value) if value else None


def extract_each(root: Path, paths: list[Path], day: str) -> dict[str, int]:
    """One source per call, so a heavy or broken file cannot block the others
    forever: it simply has no receipt and is retried next cycle. The lot is
    built once at the end from everything extracted."""
    from unittest.mock import patch
    totals = {"extracted": 0, "duplicates": 0, "held": 0, "lotes_written": 0, "failed": 0}
    with patch.object(e1_source_prepare, "prepare", lambda *a, **k: (None, None, 0)):
        for path in paths:
            try:
                got = e1_source_prepare.prepare_sources(
                    root, [path], day, budget_seconds=600, local_whisper_model=_whisper_model())
            except (UncertainRemote, CycleError):
                raise  # remote trouble is never "one bad file"
            except Exception:  # extraction/decoder failure of this one source
                totals["failed"] += 1
                continue
            for key in ("extracted", "duplicates", "held"):
                totals[key] += got[key]
    totals["lotes_written"] = e1_source_prepare.prepare_sources(root, [], day)["lotes_written"]
    return totals


def show_states(root: Path, remote: Any, shipper: Any) -> int:
    try:
        return note_state.publish(root, remote, shipper)
    except CycleError:
        return 0  # Drive did not list the library: the next cycle puts the layer back


def run_cycle(root: Path, remote: Any, coordinator: str, *, day: str | None = None,
              api_key: str | None = None, responses: Any = None,
              pull: bool = True, report: dict[str, Any] | None = None,
              reader: Any = None, exits: str = "off") -> dict[str, Any]:
    """One E1->E2->E3 cycle. `root` must be an empty dir outside any git checkout."""
    from e2_gemini_decide import Answers, DecisionStore, decide, service_failure

    if not coordinator.startswith("drive-lease:tl:"):
        raise CycleError("coordinator_must_be_drive_lease")
    if exits not in {"off", "plan", "apply"}:
        raise CycleError("exit_mode_invalid")
    day = day or cycle_day.today().isoformat()
    root = Path(os.path.abspath(root))
    root.mkdir(parents=True, exist_ok=True)
    if pull:
        remote.pull(root)
    _write_markers(root)
    note_state.strip_local(root)
    if report is None:
        report = {}
    shipper = Shipper(root, remote)
    with shipper.install():
        report["recovery"] = recover_first(root, coordinator)

        # Reviewer's texts join the next lot; the files themselves are never opened.
        reviewed: list[dict] = []
        if exits == "apply":
            reviewed, counts = review_decisions.intake(root, remote, shipper, day)
            report.update(counts)

        # E1: bounded new sources, downloaded read-only outside the mirror.
        chosen, stats = select_sources(remote, _known_sources(root),
                                       None if reader is not None else e1_source_prepare.MAX_SOURCES,
                                       *([drop_exit.direct] if reader is not None else []))
        report.update(stats)
        if reader is not None:
            e1 = read_each(root, remote, chosen, day, reader)
        else:  # offline text-only path (tests and local use)
            with tempfile.TemporaryDirectory(prefix="tl-sources-") as temp:
                paths = []
                for index, row in enumerate(chosen):
                    suffix = Path(row["path"]).suffix.lower()[:12]
                    local = Path(temp) / f"{index:02d}{suffix}"
                    remote.download(row["path"], local)
                    if hashlib.sha256(local.read_bytes()).hexdigest() != row["sha256"]:
                        raise CycleError("source_changed_during_download")
                    paths.append(local)
                e1 = extract_each(root, paths, day)
        report.update({"e1_" + k: v for k, v in e1.items()})
        report["drop_remaining"] = max(0, stats["drop_unique"] - e1["extracted"] - e1["duplicates"])

        # E2: oldest ready lot without decisions (at most one per cycle).
        # A new note that serves one project only goes to that project's folder.
        references = project_references.References(root, remote, shipper, api_key) if exits == "apply" else None
        if references is not None:
            references.retry()  # notes a project folder did not take last time
            # The reviewer's word about notes, before anything is added to them.
            def lower(note_ids: set[str]) -> bool:
                # Said in the indexes before the notes change: they never promise more than those have.
                try:
                    note_state.publish(root, remote, shipper, note_ids)
                    return True
                except CycleError:
                    return False
                finally:
                    note_state.strip_local(root)
            report.update(note_review.Reviews(root, remote, shipper, references, day, lower).run())
            if report["notes_corrected"] or report["notes_checked"]:
                show_states(root, remote, shipper)
                note_state.strip_local(root)
        answers = Answers(root, shipper.sync_write)
        try:
            count, written = decide(DecisionStore(root), responses=responses, api_key=api_key,
                                    apply=True, references=references, answers=answers)
        except CycleError:
            raise  # Drive's fault: the answers are as good as before
        except Exception as exc:
            if not service_failure(exc):
                answers.forget()
            raise
        finally:
            report.update(answers.counts)
        if references is not None:
            report.update(references.counts)
        report["e2_decisions"], report["e2_written"] = count, written
        import e2_gemini_decide
        report["e2_hold_codes"] = dict(e2_gemini_decide.HOLD_CODES)

        # E3: settle every lot that has decisions but no terminal receipt.
        outcomes: dict[str, int] = {}
        for key in RECORD_COUNT_KEYS:  # 00_LIBRARY records only; 0 when none
            report[key] = 0
        for relative in _lots(root):
            decisions, receipt = related_paths(relative)
            if not (root / LOTES / decisions).is_file() or (root / LOTES / receipt).is_file():
                continue
            result, _ = e3_commit_fixture.exercise_commit(
                root, coordinator, (root / LOTES / relative).read_bytes(), relative,
                (root / LOTES / decisions).read_bytes())
            outcomes[result] = outcomes.get(result, 0) + 1
            if result == "RECOVERY_REQUIRED_OWNED":
                raise CycleError("recovery_required")
            settled = json.loads((root / LOTES / receipt).read_bytes())
            for key in RECORD_COUNT_KEYS:
                report[key] += settled[key]
            for row in json.loads((root / LOTES / decisions).read_bytes())["decisoes"]:
                key = "action_" + str(row.get("acao", "?")).lower()
                report[key] = report.get(key, 0) + 1
        report["e3"] = outcomes
        if exits != "off":
            report.update(drop_exit.run(root, remote, shipper, apply=exits == "apply", day=day))
            if exits == "apply":
                review_decisions.apply(root, remote, shipper, reviewed, counts, day)
                report.update(counts)
                report.update(drop_exit.expire(root, remote, shipper, day))
                report.update(review_frames.run(remote, root, shipper, day, {
                    r["file_id"] for r in reviewed if r["decisao"] != "PERGUNTAR"}))
                report["indexes_shown"] = show_states(root, remote, shipper)
        try:
            report["drop_waiting"] = len(remote.list_sources())
        except CycleError:
            pass  # only a number for the report: everything above is already done
    report["remote_writes"] = shipper.writes
    return report


FIXED_CODE = re.compile(r"[a-z][a-z0-9_]{2,60}(?::[a-z]{2,20})?")


def _attention(code: str | None, report: dict[str, Any]) -> dict[str, Any]:
    """What a person should look at: fixed codes and numbers, never content."""
    failures: dict[str, int] = {}
    for name in ("e1_service_codes", "e2_hold_codes"):
        for key, value in (report.get(name) or {}).items():
            if FIXED_CODE.fullmatch(str(key)) and type(value) is int:
                failures[key] = failures.get(key, 0) + value
    if code and code.startswith("model_"):
        failures[code] = failures.get(code, 0) + 1
    for name in ("refs_not_asked", "visual_not_asked"):
        if report.get(name):
            failures[name] = report[name]
    return {"gemini_failures": failures,
            "ignored_files": {k: report.get("drop_" + k) for k in ("oversize", "no_hash", "not_sent")},
            "failed_to_open": report.get("e1_failed"),
            "waiting_in_drop_here": report.get("drop_waiting", report.get("drop_files"))}


def _write_last_run(root: Path | None, remote: RcloneRemote | None, status: str,
                    code: str | None, report: dict[str, Any], day: str) -> None:
    try:
        payload = {
            "day": day,  # the day this run worked on, even when it ends after midnight
            "finished_at_utc": datetime.now(timezone.utc).isoformat(),
            "github_run_id": os.environ.get("GITHUB_RUN_ID"),
            "status": status,
            "code": code,
            "counts": {key: value for key, value in report.items() if type(value) is int},
            "attention": _attention(code, report),
        }
        raw = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
    except Exception:
        return
    if remote is not None:
        try:
            remote.write(LAST_RUN, raw)
        except (Exception, UncertainRemote):
            pass  # This signal is best-effort and never affects the cycle.
    if root is None:
        return
    try:
        target = root / LAST_RUN
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".e123-last-run-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except Exception:
        pass  # This signal is best-effort and never affects the cycle.


def gemini_reader(api_key: str | None) -> Any:
    import media_reader

    def read(parts, count):
        if not api_key:
            raise media_reader.ReaderError("model_access_blocked")
        return media_reader.read(parts, count, api_key)
    return read


def main() -> int:
    base = os.environ.get("TL_CYCLE_BASE", "tl:")
    coordinator = "drive-lease:" + base + LEASE_DIR
    work = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "tl-cycle-mirror"
    report: dict[str, Any] = {}
    day = cycle_day.today().isoformat()
    remote = None
    remote_error = None
    local_root = None
    try:
        remote = RcloneRemote(base)
    except (Exception, UncertainRemote) as exc:
        remote_error = exc
    try:
        try:
            work.mkdir(parents=True)
        except FileExistsError:
            raise CycleError("mirror_dir_not_empty") from None
        local_root = work
        if remote_error is not None:
            raise remote_error
        key = os.environ.get("GEMINI_API_KEY") or None
        report = run_cycle(work, remote, coordinator, api_key=key, report=report, day=day,
                           reader=gemini_reader(key),
                           exits=os.environ.get("TL_DROP_EXIT") or "plan")
    except UncertainRemote:
        print("e123_cycle status=UNCERTAIN_STOPPED canonical_retry=0")
        return EXIT_UNCERTAIN
    except CycleError as exc:
        code = str(exc)
    except Exception as exc:  # never print private content
        # Engine exceptions carry fixed codes; anything else only its class.
        coded = type(exc).__name__ in {"SourcePreparationError", "DecisionError",
                                       "CommitFixtureError", "PreparationError",
                                       "FixtureRecoveryError", "CoordinatorFixtureError",
                                       "ExitError", "ProjectReferenceError"}
        code = str(exc) if coded else type(exc).__name__
    else:
        _write_last_run(local_root, remote, "OK", None, report, day)
        print("e123_cycle status=OK " + " ".join(
            f"{k}={json.dumps(v, sort_keys=True, separators=(',', ':'))}" for k, v in sorted(report.items())))
        return 0
    _write_last_run(local_root, remote, "BLOCKED", code, report, day)
    print("e123_cycle status=BLOCKED code=" + code)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
