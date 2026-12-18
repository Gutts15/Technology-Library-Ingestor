#!/usr/bin/env python3
"""Pure immutable E1/E3 lot settlement verifier.

A terminal receipt is an immutable sidecar, never a rewrite of lote.json.
This module has no I/O, network or write capabilities.
"""
from __future__ import annotations
import hashlib
import json
import re
from typing import Any

HEX20 = re.compile(r"^[0-9a-f]{20}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
LOT_PATH = re.compile(r"^(\d{4}-\d{2}-\d{2})/(lote(?:-\d{2})?\.json)$")
ACTIONS = {"CREATE", "UPDATE", "UNCHANGED", "REJECT", "HOLD"}


class LotStateError(ValueError):
    pass


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse(raw: bytes, *, limit: int) -> Any:
    if not raw or len(raw) > limit:
        raise LotStateError("sidecar_size_invalid")
    def unique(pairs):
        data = {}
        for k, v in pairs:
            if k in data:
                raise LotStateError("duplicate_json_key")
            data[k] = v
        return data
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise LotStateError("sidecar_json_invalid") from exc


# An item held only because Gemini's answer could not be parsed
# (model_response_invalid) is put in a later lot again, at most this many times.
# After that its HOLD is final.
REANALYSIS_CODE = "model_response_invalid"
REANALYSIS_LIMIT = 2


def reanalysis_path(relative_lot: str) -> str:
    """Immutable E2 sidecar naming the items of this lot to reanalyse."""
    match = LOT_PATH.fullmatch(relative_lot)
    if not match:
        raise LotStateError("lot_path_invalid")
    day, name = match.groups()
    return day + "/reanalise" + name[len("lote"):]


def _held_by_invalid_answer(decision: Any) -> bool:
    # The exact HOLD that E2 writes when it cannot use the model's answer.
    return (isinstance(decision, dict) and decision.get("acao") == "HOLD"
            and decision.get("motivo") == "MODEL_UNCERTAIN"
            and decision.get("confianca") == 0 and decision.get("record_markdown") is None)


def build_reanalysis(raw_lot: bytes, raw_decisions: bytes, item_ids: list[str]) -> dict:
    lote = parse(raw_lot, limit=200 * 1024)
    decisions = parse(raw_decisions, limit=400 * 1024)
    if not isinstance(lote, dict) or not isinstance(decisions, dict):
        raise LotStateError("document_not_object")
    held = {d.get("item_id") for d in decisions.get("decisoes") or []
            if _held_by_invalid_answer(d)}
    ids = sorted(set(item_ids))
    if not ids or len(ids) != len(item_ids) or any(i not in held for i in ids):
        raise LotStateError("reanalysis_items_invalid")
    return {"schema_version": 1, "lote_id": lote.get("lote_id"),
            "lote_sha256": sha(raw_lot), "decisoes_sha256": sha(raw_decisions),
            "code": REANALYSIS_CODE, "item_ids": ids}


def reanalysis_items(raw_lot: bytes, raw_decisions: bytes, raw_sidecar: bytes) -> set[str]:
    """Item IDs a valid sidecar marks for reanalysis (bound to lot and decisions)."""
    sidecar = parse(raw_sidecar, limit=16 * 1024)
    if (not isinstance(sidecar, dict)
            or set(sidecar) != {"schema_version", "lote_id", "lote_sha256",
                                "decisoes_sha256", "code", "item_ids"}
            or not isinstance(sidecar["item_ids"], list)
            or any(not isinstance(i, str) or not HEX20.fullmatch(i) for i in sidecar["item_ids"])):
        raise LotStateError("reanalysis_sidecar_invalid")
    expected = build_reanalysis(raw_lot, raw_decisions, sidecar["item_ids"])
    if sidecar != expected:
        raise LotStateError("reanalysis_sidecar_unbound")
    return set(sidecar["item_ids"])


def related_paths(relative_lot: str) -> tuple[str, str]:
    match = LOT_PATH.fullmatch(relative_lot)
    if not match:
        raise LotStateError("lot_path_invalid")
    day, name = match.groups()
    suffix = name[len("lote"):]
    return day + "/decisoes" + suffix, day + "/recibo" + suffix


def verify_settlement(
    raw_lot: bytes, relative_lot: str,
    raw_decisions: bytes, raw_receipt: bytes
) -> dict:
    decisions_path, receipt_path = related_paths(relative_lot)
    lote = parse(raw_lot, limit=200 * 1024)
    decisions = parse(raw_decisions, limit=400 * 1024)
    receipt = parse(raw_receipt, limit=120 * 1024)
    if not all(isinstance(v, dict) for v in (lote, decisions, receipt)):
        raise LotStateError("document_not_object")
    rows = lote.get("itens")
    choices = decisions.get("decisoes")
    results = receipt.get("resultados")
    if not all(isinstance(v, list) for v in (rows, choices, results)):
        raise LotStateError("rows_invalid")
    if not 1 <= len(rows) <= 20 or len(choices) != len(rows) or len(results) != len(rows):
        raise LotStateError("rows_count_mismatch")
    if (lote.get("schema_version") != 1 or lote.get("status") != "PRONTO"
            or not isinstance(lote.get("lote_id"), str)
            or decisions.get("schema_version") != 1
            or decisions.get("lote_id") != lote["lote_id"]
            or decisions.get("lote_sha256") != sha(raw_lot)
            or receipt.get("schema_version") != 1
            or receipt.get("lote_id") != lote["lote_id"]
            or receipt.get("lote_sha256") != sha(raw_lot)
            or receipt.get("decisoes_sha256") != sha(raw_decisions)
            or receipt.get("estado") != "APLICADO"
            or receipt.get("status_storage") != "IMMUTABLE_SIDECAR"
            or receipt.get("canonical_write_performed_by_receipt_planner") is not False):
        raise LotStateError("identity_binding_invalid")
    item_ids: list[str] = []
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("item_id"), str) or not HEX20.fullmatch(item["item_id"]):
            raise LotStateError("lot_item_invalid")
        item_ids.append(item["item_id"])
    if len(set(item_ids)) != len(item_ids):
        raise LotStateError("lot_duplicate_items")
    expected_ids = set(item_ids)
    actions: dict[str, str] = {}
    record_ids: dict[str, str] = {}
    for choice in choices:
        if not isinstance(choice, dict):
            raise LotStateError("decision_item_invalid")
        key, act = choice.get("item_id"), choice.get("acao")
        if not isinstance(key, str) or key not in expected_ids or key in actions or act not in ACTIONS:
            raise LotStateError("decision_item_unbound")
        actions[key] = act
        if act == "CREATE":
            record_ids[key] = hashlib.sha256(("e2-record-v1|" + key).encode("ascii")).hexdigest()[:20]
        elif act == "UPDATE":
            target = choice.get("target_record_id")
            if not isinstance(target, str) or not HEX20.fullmatch(target):
                raise LotStateError("decision_update_target_invalid")
            record_ids[key] = target
    seen: set[str] = set()
    changed = 0
    for result in results:
        if not isinstance(result, dict):
            raise LotStateError("result_item_invalid")
        key, act = result.get("item_id"), result.get("acao")
        if not isinstance(key, str) or key not in actions or key in seen or actions[key] != act:
            raise LotStateError("result_item_unbound")
        seen.add(key)
        before, after, record = (result.get(k) for k in ("before_sha256", "after_sha256", "record_id"))
        if act in {"CREATE", "UPDATE"}:
            changed += 1
            if (not isinstance(record, str) or not HEX20.fullmatch(record)
                    or not isinstance(after, str) or not HEX64.fullmatch(after)
                    or (act == "CREATE" and before is not None)
                    or (act == "UPDATE" and (not isinstance(before, str) or not HEX64.fullmatch(before)))):
                raise LotStateError("result_write_hash_invalid")
            if record != record_ids[key]:
                raise LotStateError("result_record_identity_invalid")
        elif any(v is not None for v in (before, after, record)):
            raise LotStateError("result_nonwrite_hash_invalid")
    if changed:
        if (receipt.get("index_verification") != "VERIFIED"
                or not all(isinstance(receipt.get(k), str) and HEX64.fullmatch(receipt[k])
                           for k in ("master_before_sha256", "master_after_sha256"))
                or not isinstance(receipt.get("transaction_id"), str)
                or not HEX20.fullmatch(receipt["transaction_id"])
                or not isinstance(receipt.get("commit_receipt_sha256"), str)
                or not HEX64.fullmatch(receipt["commit_receipt_sha256"])):
            raise LotStateError("committed_proof_missing")
    elif (receipt.get("index_verification") != "UNCHANGED"
          or receipt.get("transaction_id") is not None
          or receipt.get("commit_receipt_sha256") is not None):
        raise LotStateError("nonwrite_proof_invalid")
    # Receipts written before the record counts existed carry none of them.
    count_keys = ("records_created", "records_updated", "records_unchanged")
    present = [k for k in count_keys if k in receipt]
    if present:
        expected = {"records_created": "CREATE", "records_updated": "UPDATE",
                    "records_unchanged": "UNCHANGED"}
        if len(present) != len(count_keys) or any(
                type(receipt[k]) is not int
                or receipt[k] != sum(1 for a in actions.values() if a == expected[k])
                for k in count_keys):
            raise LotStateError("record_counts_invalid")
    return {"lote_id": lote["lote_id"], "settled": True, "writes": changed,
            "decisions_path": decisions_path, "receipt_path": receipt_path}
