#!/usr/bin/env python3
"""Marco 3 proof: real Drive + real Gemini, synthetic prefix only.

Seeds a unique private prefix with a tiny synthetic library, synthetic DROP_HERE
files (a social screenshot with a post, a useless one, a black one, and a text
that must never be read), and files in TO_REVIEW with the reviewer's decisions
(useful, useless) or none (a video that needs pictures). Runs two full cycles in
fresh mirrors (as separate runners would) and a third one 91 days later. Checks
that the picture was really read, settlement, idempotency, lease state, where
every file went and that "Analisados" expires to the trash. Then it purges ONLY
that prefix. Prints counts only.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import drop_exit  # noqa: E402
import e123_cloud_cycle as cycle  # noqa: E402
import review_decisions  # noqa: E402
import review_frames  # noqa: E402
from candidate_production_coordinator import read_state  # noqa: E402
from library_index_build import planned_indexes, validate_record  # noqa: E402

PROOF_ROOT = "99_INBOX/CANDIDATES/E123_CYCLE_PROOF"
PRIOR = "00_LIBRARY/02_WEB_DEVELOPMENT/UI_COMPONENTS/technology-prior-tool.md"
PRIVATE_TEXT = b"Personal note that no model may read before the reviewer.\n"
REVIEWED = {"titulo": "Pixel Rig Tool", "tipo": "ferramenta", "fonte_publica": None, "referencia_visual": False,
            "descricao": "Pixel Rig Tool is an open source library that enables skeletal rigging "
                         "workflows for 2D sprites in web games, with a JavaScript API."}
PICTURE_WORDS = ["Sprite Forge", "Turns any photo into a pixel art sprite sheet",
                 "Free and open source tool for game developers"]
NOISE_WORDS = ["Good morning", "Have a nice day my friends"]
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def synthetic_picture(directory: Path, name: str, lines: list[str]) -> bytes:
    path = directory / name
    draw = ",".join(f"drawtext=fontfile={FONT}:text='{line}':fontcolor=white:fontsize=34:x=40:y={900 + 90 * i}"
                    for i, line in enumerate(lines))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=" + ("navy" if lines else "black") + ":s=1080x2400", "-frames:v", "1",
                    *(["-vf", draw] if lines else []), str(path)], check=True, capture_output=True)
    return path.read_bytes()


PROJECT_NOTE = "PROJECT/Referências/Nota (bbbbbbbb).md"
CORRECTED = "The reviewer compared this note with its original."


def seed_note_reviews(remote: cycle.RcloneRemote, prefix: str) -> list[str]:
    """Two notes, one of the library and one of a project folder, with a correction for each."""
    old = "# Nota\n\nTexto antigo.\n"
    if not remote.write(PROJECT_NOTE, old.encode()):
        raise cycle.CycleError("seed_failed")
    dirs = json.loads(remote._run(["lsjson", "tl:" + prefix, "--dirs-only"]).stdout or b"[]")
    folder, = [d["ID"] for d in dirs if d["Name"] == "PROJECT"]
    path, item = PROJECT_NOTE.partition("/")[2], "b" * 20
    receipt = {"schema_version": 1, "item_id": item, "key": "P01", "folder_id": folder, "path": path,
               "text": old, "state": "DONE"}
    library = {r["path"]: r["mtime"] for r in remote.list_sources("00_LIBRARY")}
    seed = {f"{cycle.project_references.RECEIPTS}/{item}.json": receipt}
    for note_id, when, title in (("0123456789abcdef0123", library[PRIOR.partition("/")[2]], "Prior Tool"),
                                 (item, remote.project_modified(folder, path), "Nota")):
        seed[f"{cycle.note_review.DECISIONS}/{note_id}.json"] = {
            "schema_version": 1, "nota_id": note_id, "nota_modificada": when, "decisao": "CORRIGIR",
            "texto": f"# {title}\n\n## SUMMARY\n{title} retains existing knowledge. {CORRECTED}\n", "motivo": "proof"}
    for rel, body in seed.items():
        if not remote.write(rel, json.dumps(body, ensure_ascii=False).encode()):
            raise cycle.CycleError("seed_failed")
    return [PRIOR, PROJECT_NOTE]


def main() -> int:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        print("e123_proof status=SECRET_MISSING")
        return 2
    prefix = PROOF_ROOT + "/" + secrets.token_hex(12)
    remote = cycle.RcloneRemote("tl:" + prefix + "/")
    coordinator = "drive-lease:tl:" + prefix + "/" + cycle.LEASE_DIR
    ok = False
    try:
        baseline = ("RECORD_ID: 0123456789abcdef0123\nTYPE: TECHNOLOGY\nSTATUS: REFERENCE\n"
                    "DOMAIN: 02_WEB_DEVELOPMENT\nCATEGORY: UI_COMPONENTS\nTITLE: Prior Tool\n"
                    "# Prior Tool\n\n## SUMMARY\nPrior Tool retains existing knowledge.\n").encode()
        seed = {PRIOR: baseline, **planned_indexes([validate_record(PRIOR, baseline)])}
        drop, waiting = cycle.DROP + "/", drop_exit.REVIEW + "/VIDEOS/"
        seed[drop + "proof-note.txt"] = PRIVATE_TEXT
        seed[waiting + "useful.mp4"], seed[waiting + "useless.mp4"] = b"proof useful", b"proof useless"
        with tempfile.TemporaryDirectory(prefix="tl-proof-pictures-") as temp:
            for clock, words in (("100000", PICTURE_WORDS), ("110000", NOISE_WORDS), ("120000", [])):
                seed[f"{drop}Screenshot_20260101_{clock}_Instagram.jpg"] = synthetic_picture(
                    Path(temp), clock + ".jpg", words)
            video = Path(temp) / "big.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc=s=540x1200:d=12:r=10", str(video)], check=True, capture_output=True)
            seed[waiting + "big.mp4"] = video.read_bytes()
        for rel, raw in seed.items():
            if not remote.write(rel, raw) or remote.read(rel) != raw:
                raise cycle.CycleError("seed_failed")
        ids = {r["path"].rsplit("/", 1)[-1]: r["id"] for r in remote.list_review()}
        for name, choice in (("useful.mp4", "SERVE"), ("useless.mp4", "SEM_USO")):
            rel = f"{review_decisions.DECISIONS}/{ids[name]}.json"
            raw = json.dumps({"schema_version": 2, "file_id": ids[name], "decisao": choice, **REVIEWED}).encode()
            if not remote.write(rel, raw) or remote.read(rel) != raw:
                raise cycle.CycleError("seed_failed")
        corrected = seed_note_reviews(remote, prefix)
        review_frames.MIN_VIDEO_BYTES = 1000  # the synthetic video is small
        today = datetime.now(timezone.utc).date()
        with tempfile.TemporaryDirectory(prefix="tl-proof-") as temp:
            import e2_gemini_decide
            live = {"api_key": key, "reader": cycle.gemini_reader(key), "exits": "apply"}
            r1 = cycle.run_cycle(Path(temp) / "m1", remote, coordinator, day=today.isoformat(), **live)
            picture_read = any(b"sprite forge" in p.read_bytes().lower() for p in
                               (Path(temp) / "m1/99_INBOX/READY_FOR_ANALYSIS").glob("*/evidence-summary.json"))
            private_read = any(b"no model may read" in p.read_bytes().lower() for p in (Path(temp) / "m1").rglob("*.json"))
            # Items held for an unparseable answer in cycle 1 are reanalysed
            # once in cycle 2; nothing else may be decided again.
            retry = e2_gemini_decide.HOLD_CODES.get(e2_gemini_decide.REANALYSIS_CODE, 0)
            r2 = cycle.run_cycle(Path(temp) / "m2", remote, coordinator, day=today.isoformat(), **live)
            # What the model answered in cycle 1 came back from Drive, the same bytes.
            kept = [{p.name: p.read_bytes() for p in (Path(temp) / m / e2_gemini_decide.ANSWERS).glob("*.json")}
                    for m in ("m1", "m2")]
            analyzed = remote.ids(drop_exit.ANALYZED_FOLDER)
            r3 = cycle.run_cycle(Path(temp) / "m3", remote, coordinator,
                                 day=(today + timedelta(days=drop_exit.ANALYZED_DAYS + 1)).isoformat(), **live)
            expired = remote.trashed_ids(drop_exit.ANALYZED_FOLDER)
        frames = [r["path"] for r in remote.list_sources(review_frames.FRAMES)]
        left = len(remote.list_sources())
        settled = sum(r1["e3"].values())
        texts = [remote.read(rel) or b"" for rel in corrected]
        shown = (remote.read("00_LIBRARY/MASTER_INDEX.md") or b"").decode("utf-8")
        actions = {k: v for k, v in r1.items() if k.startswith("action_")}
        print("e123_proof cycle1 extracted=%d held=%d decisions=%d settled=%d writes=%d actions=%s"
              % (r1["e1_extracted"], r1["e1_held"], r1["e2_decisions"], settled,
                 r1["remote_writes"], json.dumps(actions, sort_keys=True)))
        print("e123_proof cycle1_reanalysis_items=%d" % retry)
        print("e123_proof model_invalid_to_hold=" + json.dumps(e2_gemini_decide.HOLD_CODES, sort_keys=True))
        print("e123_proof cycle2 extracted=%d decisions=%d settled=%d drop_new=%d"
              % (r2["e1_extracted"], r2["e2_decisions"], sum(r2["e3"].values()), r2["drop_new"]))
        print("e123_proof exits cycle1_trash=%d cycle1_review=%d cycle1_analyzed=%d not_sent=%d unconfirmed=%d left=%d"
              % (r1["exit_trash"], r1["exit_review"], r1["exit_analyzed"], r1["exit_not_sent"],
                 r1["exit_unconfirmed"], left))
        print("e123_proof reviewed saved=%d not_saved=%d unused=%d frames=%d analyzed=%d expired=%d"
              % (r1["review_saved"] + r2["review_saved"], r1["review_not_saved"], r1["review_unused"],
                 len(frames), len(analyzed), r3["expired"]))
        _, state, errors = read_state(coordinator)
        checks = {
            "cycle1_extracted_3": r1["e1_extracted"] == 3,
            "private_never_read": not private_read and r1["exit_not_sent"] == 1,
            "black_only_to_trash": r1["exit_trash"] == 1,
            "review_applied": r1["review_unused"] == 1 and ids["useless.mp4"] in remote.trashed_ids(drop_exit.REVIEW)
            and r1["review_unconfirmed"] == 0,
            "notes_corrected_once": (r1["notes_corrected"], r2["notes_corrected"], r1["notes_unconfirmed"]) == (2, 0, 0)
            and all(CORRECTED.encode() in t and b"Claude" in t for t in texts),
            "state_in_index": shown.count(" - conferida pelo Claude") == 2,
            "frames_made_once": r1["frames_videos"] == 1 and r2["frames_videos"] == 0
            and len(frames) > 1 and all(f.startswith(ids["big.mp4"] + "__") for f in frames),
            "analyzed_expired": len(analyzed) > 0 and r3["expired"] == len(analyzed) and analyzed <= expired,
            "picture_read": picture_read,
            "cycle1_decided": r1["e2_written"] == 1 and r1["e2_decisions"] >= 1,
            "answers_kept": r1["e2_answers_saved"] >= 1 and len(kept[0]) == 1
            and kept[0].items() <= kept[1].items(),
            "cycle1_settled": set(r1["e3"]) <= {"COMMITTED_RELEASED", "NO_WRITE_SETTLED"} and settled == 1,
            "cycle2_idempotent": (r2["e1_extracted"], r2["drop_new"]) == (0, 0) and (
                (r2["e2_decisions"], r2["e3"]) == (0, {}) if retry == 0 else
                r2["e2_decisions"] == retry and sum(r2["e3"].values()) == 1
                and set(r2["e3"]) <= {"COMMITTED_RELEASED", "NO_WRITE_SETTLED"}),
            # No-write lots settle without ever taking the lease, so "never
            # created" is as valid as FREE here.
            "lease_free": errors == ["coordinator_ref_missing"] or (
                not errors and isinstance(state, dict) and state.get("state") == "FREE"),
            # Only an item whose answer was unusable may still be waiting.
            "inbox_emptied": left <= retry and r1["exit_unconfirmed"] == 0,
            "markers_local_only": remote.read(cycle.e1_source_prepare.MARKER) is False,
        }
        print("e123_proof checks " + " ".join(f"{k}={int(v)}" for k, v in checks.items()))
        ok = all(checks.values())
    except cycle.UncertainRemote:
        print("e123_proof status=UNCERTAIN_STOPPED")
        return cycle.EXIT_UNCERTAIN
    except Exception as exc:
        print("e123_proof status=BLOCKED code=" + (str(exc) if type(exc).__name__ in {"CycleError", "DecisionError", "SourcePreparationError",
                                              "CommitFixtureError", "PreparationError"} else type(exc).__name__))
        return 2
    if ok:
        purge = remote._run(["purge", "tl:" + prefix], timeout=300)
        print("e123_proof cleanup=" + ("1" if purge.returncode == 0 else "0"))
        print("e123_proof status=PASS canonical_write_real_library=0")
        return 0
    print("e123_proof status=FAIL prefix_kept_for_inspection=1")
    return 2


if __name__ == "__main__":
    shutil.which("rclone") or sys.exit("rclone missing")
    raise SystemExit(main())
