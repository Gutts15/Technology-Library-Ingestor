#!/usr/bin/env python3
"""How much each note was checked, shown in the indexes.

A note is born automatic, becomes checked by Claude after the nightly comparison
with its original, and validated only when André says so. The truth is the
validado_por line of the note; the indexes repeat it in words.

E3 owns the indexes and proves them byte for byte from the record headers. So the
state of each note, and the list of the notes that live in project folders, are a
layer over those bytes: it is taken off the local mirror when the cycle starts
and put back on Drive when it ends. An interrupted cycle leaves an index without
the layer, never a wrong one, and the next cycle puts it back.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from library_index_build import STATE_SUFFIX, markdown_link, parse_link_entry
from project_references import RECEIPTS, load_link, seen_there

LIBRARY = "00_LIBRARY"
MASTER = LIBRARY + "/MASTER_INDEX.md"
AUTOMATIC, CHECKED, VALIDATED = "automática", "conferida pelo Claude", "validada por André"
ADDED = ", com acréscimo automático"
# Added after André validated the note, and since then checked by Claude only.
ADDED_CHECKED = ", com acréscimo conferido pelo Claude"
MAX_NOTE_BYTES = 1024 * 1024
KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)[ \t]*:(.*)$")
# A name alone or with a date. Any other words ("aguardando validação") are not a validation.
SIGNED = re.compile(r"(?i)^(claude|andr[ée])(?:,? (?:em )?\d[\d/:. -]*"
                    r"|\s*\((?:conferida com o original )?(?:em )?\d[\d/:. -]*\))?\.?$")
REVIEWS = "99_INBOX/CURATION/NOTE_REVIEW_RECEIPTS"
COMMITS = "99_INBOX/CANDIDATES/PRODUCTION_RECOVERY"
PROJECT_NOTES = "\n## NOTAS EM PASTAS DE PROJETO\n"


def header(text: str) -> dict[str, str]:
    """The leading KEY: value lines of a record."""
    found: dict[str, str] = {}
    for line in text.split("\n"):
        match = KEY_LINE.match(line)
        if not match:
            break
        found.setdefault(match[1].casefold(), match[2].strip())
    return found


def signed(value: Any) -> str:
    match = SIGNED.match(value) if isinstance(value, str) else None
    if not match:
        return AUTOMATIC
    return CHECKED if match[1].casefold() == "claude" else VALIDATED


def note_state(text: str) -> str:
    keys = header(text)
    state = signed(keys.get("validado_por"))
    if state == AUTOMATIC:
        return state
    added = []
    for line in text.split("\n"):
        match = KEY_LINE.match(line)
        if not match:
            break
        if match[1].casefold() == "acrescimo" and match[2].strip():
            added.append(match[2].strip().startswith("conferido pelo Claude"))
    return state + ("" if not added else ADDED_CHECKED if all(added) else ADDED)


def checked_versions(root: Path) -> set[str]:
    """SHA-256 of each text the reviewer checked, and of those texts with additions of the cycle.

    Any other text was changed by hand since then: its header still says Claude, but nobody checked it.
    """
    good, additions = set(), []
    for path in (root / REVIEWS).glob("*.json"):
        row = json.loads(path.read_bytes())
        if row.get("state") == "DONE" and row.get("after_sha256"):
            good.add(row["after_sha256"])
    for path in (root / COMMITS).glob("*/*/receipt.json"):
        journal = json.loads((path.parent / "journal.json").read_bytes())
        before = {i["target_path"]: i.get("before_sha256") for i in journal["items"]}
        additions += [(before.get(i["target_path"]), i["content_sha256"])
                      for i in json.loads(path.read_bytes())["items"]]
    size = -1
    while size != len(good):
        size = len(good)
        good |= {after for old, after in additions if old in good}
    return good


def indexes(root: Path) -> list[Path]:
    base = root / LIBRARY
    return [p for p in (base / "MASTER_INDEX.md", *sorted(base.glob("*/INDEX.md"))) if p.is_file()]


def without_layer(raw: bytes) -> bytes:
    text = raw.decode("utf-8").partition("\n" + PROJECT_NOTES)[0]
    if len(text.encode("utf-8")) != len(raw):
        text += "\n"
    return "\n".join(STATE_SUFFIX.sub(r"\1", line) for line in text.split("\n")).encode("utf-8")


def strip_local(root: Path) -> None:
    """The mirror gets the exact bytes E3 wrote. Nothing is changed on Drive."""
    for path in indexes(root):
        raw = path.read_bytes()
        plain = without_layer(raw)
        if plain != raw:
            path.write_bytes(plain)


def project_lines(root: Path, link: str, remote: Any = None, lowered: Any = ()) -> list[str]:
    lines = []
    for path in (root / RECEIPTS).glob("*.json"):
        try:
            row = json.loads(path.read_bytes())
            if row["state"] != "DONE":
                continue
            title = re.search(r"(?m)^# (.+)$", row["text"])
            name = title[1].strip() if title else row["path"].rsplit("/", 1)[-1]
            # The state comes from the receipt: the text may quote anything it was read from.
            state = AUTOMATIC if path.stem in lowered else signed(row.get("validado_por"))
            if state != AUTOMATIC and remote is not None:
                there = seen_there(remote, row["folder_id"], row["path"])
                if there != row["text"].encode("utf-8"):
                    state = AUTOMATIC  # changed by hand, or not seen now: nothing is promised
            lines.append(f"- {markdown_link(name, link.replace('{id}', row['folder_id']))} `{row['path']}` - "
                         + state)
        except (ValueError, KeyError, TypeError):
            continue  # one unreadable receipt never hides the other notes
    return sorted(lines, key=str.casefold)


def with_layer(root: Path, path: Path, link: str = "{id}", remote: Any = None, lowered: Any = ()) -> bytes:
    relative = path.relative_to(root).as_posix()
    checked = checked_versions(root)
    lines = []
    for line in without_layer(path.read_bytes()).decode("utf-8").split("\n"):
        entry = parse_link_entry(line, relative.rsplit("/", 1)[0])
        note = root / entry[3] if entry else None
        if note is not None and note.is_file():
            raw = note.read_bytes()
            text = raw.decode("utf-8")
            unsure = entry[3] in lowered or header(text).get("record_id") in lowered
            state = AUTOMATIC if unsure else note_state(text)
            if hashlib.sha256(raw).hexdigest() not in checked:  # changed by hand after Claude's check
                state = AUTOMATIC if state.startswith(CHECKED) else state.replace(ADDED_CHECKED, ADDED)
            line += " - " + state
        lines.append(line)
    text = "\n".join(lines)
    notes = project_lines(root, link, remote, lowered) if relative == MASTER else []
    if notes:
        text += PROJECT_NOTES + "\n" + "\n".join(notes) + "\n"
    return text.encode("utf-8")


def publish(root: Path, remote: Any, shipper: Any, lowered: Any = ()) -> int:
    """Puts the layer on Drive, only where Drive differs. Lowered notes are shown as automatic."""
    there = {r["path"]: r["sha256"] for r in remote.list_texts(LIBRARY, MAX_NOTE_BYTES)}
    link = load_link(remote, "folder_link")  # kept with the private map, never in the code
    # A note changed on Drive since the cycle read it: its word is not known here.
    lowered = {*lowered, *(p.relative_to(root).as_posix() for p in (root / LIBRARY).rglob("*.md")
                           if there.get(p.relative_to(root / LIBRARY).as_posix())
                           != hashlib.sha256(p.read_bytes()).hexdigest())}
    changed = 0
    for path in indexes(root):
        raw = with_layer(root, path, link, remote, lowered)
        if there.get(path.relative_to(root / LIBRARY).as_posix()) != hashlib.sha256(raw).hexdigest():
            shipper.sync_write(path, raw)
            changed += 1
    return changed
