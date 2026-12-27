#!/usr/bin/env python3
"""Marco 3 proof: real Drive + real Gemini, synthetic prefix only.

Seeds a unique private prefix with a tiny synthetic library and four synthetic
DROP_HERE files (useful text, useless text, a picture with a post, a black
picture), runs two full cycles in fresh mirrors (as separate runners would),
checks that the picture was really read, settlement, idempotency, lease state
and that analysed files left the inbox, then purges ONLY that prefix. Prints
counts only.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import e123_cloud_cycle as cycle  # noqa: E402
from candidate_production_coordinator import read_state  # noqa: E402
from library_index_build import planned_indexes, validate_record  # noqa: E402

PROOF_ROOT = "99_INBOX/CANDIDATES/E123_CYCLE_PROOF"
PRIOR = "00_LIBRARY/02_WEB_DEVELOPMENT/UI_COMPONENTS/technology-prior-tool.md"
SOURCES = {
    "proof-tool.txt": "Pixel Rig Tool is an open source library that enables skeletal rigging "
                      "workflows for 2D sprites in web games, with a JavaScript API.\n",
    "proof-noise.txt": "Grocery list: buy milk, eggs and bread tomorrow morning please.\n",
}
PICTURE_WORDS = ["Sprite Forge", "Turns any photo into a pixel art sprite sheet",
                 "Free and open source tool for game developers"]
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def synthetic_picture(directory: Path, name: str, lines: list[str]) -> bytes:
    path = directory / name
    draw = ",".join(f"drawtext=fontfile={FONT}:text='{line}':fontcolor=white:fontsize=34:x=40:y={200 + 90 * i}"
                    for i, line in enumerate(lines))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=" + ("navy" if lines else "black") + ":s=1000x700", "-frames:v", "1",
                    *(["-vf", draw] if lines else []), str(path)], check=True, capture_output=True)
    return path.read_bytes()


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
        seed.update({cycle.DROP + "/" + n: t.encode() for n, t in SOURCES.items()})
        with tempfile.TemporaryDirectory(prefix="tl-proof-pictures-") as temp:
            seed[cycle.DROP + "/proof-post.jpg"] = synthetic_picture(Path(temp), "post.jpg", PICTURE_WORDS)
            seed[cycle.DROP + "/proof-black.jpg"] = synthetic_picture(Path(temp), "black.jpg", [])
        for rel, raw in seed.items():
            if not remote.write(rel, raw) or remote.read(rel) != raw:
                raise cycle.CycleError("seed_failed")
        with tempfile.TemporaryDirectory(prefix="tl-proof-") as temp:
            import e2_gemini_decide
            live = {"api_key": key, "reader": cycle.gemini_reader(key), "exits": "apply"}
            r1 = cycle.run_cycle(Path(temp) / "m1", remote, coordinator, **live)
            picture_read = any(b"sprite forge" in p.read_bytes().lower() for p in
                               (Path(temp) / "m1/99_INBOX/READY_FOR_ANALYSIS").glob("*/evidence-summary.json"))
            # Items held for an unparseable answer in cycle 1 are reanalysed
            # once in cycle 2; nothing else may be decided again.
            retry = e2_gemini_decide.HOLD_CODES.get(e2_gemini_decide.REANALYSIS_CODE, 0)
            r2 = cycle.run_cycle(Path(temp) / "m2", remote, coordinator, **live)
        left = len(remote.list_sources())
        settled = sum(r1["e3"].values())
        actions = {k: v for k, v in r1.items() if k.startswith("action_")}
        print("e123_proof cycle1 extracted=%d held=%d decisions=%d settled=%d writes=%d actions=%s"
              % (r1["e1_extracted"], r1["e1_held"], r1["e2_decisions"], settled,
                 r1["remote_writes"], json.dumps(actions, sort_keys=True)))
        print("e123_proof cycle1_reanalysis_items=%d" % retry)
        print("e123_proof model_invalid_to_hold=" + json.dumps(e2_gemini_decide.HOLD_CODES, sort_keys=True))
        print("e123_proof cycle2 extracted=%d decisions=%d settled=%d drop_new=%d"
              % (r2["e1_extracted"], r2["e2_decisions"], sum(r2["e3"].values()), r2["drop_new"]))
        print("e123_proof exits cycle1_trash=%d cycle1_review=%d unconfirmed=%d left=%d"
              % (r1["exit_trash"], r1["exit_review"], r1["exit_unconfirmed"], left))
        _, state, errors = read_state(coordinator)
        checks = {
            "cycle1_extracted_4": r1["e1_extracted"] == 4,
            "picture_read": picture_read,
            "cycle1_decided": r1["e2_written"] == 1 and r1["e2_decisions"] >= 1,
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
