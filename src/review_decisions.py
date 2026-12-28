#!/usr/bin/env python3
"""Applies the reviewer's decisions about files waiting in TO_REVIEW.

The reviewer can only create files, so each decision is one JSON file in
REVIEW_DECISIONS and this cycle is what acts on it:

  SERVE      the reviewer's own description becomes a text source and follows the
             normal path (E1 evidence, E2, E3). Only when its note is settled and
             proven on Drive does the file leave: to "Referências visuais" when
             the reviewer said it is worth seeing again, else to "Analisados".
  SEM_USO    the file goes to the Drive trash (30 days to recover it).
  PERGUNTAR  nothing is touched; it is only counted.

The file in TO_REVIEW is never opened or sent anywhere. The newest decision about
a file wins, even after it was applied or refused; it counts only for the file as
it was then, so a file changed after its decision, or since this cycle put it
there, waits for a new one. Receipts are named by the decision's own SHA-256, so
nothing is applied twice; OPEN remembers what a decision is about, PLANNED is
written before a move and DONE after it was seen.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

import drop_exit
import e1_source_prepare
import visual_originals
from e1_source_extract import MAX_PLAIN_TEXT_BYTES, encode

DECISIONS = "99_INBOX/CURATION/REVIEW_DECISIONS"
RECEIPTS = "99_INBOX/CURATION/REVIEW_RECEIPTS"
CHOICES = {"SERVE", "SEM_USO", "PERGUNTAR"}
KEYS = {"schema_version", "file_id", "decisao", "titulo", "descricao", "tipo", "fonte_publica"}
VISUAL = "referencia_visual"  # schema 2 has this true/false answer; schema 1 means false
MAX_DECISION_BYTES = 16 * 1024
MAX_DECISIONS = 200
FILE_ID = re.compile(r"^[A-Za-z0-9_-]{4,100}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
URL = re.compile(r"^https://[^\s@<>\"]{4,300}$")
COUNTS = ("pending", "invalid", "asked", "missing", "stale", "unread", "to_note", "saved", "not_saved", "unused", "unconfirmed")


def text(value: Any, low: int, high: int) -> str | None:
    clean = value.strip() if isinstance(value, str) else ""
    return clean if low <= len(clean) <= high else None


def parse(raw: Any) -> dict[str, Any] | None:
    """A valid decision, or None. Anything unexpected is invalid, never guessed."""
    try:
        row = json.loads(raw.decode("utf-8")) if isinstance(raw, bytes) and len(raw) <= MAX_DECISION_BYTES else None
    except (ValueError, RecursionError):
        return None
    if (not isinstance(row, dict) or type(row.get("schema_version")) is not int
            or (row["schema_version"], set(row)) not in ((1, KEYS), (2, KEYS | {VISUAL}))
            or not isinstance(row.get(VISUAL, False), bool)
            or not isinstance(row["decisao"], str)
            or not isinstance(row["file_id"], str) or not FILE_ID.fullmatch(row["file_id"])
            or row["decisao"] not in CHOICES):
        return None
    if row["decisao"] != "SERVE":
        return {"file_id": row["file_id"], "decisao": row["decisao"]}
    title, body, kind = text(row["titulo"], 3, 120), text(row["descricao"], 40, 5000), text(row["tipo"], 2, 40)
    link = row["fonte_publica"]
    if None in (title, body, kind) or (link is not None and not (isinstance(link, str) and URL.fullmatch(link))):
        return None
    reading = {"about": f"{title} ({kind})",
               "visible_text": [" ".join(line.split()) for line in body.splitlines() if line.strip()]}
    if link:
        reading["links"] = [link]
    if len(encode(reading)) > MAX_PLAIN_TEXT_BYTES:
        return None
    return {"file_id": row["file_id"], "decisao": "SERVE", "reading": reading, "visual": row.get(VISUAL, False)}


def about(raw: bytes, path: str) -> str | None:
    """The file an unusable decision talks about, so that an older one does not act instead."""
    try:
        named = json.loads(raw)["file_id"]
        if isinstance(named, str) and FILE_ID.fullmatch(named):
            return named
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    named = path.rsplit("/", 1)[-1].removesuffix(".json").partition("__")[0]
    return named if FILE_ID.fullmatch(named) else None


def arrived(root: Path) -> dict[str, str]:
    """Bytes of the files this cycle itself put in TO_REVIEW."""
    rows = [json.loads(p.read_bytes()) for p in (root / drop_exit.EXITS).glob("*.json")]
    rows.sort(key=lambda r: r.get("day", ""))  # the last arrival counts
    return {r["file_id"]: r["sha256"] for r in rows if r["destination"] == drop_exit.TO_REVIEW and r["state"] == "DONE"}


def changed(file: dict, decision: dict, before: dict[str, str]) -> bool:
    return file["mtime"] > decision["mtime"] or before.get(file["id"], file["sha256"]) != file["sha256"]


def idle(choice: dict, mtime: Any, files: dict, before: dict[str, str]) -> str | None:
    """Why a decision has nothing to do now, as the name of its count."""
    if choice["decisao"] == "PERGUNTAR":
        return "review_asked"
    if choice["file_id"] not in files:
        return "review_missing"
    if changed(files[choice["file_id"]], {"mtime": mtime}, before):
        return "review_stale"
    return None


def receipt(root: Path, sha: str) -> dict[str, Any]:
    path = root / RECEIPTS / f"{sha}.json"
    return json.loads(path.read_bytes()) if path.is_file() else {}


def note(shipper: Any, root: Path, sha: str, state: str, **fields: Any) -> None:
    body = {**receipt(root, sha), "schema_version": 1, "decision_sha256": sha, "state": state, **fields}
    shipper.sync_write(root / RECEIPTS / f"{sha}.json",
                       (json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))


def waiting(remote: Any) -> dict[str, dict[str, Any]]:
    """Files a decision may still move, by Drive ID. A repeated path is ambiguous."""
    rows = remote.list_review()
    paths = [r["path"] for r in rows]
    return {r["id"]: r for r in rows
            if paths.count(r["path"]) == 1}


def intake(root: Path, remote: Any, shipper: Any, day: str) -> tuple[list[dict], dict[str, int]]:
    """Newest open decision of each file; SERVE texts are stored as evidence."""
    counts = {"review_" + key: 0 for key in COUNTS}
    listed = remote.list_decisions()
    if not listed:
        return [], counts
    if unread := sum(r.get("unread", False) for r in listed):
        counts["review_unread"] += unread  # they may be the newest words: decide nothing now
        return [], counts
    names = [r["path"] for r in listed]
    files, before = waiting(remote), arrived(root)
    newest: dict[str, dict] = {}
    seen: set[str | None] = set()  # files whose newest word was already found: older ones never act
    reads = 0
    for row in sorted(listed, key=lambda r: (r["mtime"], r["path"]), reverse=True):
        sha = row["sha256"]
        if not isinstance(sha, str) or not SHA.fullmatch(sha) or names.count(row["path"]) != 1:
            counts["review_invalid"] += 1
            seen.add(about(b"", row["path"]))
            continue
        known = receipt(root, sha)
        if known.get("state") not in {None, "PLANNED", "OPEN"}:
            seen.add(known.get("file_id"))
            if known["state"] == "INVALID":  # the same bytes may come under another file's name
                seen.add(about(b"", row["path"]))
            continue
        if known.get("state") == "OPEN":  # already read once: no need to spend a read on it
            why = idle(known, row["mtime"], files, before)
            if known["file_id"] in seen or why:
                if known["file_id"] not in seen:
                    seen.add(known["file_id"])
                    counts[why] += 1
                continue
        if reads == MAX_DECISIONS:
            break  # the rest is older and waits
        reads += known.get("state") != "PLANNED"  # a started move is always looked at again
        raw = remote.read(DECISIONS + "/" + row["path"]) if row["size"] <= MAX_DECISION_BYTES else b""
        if not isinstance(raw, bytes) or (
                row["size"] <= MAX_DECISION_BYTES and hashlib.sha256(raw).hexdigest() != sha):
            # It may be the newest word about any of the files: decide nothing now.
            counts["review_unread"] += 1
            return [], counts
        found = parse(raw)
        if found is None:
            counts["review_invalid"] += 1
            named = about(raw, row["path"])
            seen.add(named)
            note(shipper, root, sha, "INVALID", file_id=named)
            continue
        if not known:
            note(shipper, root, sha, "OPEN", file_id=found["file_id"], decisao=found["decisao"])
        if found["file_id"] not in seen:
            seen.add(found["file_id"])
            newest[found["file_id"]] = {**found, "sha": sha, "mtime": row["mtime"]}
    if not newest:
        return [], counts
    rows = []
    for file_id, found in newest.items():
        if receipt(root, found["sha"]).get("state") == "PLANNED":
            rows.append(found)  # an interrupted cycle: apply() finishes it
            continue
        why = idle(found, found["mtime"], files, before)
        if why:
            counts[why] += 1
        else:
            rows.append(found)
            if found["decisao"] == "SERVE" and not (
                    root / e1_source_prepare.RECEIPTS / f"{found['sha']}.json").is_file():
                name = files[file_id]["path"].rsplit("/", 1)[-1]
                e1_source_prepare.store_reading(root, found["sha"], found["reading"], day,
                                                {"name": name, "file_id": file_id, "dropped": "",
                                                 **({"visual": True} if found["visual"] else {})})
                counts["review_to_note"] += 1
    counts["review_pending"] = len(rows)
    return rows, counts


def settled(root: Path, sha: str, outcomes: dict) -> tuple[dict, dict] | None:
    path = root / e1_source_prepare.RECEIPTS / f"{sha}.json"
    if not path.is_file():
        return None
    package = json.loads(path.read_bytes())["package_id"]
    envelope = json.loads((root / e1_source_prepare.FILE_ROOT / f"{package}.json").read_bytes())
    item = e1_source_prepare.item_key(envelope)
    outcome = outcomes.get(item)
    if outcome is None:
        return None
    return outcome, {"sha256": sha, "settlement": outcome["receipt"], "record_id": outcome["record_id"],
                     "item_id": item, "reason": outcome["motivo"]}


def apply(root: Path, remote: Any, shipper: Any, rows: list[dict], counts: dict[str, int], day: str) -> None:
    if not rows:
        return
    outcomes, files, moved = drop_exit.final_outcomes(root), waiting(remote), []
    before = arrived(root)
    for row in rows:
        file, sha = files.get(row["file_id"]), row["sha"]
        if file is None:  # moved by a cycle that stopped before its receipt
            moved.append((row, receipt(root, sha)))
            continue
        if changed(file, row, before):
            counts["review_stale"] += 1
            continue
        if row["decisao"] == "SEM_USO":
            fields = {"destination": drop_exit.TRASH}
        else:
            result = settled(root, sha, outcomes)
            if result is None:
                continue  # its lot is still open: a later cycle
            outcome, proof = result
            if not drop_exit.noted(outcome):
                note(shipper, root, sha, "NOT_SAVED", file_id=row["file_id"],
                     reason=f"{outcome['acao']}_{outcome['motivo']}")
                counts["review_not_saved"] += 1
                continue
            if not drop_exit.proven(root, remote, proof):
                counts["review_unconfirmed"] += 1
                continue
            fields = {**proof, "destination": drop_exit.KEEP if row["visual"] else drop_exit.ANALYZED}
            fields["review_path"] = drop_exit.review_path({**fields, "path": file["path"], "file_id": row["file_id"]})
        fields["source_sha256"] = file["sha256"]
        note(shipper, root, sha, "PLANNED", file_id=row["file_id"], path=file["path"], day=day, **fields)
        # Last look right before moving: still the same file and bytes at that path.
        if file["sha256"] is None or waiting(remote).get(row["file_id"]) != file:
            counts["review_unconfirmed"] += 1
            continue
        if fields["destination"] == drop_exit.TRASH:
            remote.trash(file["path"], drop_exit.REVIEW)
        else:
            remote.move(file["path"], fields["review_path"], drop_exit.REVIEW)
        moved.append((row, fields))
    for look in range(drop_exit.CONFIRM_LOOKS):  # Drive listings can lag a few seconds
        if not moved:
            break
        if look:
            time.sleep(drop_exit.CONFIRM_WAIT_SECONDS)
        inside, left = {r["id"] for r in remote.list_review()}, []
        seen_at = {drop_exit.TRASH: remote.trashed_ids(drop_exit.REVIEW),
                   drop_exit.KEEP: drop_exit.placed(remote, visual_originals.FOLDER),
                   drop_exit.ANALYZED: drop_exit.placed(remote, drop_exit.ANALYZED_FOLDER)}
        for row, plan in moved:
            found = seen_at.get(plan.get("destination"), {})
            here = found.get(row["file_id"]) if isinstance(found, dict) else None
            if row["file_id"] not in inside and (here["sha256"] == plan.get("source_sha256") if here
                                                 else row["file_id"] in found):
                note(shipper, root, row["sha"], "DONE", day=day, **({"review_path": here["path"]} if here else {}))
                counts["review_unused" if row["decisao"] == "SEM_USO" else "review_saved"] += 1
            else:
                left.append((row, plan))
        moved = left
    counts["review_unconfirmed"] += len(moved)
