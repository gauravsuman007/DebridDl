"""Stand-ins for all four debrid APIs and their CDN, on localhost."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

CONTENT = {0: bytes(range(256)) * 8192, 1: b"subtitle"}
FILES = [("video.mkv", len(CONTENT[0])), ("Subs/en.srt", len(CONTENT[1]))]
DATE = "2030-01-01T00:00:00Z"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, status=200, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.route(b"")

    def do_POST(self):
        self.route(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    def do_DELETE(self):
        self.route(b"")

    def route(self, body):
        fake = self.server
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path
        if path.startswith("/cdn/"):
            return self.cdn(int(path.rsplit("/", 1)[1]))
        found = re.search(rb"btih(?::|%3[Aa])([0-9a-fA-F]{40})", body)
        if found:
            fake.infohash = found.group(1).decode().lower()
        form = {k: v[0] for k, v in parse_qs(body.decode("latin-1")).items()}
        _, provider, rest = path.split("/", 2)
        getattr(self, provider)(rest, query, form)

    def cdn(self, index):
        fake = self.server
        if fake.throttle:
            fake.throttle -= 1
            return self.send(b"slow down", 429, "text/plain")
        data = CONTENT[index]
        ranged = self.headers.get("Range")
        fake.ranges.append(ranged)
        if ranged:
            return self.send(data[int(ranged.split("=")[1].rstrip("-")):], 206, "application/octet-stream")
        self.send(data, 200, "application/octet-stream")

    def link(self, i):
        return f"{self.server.url}/cdn/{i}"

    # ------------------------------------------------------------- TorBox
    def torbox(self, rest, query, form):
        fake = self.server
        def ok(data=None):
            self.send({"success": True, "data": data})
        if rest == "user/me":
            return ok({"id": 1, "email": "a@b.test", "plan": 2, "is_subscribed": True,
                       "premium_expires_at": DATE, "created_at": DATE})
        if rest == "torrents/createtorrent":
            return ok({"torrent_id": 7})
        if rest == "torrents/mylist":
            torrent = {"id": 7, "hash": fake.infohash, "name": "Release", "size": 0, "progress": 0,
                       "download_state": "downloading", "files": None}
            if fake.ready:
                torrent.update(progress=1, download_state="cached", files=[
                    {"id": i, "name": f"Release/{n}", "size": s} for i, (n, s) in enumerate(fake.files)])
            return ok(torrent if "id" in query else [torrent])
        if rest == "torrents/requestdl":
            return ok(self.link(int(query["file_id"])))
        if rest == "torrents/controltorrent":
            fake.deleted.append("torbox")
            return ok()
        if rest == "queued/getqueued":
            return ok([])
        self.send({"success": False}, 404)

    # -------------------------------------------------------- Real-Debrid
    def realdebrid(self, rest, query, form):
        fake = self.server
        if rest == "user":
            return self.send({"id": 1, "username": "u", "email": "a@b.test", "premium": 999999,
                              "expiration": DATE, "points": 0})
        if rest == "torrents/addMagnet":
            return self.send({"id": "RD1"}, 201)
        if rest.startswith("torrents/selectFiles/"):
            fake.selected = True
            return self.send(b"", 204)
        if rest.startswith("torrents/info/"):
            status = ("downloaded" if fake.ready else "downloading") if fake.selected else "waiting_files_selection"
            return self.send({
                "id": "RD1", "filename": "Release", "original_filename": "Release", "hash": fake.infohash,
                "bytes": 0, "progress": 100 if fake.ready else 0, "status": status, "added": DATE,
                "files": [{"id": i + 1, "path": f"/{n}", "bytes": s, "selected": int(fake.selected)}
                          for i, (n, s) in enumerate(fake.files)],
                "links": [f"https://hoster.test/{i}" for i in range(len(fake.files))] if fake.ready else [],
            })
        if rest == "unrestrict/link":
            i = int(form["link"].rsplit("/", 1)[1])
            return self.send({"download": self.link(i), "filename": "f", "filesize": 1})
        if rest.startswith("torrents/delete/"):
            fake.deleted.append("realdebrid")
            return self.send(b"", 204)
        self.send({}, 404)

    # ---------------------------------------------------------- AllDebrid
    def alldebrid(self, rest, query, form):
        fake = self.server
        def ok(data):
            self.send({"status": "success", "data": data})
        if rest == "v4/user":
            return ok({"user": {"username": "u", "email": "a@b.test", "isPremium": True,
                                "premiumUntil": 1893456000, "fidelityPoints": 0}})
        if rest == "v4/magnet/upload":
            return ok({"magnets": [{"id": 5, "magnet": "m", "hash": fake.infohash,
                                    "name": "Release", "size": 1, "ready": False}]})
        if rest == "v4.1/magnet/status":
            files = None
            if fake.ready:
                (video, size), (sub, sub_size) = fake.files if len(fake.files) == 2 else (fake.files[0], (None, 0))
                files = [{"n": video, "s": size, "l": self.link(0)}]
                if sub:
                    files.append({"n": "Subs", "e": [{"n": sub.split("/")[-1], "s": sub_size, "l": self.link(1)}]})
            return ok({"magnets": {"id": 5, "filename": "Release", "size": 1,
                                   "status": "Ready" if fake.ready else "Downloading",
                                   "statusCode": 4 if fake.ready else 1, "uploadDate": 1, "completionDate": 0,
                                   "files": files}})
        if rest == "v4/link/unlock":
            return ok({"link": query["link"], "filename": "f", "filesize": 1})
        if rest == "v4/magnet/delete":
            fake.deleted.append("alldebrid")
            return ok({"message": "deleted"})
        self.send({}, 404)

    # -------------------------------------------------------- Debrid-Link
    def debridlink(self, rest, query, form):
        fake = self.server
        def ok(value):
            self.send({"success": True, "value": value})
        if rest == "account/infos":
            return ok({"username": "u", "email": "a@b.test", "accountType": 1, "premiumLeft": 999999, "pts": 0})
        if rest == "seedbox/add":
            return ok({"id": "DL1", "name": "Release", "hashString": fake.infohash, "status": 4})
        if rest == "seedbox/list":
            return ok([{
                "id": "DL1", "name": "Release", "hashString": fake.infohash, "status": 100 if fake.ready else 4,
                "created": 1, "totalSize": 1, "downloadPercent": 100 if fake.ready else 0, "isZip": False,
                "files": [{"id": str(i), "name": n, "size": s, "downloadUrl": self.link(i), "downloadPercent": 100}
                          for i, (n, s) in enumerate(fake.files)] if fake.ready else [],
            }])
        if rest.startswith("seedbox/"):
            fake.deleted.append("debridlink")
            return ok([])
        self.send({"success": False, "error": "unknown"}, 404)


class FakeDebrid(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, host="127.0.0.1", port=0):
        super().__init__((host, port), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self.infohash, self.files = "0" * 40, list(FILES)
        self.ready, self.selected, self.throttle = False, False, 0
        self.deleted, self.ranges = [], []
        threading.Thread(target=self.serve_forever, daemon=True).start()


def point_at(url: str):
    """Aim the vendored clients at the fake."""
    from debriddl import providers  # noqa: F401  (puts vendor/ on sys.path)
    from program.services.downloaders.alldebrid import AllDebridAPI
    from program.services.downloaders.debridlink import DebridLinkAPI
    from program.services.downloaders.realdebrid import RealDebridAPI
    from program.services.downloaders.torbox import TorBoxAPI

    TorBoxAPI.BASE_URL = f"{url}/torbox"
    RealDebridAPI.BASE_URL = f"{url}/realdebrid"
    AllDebridAPI.BASE_URL = f"{url}/alldebrid/"
    DebridLinkAPI.BASE_URL = f"{url}/debridlink"
