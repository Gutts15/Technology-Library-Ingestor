#!/usr/bin/env python3
"""DROP_HERE exit: only what was not analysed yet stays in the inbox.

Runs after E3, inside the same single-writer cycle. A source leaves only when
its outcome is final and proven on the private Drive:

  note created/updated, already known, or nothing useful -> Drive trash
  (recoverable for 30 days; never a permanent delete)
  the same, but the note is about something to look at    -> "Referências visuais"
  doubt (HOLD, weak evidence, format we cannot open)      -> 99_INBOX/TO_REVIEW/<KIND>
  not analysed, or a technical failure                    -> stays in DROP_HERE

Every exit has a private receipt in 99_INBOX/CURATION/DROP_EXITS: PLANNED is
written before the move and DONE only after the move was seen on Drive, so an
interrupted cycle is finished by the next one and nothing is moved twice.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path, PurePosixPath
from typing import Any

import e1_source_prepare
import project_references
import visual_originals
from e1_lote_prepare import LOTES, Storage, past_state
from e3_lote_state import LotStateError, related_paths, verify_settlement

EXITS = "99_INBOX/CURATION/DROP_EXITS"
REVIEW = "99_INBOX/TO_REVIEW"
MAX_EXITS = 100
CONFIRM_LOOKS, CONFIRM_WAIT_SECONDS = 4, 5.0
TRASH, TO_REVIEW, KEEP = "TRASH", "TO_REVIEW", "KEEP"
FOLDERS = {"image": "IMAGES", "video": "VIDEOS", "audio": "AUDIO", "text": "TEXT",
           "document": "DOCUMENTS", "spreadsheet": "SPREADSHEETS", "link": "LINKS"}
# Nothing in it, or the pipeline's own test files.
EMPTY_REASONS = {"empty_media", "system_test_fixture"}
CLEAR_REJECTS = {"IRRELEVANT", "DUPLICATE", "NO_NEW_INFORMATION"}
MIN_REJECT_CONFIDENCE = 0.8


class ExitError(Exception):
    pass


def final_outcomes(root: Path) -> dict[str, dict[str, Any]]:
    """item_id -> last settled decision, for items that will not be decided again."""
    store = Storage(root)
    if not (root / LOTES).is_dir():
        return {}
    final, _, _ = past_state(store)
    output: dict[str, dict[str, Any]] = {}
    for relative in store.past_lotes():  # sorted: a reanalysis overrides the first answer
        decisions, receipt = related_paths(relative)
        paths = [root / LOTES / p for p in (relative, decisions, receipt)]
        if not all(p.is_file() for p in paths):
            continue
        lot, raw_decisions, raw_receipt = (p.read_bytes() for p in paths)
        try:
            verify_settlement(lot, relative, raw_decisions, raw_receipt)
        except LotStateError:
            raise ExitError("settlement_invalid") from None
        records = {r["item_id"]: r["record_id"] for r in json.loads(raw_receipt)["resultados"]}
        for row in json.loads(raw_decisions)["decisoes"]:
            text = row["record_markdown"]
            placed = root / project_references.RECEIPTS / (row["item_id"] + ".json")
            if row["motivo"] == project_references.REASON and placed.is_file():
                text = json.loads(placed.read_bytes())["text"]
            output[row["item_id"]] = {
                "acao": row["acao"], "motivo": row["motivo"], "confianca": row["confianca"],
                "keep": visual_originals.marked(text),
                "record_id": records.get(row["item_id"]), "receipt": LOTES + "/" + receipt}
    return {key: value for key, value in output.items() if key in final}


def destination(receipt: dict, outcome: dict | None) -> tuple[str, str] | None:
    """(where, why) once the outcome is final; None while it is not."""
    held = receipt.get("held_reason")
    if receipt.get("state") == "HELD":
        if held is None:
            return None  # an older extractor that never really looked at it
        return (TRASH if held in EMPTY_REASONS else TO_REVIEW), held
    if outcome is None:
        return None
    action, reason = outcome["acao"], outcome["motivo"]
    leave = KEEP if outcome["keep"] else TRASH
    if reason == project_references.REASON:
        return leave, reason
    if action in {"CREATE", "UPDATE", "UNCHANGED"}:
        return leave, action
    if receipt.get("supersedes") and action == "REJECT":
        return TO_REVIEW, "REJECT_AGAIN"  # read twice because it came back: a person decides
    if action == "REJECT" and reason in CLEAR_REJECTS and outcome["confianca"] >= MIN_REJECT_CONFIDENCE:
        return TRASH, "REJECT_" + reason
    return TO_REVIEW, action + "_" + str(reason)


def plan(root: Path, listing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exit rows for the files now in DROP_HERE whose analysis is final."""
    outcomes = final_outcomes(root)
    rows = []
    for source in listing:
        sha = source.get("sha256")
        path = root / e1_source_prepare.RECEIPTS / f"{sha}.json"
        if not isinstance(sha, str) or not source.get("id") or not path.is_file():
            continue
        receipt = json.loads(path.read_bytes())
        if receipt.get("extractor_version", 1) < e1_source_prepare.EXTRACTOR_VERSION:
            continue
        envelope = json.loads((root / e1_source_prepare.FILE_ROOT / (receipt["package_id"] + ".json")).read_bytes())
        item = e1_source_prepare.item_key(envelope)
        outcome = outcomes.get(item)
        verdict = destination(receipt, outcome)
        if verdict is None:
            continue
        rows.append({"sha256": sha, "file_id": source["id"], "path": source["path"],
                     "destination": verdict[0], "reason": verdict[1], "kind": envelope["kind"],
                     "package_id": receipt["package_id"],
                     "item_id": item if outcome else None,
                     "record_id": outcome["record_id"] if outcome else None,
                     "settlement": outcome["receipt"] if outcome else None})
    # Two files with one name cannot be told apart by path: they go together,
    # and any doubt sends all of them to review.
    listed: dict[str, int] = {}
    for source in listing:
        listed[source["path"]] = listed.get(source["path"], 0) + 1
    by_path: dict[str, list[dict]] = {}
    for row in rows:
        by_path.setdefault(row["path"], []).append(row)
    output = []
    for path, group in by_path.items():
        if len(group) != listed[path]:
            continue
        for safer in (TO_REVIEW, KEEP):
            if any(row["destination"] == safer for row in group):
                for row in group:
                    row["destination"] = safer
                break
        output += group
    return output


def exit_path(row: dict) -> str:
    tag = hashlib.sha256(row["file_id"].encode()).hexdigest()[:12]
    return f"{EXITS}/{row['sha256']}-{tag}.json"


def review_path(row: dict) -> str:
    name = PurePosixPath(row["path"])
    tag = hashlib.sha256(row["file_id"].encode()).hexdigest()[:8]
    folder = (visual_originals.FOLDER if row["destination"] == KEEP
              else REVIEW + "/" + FOLDERS.get(row["kind"], "OTHER"))
    return f"{folder}/{name.stem[:120]}__{tag}{name.suffix}"


def proven(root: Path, remote: Any, row: dict) -> bool:
    """The receipts that justify this exit are on Drive, byte for byte."""
    if row.get("reason") == project_references.REASON and not project_references.proven(root, remote, row["item_id"]):
        return False
    needed = [e1_source_prepare.RECEIPTS + "/" + row["sha256"] + ".json"]
    if row["settlement"]:
        needed.append(row["settlement"])
    if row["record_id"]:
        record = next((p for p in (root / "00_LIBRARY").rglob("*.md")
                       if p.read_bytes().startswith(b"RECORD_ID: " + row["record_id"].encode())), None)
        if record is None:
            return False
        needed.append(record.relative_to(root).as_posix())
    return all(remote.read(rel) == (root / rel).read_bytes() for rel in needed)


def write_state(shipper: Any, root: Path, row: dict, state: str) -> None:
    body = {"schema_version": 1, "state": state, **row}
    if row["destination"] != TRASH:
        body["review_path"] = review_path(row)
    path = root / exit_path(row)
    if path.is_file():  # the file left before and came back: the earlier exit stays on record
        old = json.loads(path.read_bytes())
        earlier = old.pop("earlier", [])
        if old.get("package_id") != row["package_id"]:
            earlier.append(old)
        if earlier:
            body["earlier"] = earlier
    shipper.sync_write(path, (json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))


def planned(root: Path) -> list[dict[str, Any]]:
    base = root / EXITS
    rows = [json.loads(p.read_bytes()) for p in sorted(base.glob("*.json"))] if base.is_dir() else []
    return [{k: v for k, v in r.items() if k not in {"schema_version", "state", "review_path", "earlier"}}
            for r in rows if r.get("state") == "PLANNED"]


def confirm(root: Path, remote: Any, shipper: Any, rows: list[dict]) -> int:
    """DONE only for files seen at their destination and gone from the inbox."""
    if not rows:
        return 0
    done = 0
    for look in range(CONFIRM_LOOKS):  # Drive listings can lag a few seconds
        if look:
            time.sleep(CONFIRM_WAIT_SECONDS)
        inbox = {r["id"] for r in remote.list_sources()}
        trashed = remote.trashed_ids()
        seen_at = {TRASH: trashed, TO_REVIEW: remote.review_ids(), KEEP: remote.kept_ids()}
        waiting = []
        for row in rows:
            if row["file_id"] not in inbox and row["file_id"] in seen_at[row["destination"]]:
                write_state(shipper, root, row, "DONE")
                done += 1
            else:
                waiting.append(row)
        rows = waiting
        if not rows:
            break
    return done


def run(root: Path, remote: Any, shipper: Any, *, apply: bool) -> dict[str, int]:
    report = {"exit_trash": 0, "exit_review": 0, "exit_kept": 0, "exit_unconfirmed": 0}
    listing = remote.list_sources()
    present = {r["id"] for r in listing}
    if apply:
        # Finish what an interrupted cycle already moved.
        confirm(root, remote, shipper, [r for r in planned(root) if r["file_id"] not in present])
    rows = plan(root, listing)
    for row in rows:
        report[{TRASH: "exit_trash", TO_REVIEW: "exit_review", KEEP: "exit_kept"}[row["destination"]]] += 1
    if not apply:
        return report
    checked: dict[tuple, bool] = {}
    ready = []
    for row in rows:
        key = (row["sha256"], row["settlement"], row["record_id"], row["item_id"])
        if key not in checked:
            checked[key] = proven(root, remote, row)
        if checked[key]:
            ready.append(row)
    ready = [r for r in ready if sum(x["path"] == r["path"] for x in ready)
             == sum(x["path"] == r["path"] for x in rows)][:MAX_EXITS]
    for row in ready:
        write_state(shipper, root, row, "PLANNED")
    # Last look right before moving: same file, same bytes.
    now = {(r["id"], r["path"], r["sha256"]) for r in remote.list_sources()}
    moved = []
    for row in ready:
        if (row["file_id"], row["path"], row["sha256"]) not in now:
            continue
        if row["destination"] == TRASH:
            remote.trash(row["path"])
        else:
            remote.to_review(row["path"], review_path(row))
        moved.append(row)
    # The listing, not the command's answer, says what happened.
    done = confirm(root, remote, shipper, moved)
    report["exit_unconfirmed"] = len(rows) - done
    return report
