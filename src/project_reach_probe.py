#!/usr/bin/env python3
"""Read-only check: can the cycle's own Drive connection list the folders in the
private project map? Prints counts only: no names, IDs, paths or provider text."""
from __future__ import annotations

import json
import re
import subprocess

MAP = "99_INBOX/CURATION/PROJECT_REFERENCES.json"
FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


def rclone(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["rclone", *args, "--log-level", "ERROR", "--retries", "1",
                           "--low-level-retries", "2"], capture_output=True, timeout=120, check=False)


def main() -> int:
    got = rclone("cat", "tl:" + MAP)
    if got.returncode:
        print("project_reach status=MAP_MISSING")
        return 2
    try:
        data = json.loads(got.stdout)
        targets = [*data["projects"], data["books"]]
        if not all(FOLDER_ID.fullmatch(t["folder_id"]) for t in targets):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        print("project_reach status=MAP_INVALID")
        return 2
    listed = right = 0
    for target in targets:
        # Same credential, another starting folder. Nothing is written.
        rows = rclone("lsjson", "tl:", "--drive-root-folder-id", target["folder_id"], "--max-depth", "1")
        if rows.returncode:
            continue
        listed += 1
        try:
            names = [str(r.get("Name")) for r in json.loads(rows.stdout or b"[]")]
        except ValueError:
            continue
        right += any(n.startswith(target["expects"]) for n in names)  # really that folder
    print(f"project_reach status=OK targets={len(targets)} listed={listed} right_folder={right} writes=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
