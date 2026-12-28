#!/usr/bin/env python3
"""DROP_HERE exit: only what was not analysed yet stays in the inbox.

Runs after E3, inside the same single-writer cycle. A source leaves only when
its outcome is final and proven on the private Drive:

  its note was written, or is an identified existing note -> "Analisados"
  the same, but the note is about something to look at    -> "Referências visuais"
  not a social network screenshot (never sent to a model),
  refused by the model, or any doubt                      -> 99_INBOX/TO_REVIEW/<KIND>
  proven empty on this computer (a black picture)         -> Drive trash
  not analysed, or a technical failure                    -> stays in DROP_HERE

Every exit has a private receipt in 99_INBOX/CURATION/DROP_EXITS: PLANNED is
written before the move and DONE only after the move was seen on Drive, so an
interrupted cycle is finished by the next one and nothing is moved twice.

After ANALYZED_DAYS in "Analisados", expire() sends to the Drive trash (30 more
days to recover) only what this cycle put there and whose note is still proven.
Nothing here empties the trash or touches "Referências visuais".
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

import e1_source_prepare
import project_references
import visual_originals
from e1_source_extract import IMAGE_SUFFIXES, _kind
from e1_lote_prepare import LOTES, Storage, past_state
from e3_lote_state import LotStateError, related_paths, verify_settlement

EXITS = "99_INBOX/CURATION/DROP_EXITS"
REVIEW = "99_INBOX/TO_REVIEW"
ANALYZED_FOLDER = "Analisados"
ANALYZED_DAYS = 90
MAX_EXITS = 100
CONFIRM_LOOKS, CONFIRM_WAIT_SECONDS = 4, 5.0
TRASH, TO_REVIEW, KEEP, ANALYZED = "TRASH", "TO_REVIEW", "KEEP", "ANALYZED"
COUNT = {TRASH: "exit_trash", TO_REVIEW: "exit_review", KEEP: "exit_kept", ANALYZED: "exit_analyzed"}
FOLDERS = {"image": "IMAGES", "video": "VIDEOS", "audio": "AUDIO", "text": "TEXT",
           "document": "DOCUMENTS", "spreadsheet": "SPREADSHEETS", "link": "LINKS"}
# Nothing in it, or the pipeline's own test files.
EMPTY_REASONS = {"empty_media", "system_test_fixture"}
# The only files a model may see before the reviewer: a phone screenshot whose name
# says it was taken inside a social network. The end allows a copy ("(1)") and the
# tag this module adds when a file comes back from TO_REVIEW.
SOCIAL_SCREENSHOT = re.compile(
    r"(?i)^screenshot[_-]\d{8}[_-]\d{6}[_-](?:instagram|threads|tiktok|youtube|facebook|pinterest|linkedin"
    r"|reddit|twitter|x)(?:__[0-9a-f]{8}| ?\(\d{1,3}\)|~\d{1,3})*(\.[a-z]+)$")
NOT_SENT = "NOT_SOCIAL_SCREENSHOT"


class ExitError(Exception):
    pass


def direct(path: str) -> bool:
    """May this file be read by the model without waiting for the reviewer?"""
    match = SOCIAL_SCREENSHOT.match(path.rsplit("/", 1)[-1])
    return match is not None and match[1].lower() in IMAGE_SUFFIXES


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
        matches = {i["item_id"]: [m["record_id"] for m in i["matches"]] for i in json.loads(lot)["itens"]}
        for row in json.loads(raw_decisions)["decisoes"]:
            text = row["record_markdown"]
            placed = root / project_references.RECEIPTS / (row["item_id"] + ".json")
            known = matches[row["item_id"]] if row["acao"] == "UNCHANGED" else []
            if row["acao"] == "UNCHANGED" and row["target_record_id"]:
                known = [row["target_record_id"]]  # the note the model pointed at
            if row["motivo"] == project_references.REASON:
                stored = json.loads(placed.read_bytes()) if placed.is_file() else {}
                if stored.get("state") != "DONE":
                    final.discard(row["item_id"])  # its note is not in the project folder yet
                text, known = stored.get("text"), []
            output[row["item_id"]] = {
                "acao": row["acao"], "motivo": row["motivo"], "confianca": row["confianca"],
                "keep": visual_originals.marked(text),
                # "Already known" counts only when it can be only one note.
                "record_id": records.get(row["item_id"]) or (known[0] if len(known) == 1 else None),
                "receipt": LOTES + "/" + receipt}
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
    if noted(outcome):
        return KEEP if outcome["keep"] else ANALYZED, reason if reason == project_references.REASON else action
    return TO_REVIEW, action + "_" + str(reason)  # the model's refusal never discards a file


def noted(outcome: dict) -> bool:
    """What the file says is in a note that can be pointed at."""
    return outcome["motivo"] == project_references.REASON or (
        outcome["acao"] in {"CREATE", "UPDATE", "UNCHANGED"} and outcome["record_id"] is not None)


def plan(root: Path, listing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exit rows for the files now in DROP_HERE whose analysis is final."""
    outcomes = final_outcomes(root)
    rows = []
    for source in listing:
        sha = source.get("sha256")
        path = root / e1_source_prepare.RECEIPTS / f"{sha}.json"
        if not isinstance(sha, str) or not source.get("id"):
            continue
        if not direct(source["path"]):  # straight to the reviewer, whatever equal bytes said before
            rows.append({"sha256": sha, "file_id": source["id"], "path": source["path"],
                         "destination": TO_REVIEW, "reason": NOT_SENT,
                         "kind": _kind(PurePosixPath(source["path"]).suffix.lower()),
                         "package_id": None, "item_id": None, "record_id": None, "settlement": None})
            continue
        receipt = json.loads(path.read_bytes()) if path.is_file() else {}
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
    # Two files with one name cannot be told apart by path: they go together, and
    # different answers send all of them to review (two notes: the safer folder).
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
        answers = {row["destination"] for row in group}
        if len(answers) > 1:
            for row in group:
                row["destination"] = KEEP if answers == {KEEP, ANALYZED} else TO_REVIEW
        output += group
    return output


def exit_path(row: dict) -> str:
    tag = hashlib.sha256(row["file_id"].encode()).hexdigest()[:12]
    return f"{EXITS}/{row['sha256']}-{tag}.json"


def review_path(row: dict) -> str:
    name = PurePosixPath(row["path"])
    tag = hashlib.sha256(row["file_id"].encode()).hexdigest()[:8]
    folder = {KEEP: visual_originals.FOLDER, ANALYZED: ANALYZED_FOLDER}.get(
        row["destination"], REVIEW + "/" + FOLDERS.get(row.get("kind"), "OTHER"))
    return f"{folder}/{name.stem[:120]}__{tag}{name.suffix}"


def proven(root: Path, remote: Any, row: dict) -> bool:
    """The receipts that justify this exit are on Drive, byte for byte."""
    if row.get("reason") == NOT_SENT:
        return True  # no analysis to prove: it only moves to the reviewer's folder
    if row.get("reason") == project_references.REASON and not project_references.proven(root, remote, row["item_id"]):
        return False
    needed = [e1_source_prepare.RECEIPTS + "/" + row["sha256"] + ".json"]
    if row["settlement"]:
        needed.append(row["settlement"])
    if row["record_id"]:
        records = [p for p in (root / "00_LIBRARY").rglob("*.md")
                   if p.read_bytes().split(b"\n", 1)[0].strip() == b"RECORD_ID: " + row["record_id"].encode()]
        if len(records) != 1:
            return False
        needed.append(records[0].relative_to(root).as_posix())
    return all((root / rel).is_file() and remote.read(rel) == (root / rel).read_bytes() for rel in needed)


def placed(remote: Any, folder: str) -> dict[str, dict[str, Any]]:
    """What is really in a folder now: Drive ID -> full path and bytes."""
    return {r["id"]: {"path": folder + "/" + r["path"], "sha256": r["sha256"]}
            for r in remote.list_sources(folder) if r["id"]}


def write_state(shipper: Any, root: Path, row: dict, state: str, day: str, place: str | None = None) -> None:
    body = {"schema_version": 1, "state": state, "day": day, **row}
    if row["destination"] != TRASH:
        body["review_path"] = place or review_path(row)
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
    return [{k: v for k, v in r.items() if k not in {"schema_version", "state", "day", "review_path", "earlier"}}
            for r in rows if r.get("state") == "PLANNED"]


def confirm(root: Path, remote: Any, shipper: Any, rows: list[dict], day: str) -> int:
    """DONE only for the same file and bytes seen at the destination and gone from the inbox."""
    if not rows:
        return 0
    done = 0
    for look in range(CONFIRM_LOOKS):  # Drive listings can lag a few seconds
        if look:
            time.sleep(CONFIRM_WAIT_SECONDS)
        inbox = {r["id"] for r in remote.list_sources()}
        places = {TO_REVIEW: REVIEW, KEEP: visual_originals.FOLDER, ANALYZED: ANALYZED_FOLDER}
        seen_at = {where: remote.trashed_ids() if where == TRASH else placed(remote, places[where])
                   for where in {row["destination"] for row in rows}}
        waiting = []
        for row in rows:
            found = seen_at[row["destination"]]
            here = found.get(row["file_id"]) if isinstance(found, dict) else None
            if row["file_id"] not in inbox and (here["sha256"] == row["sha256"] if here
                                                else row["file_id"] in found):
                write_state(shipper, root, row, "DONE", day, here and here["path"])
                done += 1
            else:
                waiting.append(row)
        rows = waiting
        if not rows:
            break
    return done


def run(root: Path, remote: Any, shipper: Any, *, apply: bool, day: str) -> dict[str, int]:
    report = {**{key: 0 for key in COUNT.values()}, "exit_not_sent": 0, "exit_unconfirmed": 0}
    listing = remote.list_sources()
    present = {r["id"] for r in listing}
    if apply:
        # Finish what an interrupted cycle already moved.
        confirm(root, remote, shipper, [r for r in planned(root) if r["file_id"] not in present], day)
    rows = plan(root, listing)
    for row in rows:
        report[COUNT[row["destination"]]] += 1
        report["exit_not_sent"] += row["reason"] == NOT_SENT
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
        write_state(shipper, root, row, "PLANNED", day)
    # Last look right before moving: same file, same bytes.
    now = {(r["id"], r["path"], r["sha256"]) for r in remote.list_sources()}
    moved = []
    for row in ready:
        if (row["file_id"], row["path"], row["sha256"]) not in now:
            continue
        if row["destination"] == TRASH:
            remote.trash(row["path"])
        else:
            remote.move(row["path"], review_path(row))
        moved.append(row)
    # The listing, not the command's answer, says what happened.
    done = confirm(root, remote, shipper, moved, day)
    report["exit_unconfirmed"] = len(rows) - done
    return report


def expire(root: Path, remote: Any, shipper: Any, day: str) -> dict[str, int]:
    """Files that spent ANALYZED_DAYS in "Analisados" go to the Drive trash.

    Only a file this cycle moved there (same ID, place and bytes as its receipt)
    and whose note is still proven today. The rest stays and is counted.
    """
    import review_decisions
    report = {"expired": 0, "expire_held": 0}
    limit = (date.fromisoformat(day) - timedelta(days=ANALYZED_DAYS)).isoformat()
    due, resting = [], []
    for folder in (EXITS, review_decisions.RECEIPTS):
        for path in sorted((root / folder).glob("*.json")):
            row = json.loads(path.read_bytes())
            if (row.get("state") in {"DONE", "EXPIRING"} and row.get("destination") == ANALYZED
                    and row.get("day", "9999") <= limit):
                due.append((path, row))
            elif row.get("state") == "DONE" and row.get("destination") == ANALYZED:
                resting.append((path, row))
    if not due and not resting:
        return report
    listed: dict[str, list[dict]] = {}
    for source in remote.list_sources(ANALYZED_FOLDER):
        listed.setdefault(ANALYZED_FOLDER + "/" + source["path"], []).append(source)
    trashed = remote.trashed_ids(ANALYZED_FOLDER)

    def note(path: Path, row: dict, state: str) -> None:
        shipper.sync_write(path, (json.dumps({**row, "state": state}, ensure_ascii=False, sort_keys=True)
                                  + "\n").encode("utf-8"))

    # Looked at every cycle: a file a person took out is theirs, even if it comes back.
    gone = [(path, row) for path, row in resting
            if row["file_id"] not in {r["id"] for r in listed.get(row["review_path"], [])}]
    for path, row in gone[:MAX_EXITS]:
        note(path, row, "LEFT")
    going = []
    for path, row in due:
        place = row["review_path"]
        here = listed.get(place, [])
        if row["file_id"] not in {r["id"] for r in here}:
            if row["state"] == "EXPIRING" and row["file_id"] in trashed:
                note(path, row, "EXPIRED")  # an interrupted cycle had already moved it
            else:
                note(path, row, "LEFT")  # a person moved it: theirs now, even if it comes back
            continue
        sha = row.get("source_sha256", row["sha256"])  # a review receipt's sha256 is the decision's
        if (len(here) != 1 or here[0]["id"] != row["file_id"] or sha is None or here[0]["sha256"] != sha
                or not (row.get("record_id") or row.get("reason") == project_references.REASON)
                or not proven(root, remote, row)):
            report["expire_held"] += 1
        elif len(going) < MAX_EXITS:
            note(path, row, "EXPIRING")
            remote.trash(place.removeprefix(ANALYZED_FOLDER + "/"), ANALYZED_FOLDER)
            going.append((path, row))
    for look in range(CONFIRM_LOOKS):
        if not going:
            break
        if look:
            time.sleep(CONFIRM_WAIT_SECONDS)
        inside, trashed = remote.ids(ANALYZED_FOLDER), remote.trashed_ids(ANALYZED_FOLDER)
        left = []
        for path, row in going:
            if row["file_id"] in trashed and row["file_id"] not in inside:
                note(path, row, "EXPIRED")
                report["expired"] += 1
            else:
                left.append((path, row))
        going = left
    report["expire_held"] += len(going)
    return report
