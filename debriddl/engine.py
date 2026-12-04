"""Moves each job from "added" to "on disk"."""

import contextlib
import logging
import os
import threading
import time
import urllib.error
import urllib.request

from .paths import file_path, save_path
from .providers import ProviderError
from .version import USER_AGENT

log = logging.getLogger("debriddl")

CHUNK = 1024 * 1024


def describe(error) -> str:
    """Safe to log: other exceptions' text can contain a link with a key in it."""
    if isinstance(error, (ProviderError, ValueError)):
        return str(error)[:300]
    return f"{type(error).__name__} {getattr(error, 'code', '')}".strip()


class Cancelled(Exception):
    pass


class Engine:
    def __init__(self, config, store, provider):
        self.config, self.store, self.provider = config, store, provider
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._active: dict[str, threading.Event] = {}
        self._purge: set[str] = set()
        self._threads: list[threading.Thread] = []
        self.speeds: dict[str, float] = {}

    # ----------------------------------------------------------- public
    def start(self):
        thread = threading.Thread(target=self._loop, daemon=True)
        thread.start()

    def stop(self):
        self._stop.set()
        with self._lock:
            for event in self._active.values():
                event.set()
        for thread in list(self._threads):
            thread.join(timeout=5)

    def add(self, infohash, name, *, torrent=None, tags=(), category="", requested="", paused=False):
        if self.provider is None:
            raise ProviderError("no debrid service is connected; set it up in the web UI", 503)
        with self._lock:
            if self.store.get("job", infohash):
                return
            path = save_path(self.config, list(tags), category, requested, self.store.all("category"))
        torrent_id = self.provider.add(infohash, torrent)
        with self._lock:
            self.store.put("job", infohash, {
                "hash": infohash,
                "name": name or infohash,
                "tags": list(tags),
                "category": category,
                "save_path": path,
                "state": "remote",
                "paused": paused,
                "torrent_id": torrent_id,
                "provider": self.config.provider,
                "size": 0,
                "downloaded": 0,
                "remote_progress": 0.0,
                "files": [],
                "added_on": int(time.time()),
                "completion_on": 0,
                "retries": 0,
                "retry_at": 0,
                "error": "",
            })
            for tag in tags:
                self.store.put("tag", tag, True)
            if category and not self.store.get("category", category):
                self.store.put("category", category, {"name": category, "savePath": ""})

    def unfinished(self) -> bool:
        return any(j["state"] != "complete" for j in self.store.all("job").values())

    def pause(self, infohash, paused: bool):
        with self._lock:
            changes = {"paused": paused}
            job = self.store.get("job", infohash)
            if job and not paused and job["state"] == "error":
                changes.update(state="remote", retries=0, retry_at=0, error="")
            self.store.update("job", infohash, **changes)
            if paused and infohash in self._active:
                self._active[infohash].set()

    def remove(self, infohash, delete_files: bool):
        with self._lock:
            job = self.store.get("job", infohash)
            if not job:
                return
            self.store.delete("job", infohash)
            if infohash in self._active:
                if delete_files:
                    self._purge.add(infohash)
                self._active[infohash].set()
            elif delete_files:
                self._delete_files(job)
        # A torrent added under another provider means nothing to this one.
        same = job.get("provider", self.config.provider) == self.config.provider
        if self.config.remove_remote and same and self.provider:
            try:
                self.provider.remove(job)
            except Exception as e:
                log.warning("Could not remove %s from the provider: %s", job["name"], describe(e))

    # ----------------------------------------------------------- polling
    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:
                log.warning("Poll failed: %s", e)
            self._stop.wait(self.config.poll_interval)

    def tick(self):
        """One pass: refresh from TorBox, then start any downloads that are ready."""
        if self.provider is None:
            return
        jobs = self.store.all("job")
        waiting = {h: j for h, j in jobs.items() if j["state"] == "remote"}
        if waiting:
            self._refresh(waiting)
        with self._lock:
            now = time.time()
            ready = sorted(
                (j for j in self.store.all("job").values()
                 if j["state"] == "downloading" and not j["paused"] and j["retry_at"] <= now),
                key=lambda j: j["added_on"],
            )
            for job in ready:
                if len(self._active) >= self.config.concurrency:
                    break
                if job["hash"] in self._active:
                    continue
                cancel = self._active[job["hash"]] = threading.Event()
                thread = threading.Thread(target=self._download, args=(job, cancel), daemon=True)
                self._threads = [t for t in self._threads if t.is_alive()] + [thread]
                thread.start()

    def _refresh(self, waiting):
        for infohash, job in waiting.items():
            if job["paused"]:
                continue
            try:
                status = self.provider.status(job)
            except Exception as e:
                # One unreadable torrent must not stop the others being polled.
                reason = describe(e)
                log.warning("%s: %s", job["name"], reason)
                self.store.update("job", infohash, error=reason)
                continue
            if status is None:
                continue  # still queued at the provider
            changes = {
                "torrent_id": status.torrent_id,
                "name": status.name or job["name"],
                "size": status.size,
                "remote_progress": status.progress,
                "error": "",
            }
            if status.files:
                changes["state"] = "downloading"
                changes["files"] = [{**f, "done": 0} for f in status.files]
                changes["size"] = sum(f["size"] for f in status.files)
            self.store.update("job", infohash, **changes)

    # ----------------------------------------------------------- downloading
    def _download(self, job, cancel):
        infohash = job["hash"]
        try:
            for item in job["files"]:
                self._fetch(job, item, cancel)
            self.store.update("job", infohash, state="complete", completion_on=int(time.time()), error="")
            log.info("Completed %s", job["name"])
        except Cancelled:
            pass
        except Exception as e:
            throttled = getattr(e, "code", getattr(e, "status", 0)) == 429
            reason = describe(e)
            retries = job["retries"] + (0 if throttled else 1)
            delay = self.config.throttle_delay if throttled else self.config.retry_delay
            self.store.update(
                "job", infohash, retries=retries, retry_at=time.time() + delay, error=reason,
                state="error" if retries > self.config.max_retries else "downloading",
            )
            log.warning("%s: %s", job["name"], reason)
        finally:
            with self._lock:
                self._active.pop(infohash, None)
                self.speeds.pop(infohash, None)
                if infohash in self._purge:
                    self._purge.discard(infohash)
                    self._delete_files(job)

    def _progress(self, job):
        self.store.update(
            "job", job["hash"], files=job["files"], downloaded=sum(f["done"] for f in job["files"])
        )

    def _fetch(self, job, item, cancel):
        target = file_path(job["save_path"], item["name"])
        part = target + ".part"
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isfile(target) and os.path.getsize(target) == item["size"]:
            item["done"] = item["size"]
            self._progress(job)
            return
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have > item["size"]:
            os.remove(part)
            have = 0
        if have < item["size"] or not os.path.isfile(part):
            headers = {"User-Agent": USER_AGENT}
            if have:
                headers["Range"] = f"bytes={have}-"
            # A fresh link every attempt: debrid links expire.
            url = self.provider.link(job, item)
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                if have and response.status != 206:
                    have = 0
                started = last = time.monotonic()
                received = 0
                with open(part, "ab" if have else "wb") as out:
                    while chunk := response.read(CHUNK):
                        if cancel.is_set():
                            raise Cancelled
                        out.write(chunk)
                        received += len(chunk)
                        now = time.monotonic()
                        self.speeds[job["hash"]] = received / max(now - started, 0.001)
                        if now - last >= 2:
                            last = now
                            item["done"] = have + received
                            self._progress(job)
        if cancel.is_set():
            raise Cancelled
        size = os.path.getsize(part)
        if size != item["size"]:
            raise ValueError(f"incomplete file: {size} of {item['size']} bytes")
        os.replace(part, target)
        item["done"] = size
        self._progress(job)

    def _delete_files(self, job):
        """Remove only the files this job lists, then any directories left empty."""
        root = job["save_path"]
        for item in job["files"]:
            try:
                target = file_path(root, item["name"])
            except ValueError:
                continue
            for path in (target, target + ".part"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
            parent = os.path.dirname(target)
            while parent != root and parent.startswith(root):
                try:
                    os.rmdir(parent)
                except OSError:
                    break
                parent = os.path.dirname(parent)
