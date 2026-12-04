#!/usr/bin/env python3
"""Copy the debrid clients from Riven, verbatim.

    sync_upstream.py            restore the pinned commits
    sync_upstream.py --check    fail if the vendored files differ from the pins
    sync_upstream.py --update   move the pins to the newest commit of each branch
"""

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "upstream.json"
VENDOR = ROOT / "debriddl" / "vendor"


def get(url: str) -> bytes:
    headers = {"User-Agent": "DebridDl-sync"}
    if (token := os.environ.get("GITHUB_TOKEN")) and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
        return r.read()


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--update", action="store_true")
    args = parser.parse_args()

    manifest = json.loads(MANIFEST.read_text())
    drift = []
    for source in manifest["sources"].values():
        repo = source["repo"]
        if args.update or not source["commit"]:
            head = json.loads(get(f"https://api.github.com/repos/{repo}/commits/{source['branch']}"))
            newest = head["sha"]
        else:
            newest = source["commit"]
        changed = False
        for name in source["files"]:
            data = get(f"https://raw.githubusercontent.com/{repo}/{newest}/src/{name}")
            target = VENDOR / name
            if target.exists() and target.read_bytes() == data:
                continue
            changed = True
            drift.append(f"{repo}: {name}")
            if not args.check:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        # An upstream commit that touches none of our files is not worth a bump.
        if not args.check and (changed or not source["commit"]):
            source["commit"] = newest

    if not args.check:
        MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
    for line in drift:
        print(line)
    return 1 if args.check and drift else 0


sys.exit(main())
