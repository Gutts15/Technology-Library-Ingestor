#!/usr/bin/env python3
"""Applies what the nightly reviewer decided about notes.

The reviewer compares a note with its original and can only create files, so each
decision is one JSON file in NOTE_REVIEWS and this cycle is what acts on it:

  CONFERIDA  the note says what the original says: it becomes "conferida pelo Claude".
  CORRIGIR   the same, and the text sent with it replaces the body of the note exactly
             as it came (no model touches it). The header and the sections written
             by code stay. The previous version is kept in NOTE_VERSIONS.

A decision counts only for the note as it was then: nota_modificada is the
modification time Drive showed to the reviewer. The newest decision about a note
wins. Receipts are named by the decision's own SHA-256: PLANNED before the note is
written, a final state after it was read back, so an interrupted cycle finishes it.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import note_state
import project_references
from candidate_validator import normalize_title
from e2_gemini_decide import CUT_NOTICE, NOTICE
from library_index_build import local_record_paths, validate_record
from visual_originals import MARK

DECISIONS = "99_INBOX/CURATION/NOTE_REVIEWS"
RECEIPTS = "99_INBOX/CURATION/NOTE_REVIEW_RECEIPTS"
VERSIONS = "99_INBOX/CURATION/NOTE_VERSIONS"
KEYS = {"schema_version", "nota_id", "nota_modificada", "decisao", "texto", "motivo"}
CHOICES = {"CONFERIDA", "CORRIGIR"}
MAX_DECISION_BYTES = 96 * 1024
MAX_NOTE_BYTES = 64 * 1024
MAX_DECISIONS = 200
NOTE_ID = re.compile(r"^[0-9a-f]{20}$")
NAMED = re.compile(r"_([0-9a-f]{20})\.json$")  # 2026-12-28_<nota_id>.json
SHA = re.compile(r"^[0-9a-f]{64}$")
FOOTER = re.compile(r"(?m)^- Nota criada pelo ciclo da Technology Library\..*\n?")
COUNTS = ("checked", "corrected", "invalid", "stale", "missing", "superseded", "unread", "unconfirmed")


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse(raw: bytes) -> dict[str, Any] | None:
    """A valid decision, or None. Anything unexpected is invalid, never guessed."""
    try:
        row = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_DECISION_BYTES else None
        json.dumps(row, ensure_ascii=False).encode("utf-8")  # half a character is no text
    except (ValueError, RecursionError):
        return None
    if (not isinstance(row, dict) or set(row) != KEYS or type(row["schema_version"]) is not int
            or row["schema_version"] != 1
            or not isinstance(row["decisao"], str) or row["decisao"] not in CHOICES
            or not isinstance(row["nota_id"], str) or not NOTE_ID.fullmatch(row["nota_id"])
            or not isinstance(row["nota_modificada"], str) or not isinstance(row["motivo"], str)):
        return None
    body = row["texto"]
    if row["decisao"] == "CONFERIDA":
        return row if body is None else None
    if (not isinstance(body, str) or not body.startswith("# ") or "\x00" in body or "\r" in body
            or not 40 <= len(body.encode("utf-8")) <= MAX_NOTE_BYTES):
        return None
    return row


def same_time(left: str, right: str) -> bool:
    if left == right:
        return True
    try:
        a, b = (datetime.fromisoformat(v.replace("Z", "+00:00")) for v in (left, right))
        return a == b
    except (ValueError, TypeError):
        return False


def section(text: str, heading: str) -> str:
    found = re.search(r"(?ms)^" + re.escape(heading) + r"[ \t]*\n.*?(?=^## |\Z)", text)
    return found[0].strip() if found else ""


def with_kept(old: str, body: str, headings: tuple[str, ...]) -> str:
    """The reviewer's text, plus the sections only code writes, always as they were."""
    if NOTICE not in body:
        title, _, rest = body.partition("\n")
        body = title + "\n\n" + NOTICE + "\n" + rest
    if CUT_NOTICE in old and CUT_NOTICE not in body:
        body = body.replace(NOTICE, NOTICE + "\n>\n> " + CUT_NOTICE, 1)
    for heading in headings:
        body = re.sub(r"(?ms)^" + re.escape(heading) + r"[ \t]*(?:\n.*?(?=^## |\Z)|\Z)", "", body)
    body = body.rstrip("\n")
    origins = [line for line in old.split("\n") if line.startswith("- Origem: ") and line not in body]
    if origins:
        body += "\n\n## ORIGEM DOS ACRÉSCIMOS\n\n" + "\n".join(origins)
    for heading in headings:
        if section(old, heading):
            body += "\n\n" + section(old, heading)
    return body + "\n"


def library_text(old: str, choice: dict, day: str, validated: bool) -> str | None:
    lines = old.split("\n")
    end = 0
    while end < len(lines) and note_state.KEY_LINE.match(lines[end]):
        end += 1
    keep = validated and choice["decisao"] == "CONFERIDA"
    drop = {"acrescimo"} if keep else {"acrescimo", "validado_por"}
    head = [x for x in lines[:end] if x.split(":", 1)[0].strip().casefold() not in drop]
    if keep and note_state.header(old).get("acrescimo"):
        # André did not see what came later: Claude's check is said as Claude's.
        head.append(f"acrescimo: conferido pelo Claude em {day}")
    if not keep:
        head.append(f"validado_por: Claude (conferida com o original em {day})")
    if choice["decisao"] == "CONFERIDA":
        return "\n".join([*head, *lines[end:]])
    title = choice["texto"].split("\n", 1)[0][2:]
    if normalize_title(title) != normalize_title(note_state.header(old).get("title", "")):
        return None
    return "\n".join(head) + "\n\n" + with_kept(old, choice["texto"], (MARK, "## Links"))


def project_text(old: str, choice: dict, day: str) -> str | None:
    if choice["decisao"] == "CONFERIDA":
        body = old
    else:
        titles = [normalize_title(t.split("\n", 1)[0].lstrip("# ")) for t in (old, choice["texto"])]
        if titles[0] != titles[1]:
            return None
        body = with_kept(FOOTER.sub("", old), choice["texto"], (MARK, "## TEXTO LIDO", "## ORIGEM"))
    return (FOOTER.sub("", body).rstrip("\n") + "\n- Nota criada pelo ciclo da Technology Library. "
            f"Estado: {note_state.CHECKED}, em {day}.\n")


class Reviews:
    def __init__(self, root: Path, remote: Any, shipper: Any, references: Any, day: str,
                 lower: Any = lambda note_ids: True) -> None:
        self.lower = lower  # shows notes as automatic in the indexes; True when Drive has it
        self.root, self.remote, self.shipper, self.references, self.day = root, remote, shipper, references, day
        self.counts = {"notes_" + key: 0 for key in COUNTS}
        self.paths: dict[str, str] = {}
        for path in local_record_paths(root):
            found = note_state.header((root / path).read_text(encoding="utf-8")).get("record_id", "")
            self.paths[found] = "" if found in self.paths else path  # a repeated ID is nobody's
        self.there: dict[str, dict] = {}

    def receipt(self, sha: str) -> dict[str, Any]:
        path = self.root / RECEIPTS / f"{sha}.json"
        return json.loads(path.read_bytes()) if path.is_file() else {}

    def note(self, sha: str, state: str, **fields: Any) -> None:
        body = {**self.receipt(sha), "schema_version": 1, "decision_sha256": sha, "state": state, **fields}
        self.shipper.sync_write(self.root / RECEIPTS / f"{sha}.json",
                                (json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))

    def refuse(self, sha: str, state: str, note_id: str | None = None) -> None:
        self.note(sha, state, nota_id=note_id, day=self.day)
        self.counts["notes_" + state.casefold()] += 1

    def project_row(self, note_id: str) -> dict | None:
        path = self.root / project_references.RECEIPTS / f"{note_id}.json"
        return json.loads(path.read_bytes()) if path.is_file() else None

    def unchanged(self, choice: dict, path: str, row: dict | None, old: bytes) -> bool | None:
        """Still the version the reviewer read? None when Drive did not tell."""
        if row is None:
            seen = self.there.get(path.removeprefix(note_state.LIBRARY + "/"))
            if seen is not None and seen["sha256"] is None:
                return None  # not read whole this time: the decision waits
            return (seen is not None and seen["sha256"] == sha256(old)
                    and same_time(seen["mtime"], choice["nota_modificada"]))
        try:
            when = self.remote.project_modified(row["folder_id"], row["path"])
        except Exception:
            when = None
        return None if when is None else same_time(when, choice["nota_modificada"])

    def apply(self, sha: str, choice: dict) -> None:
        note_id, known = choice["nota_id"], self.receipt(sha)
        path = self.paths.get(note_id, "")
        row = None if path else self.project_row(note_id)
        if not path and row is None:
            return self.refuse(sha, "MISSING", note_id)
        old = (self.root / path).read_bytes() if row is None else row["text"].encode("utf-8")
        planned = known.get("state") == "PLANNED"
        if row is not None and row.get("state") == "DONE":
            # What is in the folder counts, also when it was changed by hand after the receipt.
            there = project_references.seen_there(self.remote, row["folder_id"], row["path"])
            if there is None:
                self.counts["notes_unconfirmed"] += 1
                return None
            try:
                if there != old:
                    row = {**row, "text": there.decode("utf-8"), "validado_por": ""}  # nobody signed this one
            except (AttributeError, UnicodeDecodeError):  # not there any more, or no text
                return self.refuse(sha, "STALE", note_id)
            old = there
        if planned and sha256(old) == known["after_sha256"]:
            return self.finish(sha, choice, row)
        if row is not None and row.get("state") != "DONE":
            self.counts["notes_unconfirmed"] += 1  # the note itself is still on its way
            return None
        if planned:
            same: bool | None = sha256(old) == known["before_sha256"]
        else:
            same = self.unchanged(choice, path, row, old)
        if same is None:
            self.counts["notes_unconfirmed"] += 1
            return None
        if not same:
            return self.refuse(sha, "STALE", note_id)
        day = known.get("day", self.day)
        if (row is not None and choice["decisao"] == "CONFERIDA"
                and note_state.signed(row.get("validado_por")) == note_state.VALIDATED):
            # André's word is worth more than a check: the note stays as it is.
            self.note(sha, "DONE", nota_id=note_id, decisao="CONFERIDA", day=day)
            self.counts["notes_checked"] += 1
            return None
        was = old.decode("utf-8").replace("\r\n", "\n")  # saved on Windows: the sections must still be found
        if row is None:
            text = library_text(was, choice, day, note_state.still_validated(self.root, old))
        else:
            text = project_text(was, choice, day)
        if text is None:
            return self.refuse(sha, "INVALID", note_id)
        new = text.encode("utf-8")
        if row is None:
            try:  # nothing the index is made of may change here
                if validate_record(path, new) != validate_record(path, old):
                    raise ValueError
            except ValueError:
                return self.refuse(sha, "INVALID", note_id)
        kept = f"{VERSIONS}/{note_id}/{sha256(old)}.md"
        if not (self.root / kept).is_file():
            self.shipper.sync_write(self.root / kept, old, new_only=True)
        self.note(sha, "PLANNED", nota_id=note_id, decisao=choice["decisao"], day=day, previous=kept,
                  before_sha256=sha256(old), after_sha256=sha256(new))
        if row is None and (now := self.remote.read(path)) != old:  # the last look, right before the write
            if isinstance(now, bytes):
                return self.refuse(sha, "STALE", note_id)
            self.counts["notes_unconfirmed"] += 1
            return None
        if row is None:
            self.shipper.sync_write(self.root / path, new)
        else:
            row = {**row, "text": text, "replaces": sha256(old), "state": "PLANNED",
                   "validado_por": f"Claude ({day})",
                   "previous": {k: row[k] for k in ("text", "validado_por") if k in row}}
            self.references.save(row, "PLANNED")
            self.references.place(row)
        return self.finish(sha, choice, row)

    def untouched(self, sha: str, note_id: str) -> bool:
        """Started, but the note still is what it was before."""
        path = self.paths.get(note_id, "")
        row = None if path else self.project_row(note_id)
        if row is not None and row.get("state") != "DONE":
            return False
        old = (self.root / path).read_bytes() if path else row["text"].encode("utf-8") if row else b""
        return sha256(old) == self.receipt(sha)["before_sha256"]

    def finish(self, sha: str, choice: dict, row: dict | None) -> None:
        if row is not None:
            now = self.project_row(choice["nota_id"]) or {}
            if now.get("state") != "DONE":
                self.counts["notes_unconfirmed"] += 1  # References.retry() finishes it in the next cycle
                return
            if sha256(now["text"].encode("utf-8")) != self.receipt(sha)["after_sha256"]:
                return self.refuse(sha, "STALE", choice["nota_id"])  # changed by hand: place() gave up
        self.note(sha, "DONE")
        self.counts["notes_corrected" if choice["decisao"] == "CORRIGIR" else "notes_checked"] += 1

    def run(self) -> dict[str, int]:
        waiting = []
        rows = self.remote.list_texts(DECISIONS, MAX_DECISION_BYTES)
        # Two under one name cannot be told apart, nor whose word is newer: their note, told by the
        # name of the file, waits until one of them goes. The other notes go on.
        names = [r["path"] for r in rows]
        twins = [r for r in rows if names.count(r["path"]) > 1]
        held = {m[1] if (m := NAMED.search(r["path"])) else None for r in twins}
        unread = [r for r in rows if r.get("unread")]
        self.counts["notes_unread"] += len(unread) + len(twins)
        if unread or None in held:  # they may be the newest words about any note: decide nothing now
            return self.counts
        rows = [r for r in rows if r not in twins]
        for row in rows:
            sha = row["sha256"]
            if not isinstance(sha, str) or not SHA.fullmatch(sha):
                self.counts["notes_invalid"] += 1
            elif self.receipt(sha).get("state") in {None, "PLANNED"}:
                waiting.append(row)
        if not waiting:
            return self.counts
        # A started one is finished first, unless nothing was written yet and there is a newer
        # word about that note. While it is not finished, newer ones about it wait.
        waiting.sort(key=lambda r: (r["mtime"], r["path"]), reverse=True)
        started = [r for r in waiting if self.receipt(r["sha256"]).get("state") == "PLANNED"]
        fresh = [r for r in waiting if r not in started]
        found = []
        for row in started[:MAX_DECISIONS] + fresh[:MAX_DECISIONS]:  # silent folders never take the place of new ones
            raw = self.remote.read(DECISIONS + "/" + row["path"]) if row["size"] <= MAX_DECISION_BYTES else b""
            if not isinstance(raw, bytes) or (row["size"] <= MAX_DECISION_BYTES and sha256(raw) != row["sha256"]):
                self.counts["notes_unread"] += 1  # it may be the newest word: decide nothing now
                return self.counts
            choice = parse(raw)
            if choice is None or choice["nota_id"] not in held:
                found.append((row["sha256"], choice, row["mtime"]))
        about = {choice["nota_id"] for _, choice, _ in found if choice is not None}
        if about and not self.lower(about):
            # The indexes could go on giving André's word to a new text: nothing is written now.
            self.counts["notes_unconfirmed"] += len(about)
            return self.counts
        self.there = {r["path"]: r for r in self.remote.list_texts(note_state.LIBRARY, note_state.MAX_NOTE_BYTES)}
        seen: set[str] = set()
        pending: set[str] = set()
        newest: dict[str, str] = {}
        for sha, choice, when in found:
            if choice is not None and not self.receipt(sha):
                newest[choice["nota_id"]] = max(when, newest.get(choice["nota_id"], ""))
        for sha, choice, when in found:
            if self.receipt(sha).get("state") not in {None, "PLANNED"}:
                continue  # the same bytes under two names
            if choice is None:
                self.refuse(sha, "INVALID")
            elif self.receipt(sha).get("state") == "PLANNED":
                if newest.get(choice["nota_id"], "") > when and self.untouched(sha, choice["nota_id"]):
                    self.refuse(sha, "SUPERSEDED", choice["nota_id"])
                    continue
                self.apply(sha, choice)
                if self.receipt(sha).get("state") == "PLANNED":
                    pending.add(choice["nota_id"])
                elif newest.get(choice["nota_id"], "") <= when:
                    seen.add(choice["nota_id"])  # the others about it are older words
            elif choice["nota_id"] in pending:
                continue
            elif choice["nota_id"] in seen:
                self.refuse(sha, "SUPERSEDED", choice["nota_id"])
            else:
                seen.add(choice["nota_id"])
                self.apply(sha, choice)
        return self.counts
