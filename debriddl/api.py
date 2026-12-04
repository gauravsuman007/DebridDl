"""The subset of the qBittorrent Web API (v2) that download managers use."""

import hmac
import json
import logging
import os
import re
import secrets
import shutil
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .paths import PathError, save_path
from .providers import ProviderError, redact
from .torrent import parse_magnet, parse_torrent
from .version import USER_AGENT

log = logging.getLogger("debriddl")

MAX_BODY = 16 * 1024 * 1024
MAGNET = "magnet:"


def split(value: str, sep: str = ",") -> list[str]:
    return [v.strip() for v in value.split(sep) if v.strip()]


def parse_multipart(body: bytes, boundary: str):
    fields, files = {}, []
    for part in body.split(b"--" + boundary.encode())[1:-1]:
        head, found, value = part[2:].partition(b"\r\n\r\n")
        if not found:
            continue
        value = value.removesuffix(b"\r\n")
        text = head.decode("utf-8", "replace")
        name = re.search(r'\bname="([^"]*)"', text)
        if not name:
            continue
        if re.search(r'\bfilename="', text):
            files.append(value)
        else:
            fields[name.group(1)] = value.decode("utf-8", "replace")
    return fields, files


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch_source(url: str, hops: int = 5):
    """Resolve an http(s) link to (magnet, None) or (None, torrent bytes).

    Indexers often redirect a download link to a magnet.
    """
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(hops):
        if url.startswith(MAGNET):
            return url, None
        if urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("only magnet, http and https links are supported")
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with opener.open(request, timeout=30) as response:
                return None, response.read(MAX_BODY)
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location")
            if e.code not in (301, 302, 303, 307, 308) or not location:
                raise ValueError(f"torrent link answered HTTP {e.code}") from None
            url = urllib.parse.urljoin(url, location)
        except urllib.error.URLError:
            raise ValueError("torrent link could not be fetched") from None
    raise ValueError("too many redirects")


def state_of(job) -> str:
    if job["state"] == "complete":
        return "pausedUP"
    if job["state"] == "error":
        return "error"
    if job["paused"]:
        return "pausedDL"
    if job["state"] == "remote":
        return "queuedDL" if job["torrent_id"] is None else "stalledDL"
    return "stalledDL" if job["error"] else "downloading"


def info(job, speed: float) -> dict:
    size, done = job["size"], job["downloaded"]
    complete = job["state"] == "complete"
    progress = 1.0 if complete else (min(done / size, 0.999) if size else 0.0)
    left = 0 if complete else max(size - done, 0)
    tops = {f["name"].split("/")[0] for f in job["files"]}
    if len(job["files"]) == 1:
        top = job["files"][0]["name"]
    else:
        top = tops.pop() if len(tops) == 1 else job["name"]
    content = os.path.join(job["save_path"], top)
    return {
        "hash": job["hash"],
        "name": job["name"],
        "size": size,
        "total_size": size,
        "progress": progress,
        "downloaded": done,
        "completed": done,
        "amount_left": left,
        "dlspeed": int(speed),
        "upspeed": 0,
        "eta": int(left / speed) if speed else 8640000,
        "state": state_of(job),
        "category": job["category"],
        "tags": ", ".join(job["tags"]),
        "save_path": job["save_path"],
        "content_path": content,
        "added_on": job["added_on"],
        "completion_on": job["completion_on"],
        # Nothing seeds from here; report the ratio as met so managers can clean up.
        "ratio": 1.0 if complete else 0.0,
        "ratio_limit": 0,
        "seeding_time": 0,
        "seeding_time_limit": 0,
        "num_seeds": 0,
        "num_leechs": 0,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "DebridDl"
    timeout = 60

    def log_message(self, *args):
        pass

    def reply(self, body="Ok.", status=200, headers=()):
        if isinstance(body, str):
            data, kind = body.encode(), "text/plain; charset=utf-8"
        else:
            data, kind = json.dumps(body).encode(), "application/json"
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for header in headers:
            self.send_header(*header)
        self.end_headers()
        self.wfile.write(data)

    def authorised(self) -> bool:
        if not self.server.config.password:
            return True
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return "SID" in cookie and cookie["SID"].value in self.server.sessions

    def do_GET(self):
        self.handle_request(b"")

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            return self.reply("Bad request size", 413)
        self.handle_request(self.rfile.read(length))

    def handle_request(self, body: bytes):
        url = urlsplit(self.path)
        if url.path == "/health":
            return self.reply("ok")
        if url.path == "/":
            return self.page()
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        files = []
        kind = self.headers.get("Content-Type", "")
        if "multipart/form-data" in kind and "boundary=" in kind:
            fields, files = parse_multipart(body, kind.split("boundary=")[1].split(";")[0].strip('"'))
            params.update(fields)
        elif body:
            params.update({k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()})

        route = url.path.removeprefix("/api/v2/")
        try:
            if route == "auth/login":
                return self.login(params)
            if not self.authorised():
                return self.reply("Forbidden", 403)
            if url.path == "/ui/settings":
                return self.settings(body)
            if self.command == "GET" and route.startswith(("torrents/add", "torrents/delete", "torrents/set", "torrents/create")):
                return self.reply("Method not allowed", 405)
            handler = ROUTES.get(route)
            if not handler:
                return self.reply("Not found", 404)
            handler(self, params, files)
        except PathError as e:
            self.reply(str(e), 409)
        except (ValueError, KeyError) as e:
            self.reply(f"Bad request: {e}", 400)
        except Exception as e:
            # Provider clients raise their own exception types.
            message = redact(f"{type(e).__name__}: {e}")[:300]
            log.warning("%s", message)
            self.reply(message, 502)

    def page(self):
        data = (Path(__file__).parent / "ui.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def settings(self, body: bytes):
        if self.command == "POST":
            # JSON only: another website cannot send it without a CORS preflight.
            if self.headers.get_content_type() != "application/json":
                return self.reply("Send JSON", 415)
            changes = json.loads(body)
            if not isinstance(changes, dict):
                raise ValueError("expected an object")
            self.server.settings.update(changes)
        self.reply(self.server.settings.view())

    def login(self, params):
        config = self.server.config
        ok = hmac.compare_digest(params.get("username", "").encode(), config.username.encode())
        ok &= hmac.compare_digest(params.get("password", "").encode(), config.password.encode())
        if config.password and not ok:
            self.server.stop_event.wait(1)
            return self.reply("Fails.")
        sid = secrets.token_urlsafe(24)
        self.server.sessions[sid] = True
        while len(self.server.sessions) > 100:
            self.server.sessions.pop(next(iter(self.server.sessions)))
        self.reply(headers=[("Set-Cookie", f"SID={sid}; HttpOnly; SameSite=Strict; Path=/")])

    # ----------------------------------------------------------- torrents
    def selected(self, params) -> list[dict]:
        jobs = self.server.engine.store.all("job")
        wanted = params.get("hashes", params.get("hash", "all")).lower()
        if wanted == "all":
            return list(jobs.values())
        return [jobs[h] for h in wanted.split("|") if h in jobs]

    def torrents_info(self, params, files):
        jobs = self.selected({"hashes": params.get("hashes", "all")})
        if "category" in params:
            jobs = [j for j in jobs if j["category"] == params["category"]]
        if params.get("tag"):
            jobs = [j for j in jobs if params["tag"] in j["tags"]]
        speeds = self.server.engine.speeds
        self.reply([info(j, speeds.get(j["hash"], 0)) for j in sorted(jobs, key=lambda j: j["added_on"])])

    def torrents_add(self, params, files):
        engine = self.server.engine
        sources = [(None, data) for data in files]
        sources += [fetch_source(u) for u in split(params.get("urls", ""), "\n")]
        if not sources:
            raise ValueError("no torrents given")
        for magnet, torrent in sources:
            infohash, name = parse_magnet(magnet) if magnet else parse_torrent(torrent)
            engine.add(
                infohash,
                params.get("rename") or name,
                torrent=torrent,
                tags=split(params.get("tags", "")),
                category=params.get("category", "").strip(),
                requested=params.get("savepath", "").strip(),
                paused="true" in (params.get("paused"), params.get("stopped")),
            )
        self.reply()

    def torrents_delete(self, params, files):
        for job in self.selected({"hashes": params["hashes"]}):
            self.server.engine.remove(job["hash"], params.get("deleteFiles") == "true")
        self.reply()

    def torrents_pause(self, params, files):
        for job in self.selected({"hashes": params["hashes"]}):
            self.server.engine.pause(job["hash"], True)
        self.reply()

    def torrents_resume(self, params, files):
        for job in self.selected({"hashes": params["hashes"]}):
            self.server.engine.pause(job["hash"], False)
        self.reply()

    def torrents_properties(self, params, files):
        found = self.selected({"hashes": params["hash"]})
        if not found:
            return self.reply("Not found", 404)
        job = found[0]
        self.reply({
            "save_path": job["save_path"],
            "total_size": job["size"],
            "addition_date": job["added_on"],
            "completion_date": job["completion_on"] or -1,
            "seeding_time": 0,
            "share_ratio": 1.0 if job["state"] == "complete" else 0.0,
            "comment": job["error"],
        })

    def torrents_files(self, params, files):
        found = self.selected({"hashes": params["hash"]})
        if not found:
            return self.reply("Not found", 404)
        self.reply([
            {"index": i, "name": f["name"], "size": f["size"], "priority": 1,
             "progress": f["done"] / f["size"] if f["size"] else float(found[0]["state"] == "complete")}
            for i, f in enumerate(found[0]["files"])
        ])

    # ----------------------------------------------------------- categories, tags
    def categories(self, params, files):
        config, store = self.server.config, self.server.engine.store
        known = store.all("category")
        for label in config.tag_paths:
            known.setdefault(label, {"name": label, "savePath": ""})
        for name, category in known.items():
            category["savePath"] = save_path(config, [], name, categories=known)
        self.reply(known)

    def set_category_definition(self, params, files):
        name = params["category"].strip()
        if not name:
            raise ValueError("empty category")
        path = params.get("savePath", "").strip()
        if path:
            save_path(self.server.config, [], "", path)
        self.server.engine.store.put("category", name, {"name": name, "savePath": path})
        self.reply()

    def remove_categories(self, params, files):
        for name in split(params["categories"], "\n"):
            self.server.engine.store.delete("category", name)
        self.reply()

    def set_category(self, params, files):
        for job in self.selected({"hashes": params["hashes"]}):
            self.server.engine.store.update("job", job["hash"], category=params.get("category", ""))
        self.reply()

    def tags(self, params, files):
        self.reply(sorted({*self.server.engine.store.all("tag"), *self.server.config.tag_paths}))

    def create_tags(self, params, files):
        for tag in split(params["tags"]):
            self.server.engine.store.put("tag", tag, True)
        self.reply()

    def delete_tags(self, params, files):
        for tag in split(params["tags"]):
            self.server.engine.store.delete("tag", tag)
        self.reply()

    def add_tags(self, params, files):
        new = split(params["tags"])
        self.create_tags_on(params, lambda old: old + [t for t in new if t not in old])
        for tag in new:
            self.server.engine.store.put("tag", tag, True)
        self.reply()

    def remove_tags(self, params, files):
        gone = split(params.get("tags", ""))
        self.create_tags_on(params, lambda old: [t for t in old if gone and t not in gone])
        self.reply()

    def create_tags_on(self, params, change):
        # Relabelling never moves files: the folder is fixed when a torrent is added.
        for job in self.selected({"hashes": params["hashes"]}):
            self.server.engine.store.update("job", job["hash"], tags=change(job["tags"]))

    # ----------------------------------------------------------- application
    def preferences(self, params, files):
        self.reply({
            "save_path": str(self.server.config.download_dir),
            "temp_path_enabled": False,
            "dht": True,
            "queueing_enabled": False,
            "max_ratio_enabled": False,
            "max_ratio": -1,
            "max_seeding_time_enabled": False,
            "max_seeding_time": -1,
            "create_subfolder_enabled": True,
        })

    def transfer(self, params, files):
        free = shutil.disk_usage(self.server.config.download_dir).free
        self.reply({
            "dl_info_speed": int(sum(list(self.server.engine.speeds.values()))),
            "up_info_speed": 0,
            "free_space_on_disk": free,
            "connection_status": "connected",
        })


def _ok(handler, params, files):
    handler.reply()


ROUTES = {
    "auth/logout": _ok,
    "app/version": lambda h, p, f: h.reply("v4.6.7"),
    "app/webapiVersion": lambda h, p, f: h.reply("2.9.3"),
    "app/buildInfo": lambda h, p, f: h.reply({"bitness": 64}),
    "app/preferences": Handler.preferences,
    "app/defaultSavePath": lambda h, p, f: h.reply(str(h.server.config.download_dir)),
    "transfer/info": Handler.transfer,
    "torrents/info": Handler.torrents_info,
    "torrents/add": Handler.torrents_add,
    "torrents/delete": Handler.torrents_delete,
    "torrents/pause": Handler.torrents_pause,
    "torrents/stop": Handler.torrents_pause,
    "torrents/resume": Handler.torrents_resume,
    "torrents/start": Handler.torrents_resume,
    "torrents/properties": Handler.torrents_properties,
    "torrents/files": Handler.torrents_files,
    "torrents/categories": Handler.categories,
    "torrents/createCategory": Handler.set_category_definition,
    "torrents/editCategory": Handler.set_category_definition,
    "torrents/removeCategories": Handler.remove_categories,
    "torrents/setCategory": Handler.set_category,
    "torrents/tags": Handler.tags,
    "torrents/createTags": Handler.create_tags,
    "torrents/deleteTags": Handler.delete_tags,
    "torrents/addTags": Handler.add_tags,
    "torrents/removeTags": Handler.remove_tags,
    "torrents/setShareLimits": _ok,
    "torrents/setForceStart": _ok,
    "torrents/topPrio": _ok,
}


def make_server(config, engine, settings):
    server = ThreadingHTTPServer((config.host, config.port), Handler)
    server.daemon_threads = True
    server.config, server.engine, server.settings = config, engine, settings
    server.sessions = {}
    server.stop_event = engine._stop
    return server
