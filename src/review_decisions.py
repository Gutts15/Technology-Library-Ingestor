#!/usr/bin/env python3
"""Applies the reviewer's decisions about files waiting in TO_REVIEW.

The reviewer can only create files, so each decision is one JSON file in
REVIEW_DECISIONS and this cycle is what acts on it:

  SERVE      the reviewer's own description becomes a text source and follows the
             normal path (E1 evidence, E2, E3). Only when its note is settled and
             proven on Drive does the file leave for the Drive trash.
  SEM_USO    the file moves to "TO_REVIEW/Sem uso"; never to the trash.
  PERGUNTAR  nothing is touched; it is only counted.

The file in TO_REVIEW is never opened or sent anywhere. The newest decision about
a file wins. Receipts are named by the decision's own SHA-256, so nothing is
applied twice; PLANNED is written before a move and DONE after it was seen.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import drop_exit
import e1_source_prepare
from e1_source_extract import MAX_PLAIN_TEXT_BYTES, encode

DECISIONS = "99_INBOX/CURATION/REVIEW_DECISIONS"
RECEIPTS = "99_INBOX/CURATION/REVIEW_RECEIPTS"
UNUSED = "Sem uso"
CHOICES = {"SERVE", "SEM_USO", "PERGUNTAR"}
KEYS = {"schema_version", "file_id", "decisao", "titulo", "descricao", "tipo", "fonte_publica"}
MAX_DECISION_BYTES = 16 * 1024
MAX_DECISIONS = 200
FILE_ID = re.compile(r"^[A-Za-z0-9_-]{4,100}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
URL = re.compile(r"^https://[^\s@<>\"]{4,300}$")
COUNTS = ("pending", "invalid", "asked", "missing", "to_note", "saved", "not_saved", "unused", "unconfirmed")


def text(value: Any, low: int, high: int) -> str | None:
    clean = value.strip() if isinstance(value, str) else ""
    return clean if low <= len(clean) <= high else None


def parse(raw: Any) -> dict[str, Any] | None:
    """A valid decision, or None. Anything unexpected is invalid, never guessed."""
    try:
        row = json.loads(raw.decode("utf-8")) if isinstance(raw, bytes) and len(raw) <= MAX_DECISION_BYTES else None
    except ValueError:
        return None
    if (not isinstance(row, dict) or set(row) != KEYS or row["schema_version"] != 1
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
    return {"file_id": row["file_id"], "decisao": "SERVE", "reading": reading}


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
            if not r["path"].startswith(UNUSED + "/") and paths.count(r["path"]) == 1}


def intake(root: Path, remote: Any, shipper: Any, day: str) -> tuple[list[dict], dict[str, int]]:
    """Newest open decision of each file; SERVE texts are stored as evidence."""
    counts = {"review_" + key: 0 for key in COUNTS}
    listed = remote.list_decisions()
    names = [r["path"] for r in listed]
    newest: dict[str, dict] = {}
    for row in sorted(listed, key=lambda r: (r["mtime"], r["path"]))[-MAX_DECISIONS:]:
        sha = row["sha256"]
        if not isinstance(sha, str) or not SHA.fullmatch(sha) or names.count(row["path"]) != 1:
            counts["review_invalid"] += 1
            continue
        if receipt(root, sha).get("state") in {"DONE", "NOT_SAVED", "INVALID"}:
            continue
        found = parse(remote.read(DECISIONS + "/" + row["path"]) if row["size"] <= MAX_DECISION_BYTES else None)
        if found is None:
            counts["review_invalid"] += 1
            note(shipper, root, sha, "INVALID")
            continue
        newest[found["file_id"]] = {**found, "sha": sha}
    if not newest:
        return [], counts
    files, rows = waiting(remote), []
    for file_id, found in newest.items():
        if receipt(root, found["sha"]).get("state") == "PLANNED":
            rows.append(found)  # an interrupted cycle: apply() finishes it
        elif found["decisao"] == "PERGUNTAR":
            counts["review_asked"] += 1
        elif file_id not in files:
            counts["review_missing"] += 1
        else:
            rows.append(found)
            if found["decisao"] == "SERVE" and not (
                    root / e1_source_prepare.RECEIPTS / f"{found['sha']}.json").is_file():
                name = files[file_id]["path"].rsplit("/", 1)[-1]
                e1_source_prepare.store_reading(root, found["sha"], found["reading"], day,
                                                {"name": name, "file_id": file_id, "dropped": ""})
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


def apply(root: Path, remote: Any, shipper: Any, rows: list[dict], counts: dict[str, int]) -> None:
    if not rows:
        return
    outcomes, files, moved = drop_exit.final_outcomes(root), waiting(remote), []
    taken = {r["path"] for r in remote.list_review()}
    for row in rows:
        file, sha = files.get(row["file_id"]), row["sha"]
        if file is None:  # moved by a cycle that stopped before its receipt
            moved.append((row, receipt(root, sha).get("destination")))
            continue
        if row["decisao"] == "SEM_USO":
            target = f"{UNUSED}/{file['path']}"
            if target in taken:
                target = f"{UNUSED}/{sha[:8]}-{file['path'].rsplit('/', 1)[-1]}"
            fields = {"destination": UNUSED, "to": drop_exit.REVIEW + "/" + target}
        else:
            result = settled(root, sha, outcomes)
            if result is None:
                continue  # its lot is still open: a later cycle
            outcome, proof = result
            if outcome["acao"] not in {"CREATE", "UPDATE", "UNCHANGED"}:
                note(shipper, root, sha, "NOT_SAVED", file_id=row["file_id"],
                     reason=f"{outcome['acao']}_{outcome['motivo']}")
                counts["review_not_saved"] += 1
                continue
            if not drop_exit.proven(root, remote, proof):
                counts["review_unconfirmed"] += 1
                continue
            fields = {"destination": drop_exit.TRASH, "reason": outcome["acao"], "record_id": outcome["record_id"]}
        note(shipper, root, sha, "PLANNED", file_id=row["file_id"], path=file["path"], **fields)
        # Last look right before moving: still the same file at that path.
        if waiting(remote).get(row["file_id"], {}).get("path") != file["path"]:
            counts["review_unconfirmed"] += 1
            continue
        if fields["destination"] == UNUSED:
            remote.review_move(file["path"], fields["to"])
        else:
            remote.review_trash(file["path"])
        moved.append((row, fields["destination"]))
    for look in range(drop_exit.CONFIRM_LOOKS):  # Drive listings can lag a few seconds
        if not moved:
            break
        if look:
            time.sleep(drop_exit.CONFIRM_WAIT_SECONDS)
        now = remote.list_review()
        unused = {r["id"] for r in now if r["path"].startswith(UNUSED + "/")}
        inside, trashed, left = {r["id"] for r in now}, remote.review_trashed_ids(), []
        for row, where in moved:
            file_id = row["file_id"]
            if file_id in unused if where == UNUSED else (file_id in trashed and file_id not in inside):
                note(shipper, root, row["sha"], "DONE")
                counts["review_unused" if where == UNUSED else "review_saved"] += 1
            else:
                left.append((row, where))
        moved = left
    counts["review_unconfirmed"] += len(moved)
