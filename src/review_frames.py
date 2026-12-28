#!/usr/bin/env python3
"""Pictures of the big videos waiting in TO_REVIEW, so that a reviewer can see them.

The reviewer's connection cannot open a file above 10 MB. For each such video
without a decision, a few contact sheets (frames in time order, left to right,
top to bottom) are written once to a private Drive folder, named by the video's
Drive ID: <id>__01.jpg, <id>__02.jpg...

They are only for the reviewer: this module calls no model, and logs carry counts
only. The video itself is only read. When it leaves TO_REVIEW, its sheets go to
the Drive trash, and only the exact files recorded in the private receipt.
A video that fails is counted and tried on up to three days; it stops nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

import e1_source_extract
from ingest_video import ffprobe, video_metadata
from media_prepare import ffmpeg

FRAMES = "99_INBOX/CURATION/REVIEW_FRAMES"
RECEIPTS = "99_INBOX/CURATION/REVIEW_FRAME_RECEIPTS"
MIN_VIDEO_BYTES = 9_500_000   # a little under the reviewer's limit
MAX_VIDEOS, MAX_SECONDS, VIDEO_SECONDS = 30, 12 * 60, 180
MAX_DAYS = 3
MIN_FRAMES, MAX_FRAMES, SECONDS_PER_FRAME = 8, 16, 5
MAX_SHEET_BYTES = 2_000_000


def sheets(source: Path, out: Path) -> None:
    """Runs in the decoder sandbox. Writes sheet-01.jpg... into `out`."""
    duration = video_metadata(ffprobe(source)).get("duration_seconds") or 0.0
    wanted = max(MIN_FRAMES, min(MAX_FRAMES, int(duration / SECONDS_PER_FRAME)))
    work = out / "frames"
    work.mkdir()
    count = 0
    for index in range(wanted):
        target = work / f"f{count + 1:02d}.jpg"
        got = ffmpeg("-loglevel", "error", "-ss", f"{duration * (index + 0.5) / wanted:.2f}", "-i", str(source),
                     "-frames:v", "1", "-vf", "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2",
                     "-q:v", "3", str(target))
        if got.returncode == 0 and target.is_file() and target.stat().st_size:
            count += 1
        else:
            target.unlink(missing_ok=True)
        if duration <= 0:
            break  # unknown length: the first picture is all we can ask for
    if not count:
        raise RuntimeError("video_undecodable")
    size = ffprobe(work / "f01.jpg")["streams"][0]
    tile = "4x1" if size["height"] > size["width"] else "2x2"
    got = ffmpeg("-loglevel", "error", "-framerate", "1", "-i", str(work / "f%02d.jpg"), "-vf",
                 f"scale={size['width']}:{size['height']},tile={tile}:padding=8", "-q:v", "5",
                 str(out / "sheet-%02d.jpg"))
    if got.returncode:
        raise RuntimeError("sheet_failed")


def receipt_path(file_id: str) -> str:
    return f"{RECEIPTS}/{hashlib.sha256(file_id.encode()).hexdigest()[:24]}.json"


def run(remote: Any, root: Path, shipper: Any, day: str, decided: set[str]) -> dict[str, int]:
    counts = {"frames_videos": 0, "frames_failed": 0, "frames_waiting": 0, "frames_removed": 0}
    inside = {r["id"]: r for r in remote.list_review()}
    base = root / RECEIPTS
    known = {}
    for path in sorted(base.glob("*.json")) if base.is_dir() else []:
        row = json.loads(path.read_bytes())
        known[row["file_id"]] = row

    def note(file_id: str, state: str, **fields: Any) -> None:
        body = {"schema_version": 1, "file_id": file_id, "state": state, "day": day, **fields}
        shipper.sync_write(root / receipt_path(file_id), (json.dumps(body, sort_keys=True) + "\n").encode("utf-8"))

    # The video left: its pictures leave too. A later cycle confirms they are gone.
    gone = [r for r in known.values() if r["state"] != "REMOVED" and r["file_id"] not in inside]
    there = remote.list_sources(FRAMES) if gone else []
    names = [r["path"] for r in there]
    listed = {(r["path"], r["sha256"]) for r in there}
    for row in gone:
        mine = [s for s in row.get("sheets", []) if (s["name"], s["sha256"]) in listed]
        for sheet in mine:
            if names.count(sheet["name"]) == 1:  # two files with one name: not ours to choose
                remote.trash(sheet["name"], FRAMES)
                counts["frames_removed"] += 1
        if not mine:
            note(row["file_id"], "REMOVED")

    paths = [r["path"] for r in inside.values()]
    deadline = time.monotonic() + MAX_SECONDS
    for file_id, video in sorted(inside.items()):
        suffix = PurePosixPath(video["path"]).suffix.lower()
        old = known.get(file_id, {})
        # Whatever a stopped attempt may have written stays on record until it is removed.
        earlier = old.get("sheets", [])
        if old.get("video_sha256") != video["sha256"]:
            old = {}  # another version of the video: new pictures
        if (suffix not in e1_source_extract.VIDEO_SUFFIXES or video["size"] < MIN_VIDEO_BYTES or file_id in decided
                or video["sha256"] is None or paths.count(video["path"]) != 1
                or old.get("state") == "DONE" or old.get("days", 0) >= MAX_DAYS):
            continue
        if counts["frames_videos"] + counts["frames_failed"] >= MAX_VIDEOS or time.monotonic() >= deadline:
            counts["frames_waiting"] += 1
            continue
        days = old.get("days", 0) + (old.get("day") != day)
        this = {"days": days, "video_sha256": video["sha256"]}
        try:
            made = make(remote, video, suffix)
        except Exception:  # this one video only; the reason could carry private text
            counts["frames_failed"] += 1
            note(file_id, "FAILED", **this, sheets=earlier)
            continue
        rows = [{"name": f"{file_id}__{n:02d}.jpg", "sha256": hashlib.sha256(raw).hexdigest()}
                for n, raw in enumerate(made, start=1)]
        ours = rows + [s for s in earlier if s not in rows]
        note(file_id, "PLANNED", **this, sheets=ours)
        if all(put(remote, r["name"], raw, {s["sha256"] for s in earlier if s["name"] == r["name"]})
               for r, raw in zip(rows, made)):
            note(file_id, "DONE", **this, sheets=ours)
            counts["frames_videos"] += 1
        else:
            counts["frames_failed"] += 1  # PLANNED: made again next time, under the same names
    return counts


def put(remote: Any, name: str, raw: bytes, ours: set[str]) -> bool:
    """Create one sheet. A file there that this module did not write is never replaced."""
    path = f"{FRAMES}/{name}"
    there = remote.read(path)
    if there is None or (there is not False and hashlib.sha256(there).hexdigest() not in ours):
        return False
    return remote.write(path, raw) and remote.read(path) == raw


def make(remote: Any, video: dict, suffix: str) -> list[bytes]:
    import drop_exit
    if video["size"] > e1_source_extract.MAX_INPUT_BYTES:
        raise RuntimeError("video_too_big")
    with tempfile.TemporaryDirectory(prefix="tl-frames-") as temp:
        source, out = Path(temp) / ("video" + suffix), Path(temp) / "out"
        out.mkdir()
        remote.download(video["path"], source, drop_exit.REVIEW)
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != video["sha256"]:
                raise RuntimeError("video_changed")
        if not e1_source_extract._run("review_frames.py", [str(source), "--out", str(out)], out,
                                      time.monotonic() + VIDEO_SECONDS):
            raise RuntimeError("video_undecodable")
        made = [p.read_bytes() for p in sorted(out.glob("sheet-*.jpg"))]
    if not made or any(not 0 < len(raw) <= MAX_SHEET_BYTES for raw in made):
        raise RuntimeError("sheet_invalid")
    return made


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    try:
        sheets(options.source, options.out)
    except Exception:
        raise SystemExit(2) from None
