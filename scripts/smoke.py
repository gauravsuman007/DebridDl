#!/usr/bin/env python3
"""Run an image against a fake provider and drive it with a real qBittorrent client.

Linux only (host networking). Usage: smoke.py IMAGE
"""

import subprocess
import sys
import time
from pathlib import Path

import qbittorrentapi

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.fake_debrid import CONTENT, FakeDebrid  # noqa: E402

HASH = "0123456789abcdef0123456789abcdef01234567"


def run(image: str, provider: str, port: int) -> None:
    fake = FakeDebrid()
    fake.ready = True
    base = f"{fake.url}/{provider}" + ("/" if provider == "alldebrid" else "")
    env = {
        "DEBRID_PROVIDER": provider, f"{provider.upper()}_API_KEY": "test-key", "DEBRID_API_URL": base,
        "QBT_PASSWORD": "smoke", "PORT": str(port), "POLL_INTERVAL": "5",
    }
    name = f"debriddl-smoke-{provider}"
    args = ["docker", "run", "-d", "--name", name, "--network", "host"]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    subprocess.run([*args, image], check=True)
    try:
        client = qbittorrentapi.Client(host=f"127.0.0.1:{port}", username="admin", password="smoke")
        for _ in range(60):
            try:
                client.auth_log_in()
                break
            except qbittorrentapi.APIConnectionError:
                time.sleep(1)
        assert client.app.version
        assert client.torrents_add(urls=f"magnet:?xt=urn:btih:{HASH}", tags="smoke") == "Ok."
        for _ in range(60):
            torrents = client.torrents_info()
            if torrents and torrents[0].progress == 1:
                break
            time.sleep(1)
        assert torrents[0].progress == 1, torrents
        assert len(client.torrents_files(torrent_hash=HASH)) == 2
        size = subprocess.check_output(
            ["docker", "exec", name, "stat", "-c", "%s", "/downloads/smoke/Release/video.mkv"]
        )
        assert int(size) == len(CONTENT[0])
        client.torrents_delete(torrent_hashes=HASH, delete_files=True)
        assert not client.torrents_info()
        print(f"{provider}: ok")
        if provider == "torbox":
            # With a password set, a wrong one must be refused.
            bad = qbittorrentapi.Client(host=f"127.0.0.1:{port}", username="x", password="y")
            try:
                bad.auth_log_in()
                raise AssertionError("wrong password accepted")
            except qbittorrentapi.LoginFailed:
                pass
        subprocess.run(["docker", "stats", "--no-stream", "--format", "memory: {{.MemUsage}}", name], check=True)
    finally:
        subprocess.run(["docker", "logs", name])
        subprocess.run(["docker", "rm", "-f", name])
        fake.shutdown()


for offset, provider in enumerate(("torbox", "realdebrid", "alldebrid", "debridlink")):
    run(sys.argv[1], provider, 18080 + offset)
