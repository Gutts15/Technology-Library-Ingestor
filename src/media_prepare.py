#!/usr/bin/env python3
"""Local, bounded media preparation for the multimodal reader.

Turns one image, video or audio file into what the reader model needs to
actually see and hear it: JPEG pictures/frames and one small mono MP3. Runs in
the killable decoder sandbox of e1_source_extract; no network, no model, no
credentials. Output: <out>/media.json plus <out>/media/*. Prints nothing private.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from ingest_video import build_keyframes, ffprobe, video_metadata

IMAGE_BOUND = 2000
MIN_FRAMES, MAX_FRAMES = 8, 16
MAX_AUDIO_SECONDS = 3000
BLANK_RANGE = 12       # max-min grey level of a black/white/plain picture
SILENCE_DB = -50.0
RAW_IMAGE_MIME = {".heic": "image/heic", ".heif": "image/heif"}
MAX_RAW_IMAGE = 4 * 1024 * 1024
VOLUME_RE = re.compile(r"max_volume:\s*(-?[0-9.]+|-inf) dB")


def ffmpeg(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *args],
                          capture_output=True, check=False)


def is_blank(picture: Path) -> bool:
    got = ffmpeg("-loglevel", "error", "-i", str(picture), "-frames:v", "1",
                 "-vf", "scale=64:64,format=gray", "-f", "rawvideo", "-")
    pixels = got.stdout
    if got.returncode or len(pixels) < 4096:
        return False  # unknown is never treated as empty
    return max(pixels[:4096]) - min(pixels[:4096]) <= BLANK_RANGE


def prepare_image(source: Path, media: Path) -> dict:
    target = media / "image.jpg"
    bound = str(IMAGE_BOUND)
    got = ffmpeg("-loglevel", "error", "-i", str(source), "-frames:v", "1", "-vf",
                 f"scale=w='if(gt(iw,ih),min(iw,{bound}),-2)':h='if(gt(iw,ih),-2,min(ih,{bound}))'",
                 "-q:v", "4", str(target))
    if got.returncode == 0 and target.is_file() and target.stat().st_size:
        return {"pictures": [{"file": target.name, "mime": "image/jpeg", "t": None}],
                "blank": is_blank(target)}
    target.unlink(missing_ok=True)
    mime = RAW_IMAGE_MIME.get(source.suffix.lower())
    raw = source.read_bytes()
    if mime is None or not 0 < len(raw) <= MAX_RAW_IMAGE or raw[4:8] != b"ftyp":
        raise RuntimeError("image_undecodable")
    # The reader accepts HEIC directly even where this ffmpeg cannot open it.
    (media / ("image" + source.suffix.lower())).write_bytes(raw)
    return {"pictures": [{"file": "image" + source.suffix.lower(), "mime": mime, "t": None}],
            "blank": False}


def prepare_audio(source: Path, media: Path) -> dict:
    target = media / "audio.mp3"
    got = ffmpeg("-loglevel", "info", "-i", str(source), "-vn", "-map", "0:a:0", "-t",
                 str(MAX_AUDIO_SECONDS), "-af", "volumedetect", "-ac", "1", "-ar", "16000",
                 "-c:a", "libmp3lame", "-b:a", "24k", str(target))
    if got.returncode or not target.is_file() or not target.stat().st_size:
        target.unlink(missing_ok=True)
        return {"audio": None, "audio_failed": True, "silent": False}
    level = VOLUME_RE.search(got.stderr.decode("utf-8", "replace"))
    silent = level is not None and (level[1] == "-inf" or float(level[1]) < SILENCE_DB)
    return {"audio": target.name, "audio_failed": False, "silent": silent}


def prepare_video(source: Path, out: Path, media: Path) -> dict:
    info = video_metadata(ffprobe(source))
    duration = info.get("duration_seconds") or 0.0
    wanted = max(MIN_FRAMES, min(MAX_FRAMES, MIN_FRAMES + int(duration // 20)))
    frames, _ = build_keyframes(source, out, duration, wanted, 0.30, 6)
    pictures = []
    for index, frame in enumerate(frames, start=1):
        name = f"frame-{index:02d}.jpg"
        (out / frame["path"]).rename(media / name)
        pictures.append({"file": name, "mime": "image/jpeg", "t": frame["timestamp_seconds"]})
    if not pictures and not info["has_audio"]:
        raise RuntimeError("video_undecodable")
    result = {"pictures": pictures, "duration": duration,
              "blank": bool(pictures) and all(is_blank(media / p["file"]) for p in pictures),
              "audio": None, "audio_failed": False, "silent": True}
    if info["has_audio"]:
        result.update(prepare_audio(source, media))
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("image", "video", "audio"))
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    media = args.out / "media"
    media.mkdir(parents=True, exist_ok=True)
    try:
        if args.kind == "image":
            result = prepare_image(args.source, media)
        elif args.kind == "video":
            result = prepare_video(args.source, args.out, media)
        else:
            result = {"pictures": [], "blank": True, **prepare_audio(args.source, media)}
            if result["audio"] is None:
                raise RuntimeError("audio_undecodable")
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError):
        print("media_prepare_error")
        return 2
    result = {"pictures": [], "audio": None, "audio_failed": False, "silent": True,
              "duration": None, **result}
    (args.out / "media.json").write_text(json.dumps(result), encoding="utf-8")
    print("media_prepare_ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
