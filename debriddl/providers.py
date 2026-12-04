"""One small interface over Riven's debrid clients.

    add(infohash, torrent)  -> remote id, or None while the provider queues it
    status(job)             -> Status, or None while queued
    link(job, item)         -> a direct download URL
    remove(job)
"""

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "vendor"))

from loguru import logger  # noqa: E402


class ProviderError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(redact(message))
        self.status = status


def redact(text: str) -> str:
    """Strip anything that could carry a key: TorBox puts it in the media URL."""
    return re.sub(r"https?://\S+", "<url>", str(text))


def _log(message):
    import logging

    record = message.record
    logging.getLogger("debriddl.riven").log(
        max(record["level"].no, 10), "%s", redact(record["message"])
    )


# diagnose=False: loguru would otherwise print variables, keys included.
logger.remove()
logger.add(_log, level="INFO", format="{message}", backtrace=False, diagnose=False)


@dataclass
class Status:
    torrent_id: str
    name: str
    size: int = 0
    progress: float = 0.0  # 0..1
    files: list = field(default_factory=list)  # set once ready: {id, name, size, link}


def under(name: str, path: str, count: int) -> str:
    """Keep a multi-file torrent in its own folder."""
    path = path.strip("/")
    if count > 1 and name and path.split("/")[0] != name:
        return f"{name}/{path}"
    return path


class Provider:
    section = ""
    module = ""
    class_name = ""

    def __init__(self, api_key: str, proxy_url: str = ""):
        import importlib

        from program.settings import settings_manager

        downloaders = settings_manager.settings.downloaders
        downloaders.proxy_url = proxy_url
        config = getattr(downloaders, self.section)
        config.enabled, config.api_key = True, api_key
        module = importlib.import_module(f"program.services.downloaders.{self.module}")
        cls = getattr(module, self.class_name)
        cls.PROXY_URL = proxy_url
        self.client = cls()  # checks the key and the subscription
        if not self.client.initialized:
            raise ProviderError(f"{self.section}: check the API key and that the plan is active")

    def add(self, infohash: str, torrent: bytes | None = None) -> str | None:
        return str(self.client.add_torrent(infohash))

    def remove(self, job) -> None:
        if job["torrent_id"]:
            self.client.delete_torrent(job["torrent_id"])

    def link(self, job, item) -> str:
        found = self.client.unrestrict_link(item["link"])
        if not found or not found.download:
            raise ProviderError("provider returned no download link")
        return found.download


class RealDebrid(Provider):
    section, module, class_name = "real_debrid", "realdebrid", "RealDebridDownloader"

    def status(self, job):
        info = self.client.get_torrent_info(job["torrent_id"])
        if info.status == "waiting_files_selection":
            self.client.select_files(info.id, None)  # all files
        if info.status in ("magnet_error", "error", "virus", "dead"):
            raise ProviderError(f"Real-Debrid reports the torrent as {info.status}")
        status = Status(str(info.id), info.name, info.bytes or 0, (info.progress or 0) / 100)
        if info.status == "downloaded":
            chosen = [f for f in info.files.values() if f.selected]
            if len(info.links) != len(chosen):
                # Real-Debrid packed several files into one archive; pairing
                # links with names by position would mislabel the content.
                raise ProviderError("Real-Debrid returned an archive instead of the files")
            status.files = [
                {"id": f.id, "name": under(info.name, f.path, len(chosen)), "size": f.bytes, "link": f.download_url}
                for f in chosen
            ]
        return status


class DebridLink(Provider):
    section, module, class_name = "debrid_link", "debridlink", "DebridLinkDownloader"

    def status(self, job):
        info = self.client.get_torrent_info(job["torrent_id"])
        status = Status(str(info.id), info.name, info.bytes or 0, (info.progress or 0) / 100)
        if info.status == "downloaded" and info.files:
            status.files = [
                {"id": i, "name": under(info.name, f.path, len(info.files)), "size": f.bytes, "link": f.download_url}
                for i, f in info.files.items()
            ]
        return status


class AllDebrid(Provider):
    section, module, class_name = "all_debrid", "alldebrid", "AllDebridDownloader"

    def status(self, job):
        info = self.client.get_torrent_info(job["torrent_id"])
        status = Status(str(info.id), info.name, info.bytes or 0, (info.progress or 0) / 100)
        if info.status == "Ready":
            leaves = self._files(job["torrent_id"])
            status.files = [
                {"id": i, "name": under(info.name, path, len(leaves)), "size": size, "link": link}
                for i, (path, size, link) in enumerate(leaves)
            ]
        return status

    def _files(self, torrent_id):
        # Not upstream's _get_magnet_files: it drops files that are not inside
        # a folder, and flattens away the folder names of those that are.
        response = self.client.api.session.post("v4.1/magnet/status", data={"id": str(torrent_id)})
        if not response.ok:
            raise ProviderError("AllDebrid file list failed", response.status_code)
        magnets = response.json()["data"]["magnets"]
        magnet = magnets[0] if isinstance(magnets, list) else magnets
        found = []

        def walk(entries, prefix):
            for entry in entries or []:
                path = f"{prefix}{entry['n']}"
                if "e" in entry:
                    walk(entry["e"], path + "/")
                elif entry.get("l"):
                    found.append((path, entry.get("s") or 0, entry["l"]))

        walk(magnet.get("files"), "")
        return found


class TorBox(Provider):
    section, module, class_name = "torbox", "torbox", "TorBoxDownloader"
    READY = ("cached", "completed", "uploading", "seeding", "stalledup", "uploading (no peers)")

    def __init__(self, api_key, proxy_url="", maintenance=False):
        super().__init__(api_key, proxy_url)
        if not maintenance:
            # Riven's housekeeping pauses and stops other torrents on the account.
            self.client.maintain = lambda *args, **kwargs: None

    def add(self, infohash, torrent=None):
        from program.services.downloaders.torbox import TorBoxQueued
        from program.services.scrapers.download_quota import ledger

        if torrent:
            ledger.files[infohash] = torrent
        try:
            return str(self.client.add_torrent(infohash, infohash if torrent else None))
        except TorBoxQueued:
            return None
        finally:
            ledger.files.pop(infohash, None)

    def status(self, job):
        if not job["torrent_id"]:
            queued = self.client._find_queued_id(job["hash"])
            if queued is not None:
                self.client._start_queued(queued)
            found = self.client._find_torrent_id(job["hash"])
            if found is None:
                return None
            job = {**job, "torrent_id": found}
        info = self.client.get_torrent_info(job["torrent_id"])
        progress = info.progress or 0.0
        status = Status(str(info.id), info.name, info.bytes or 0, min(progress, 1.0))
        if info.files and (progress >= 1 or (info.status or "").lower() in self.READY):
            status.files = [
                {"id": f.id, "name": f.path, "size": f.bytes, "link": f.download_url}
                for f in info.files.values()
            ]
        return status

    def remove(self, job):
        if job["torrent_id"]:
            self.client.delete_torrent(job["torrent_id"])
        elif (queued := self.client._find_queued_id(job["hash"])) is not None:
            self.client.delete_queued(queued)


PROVIDERS = {"torbox": TorBox, "realdebrid": RealDebrid, "alldebrid": AllDebrid, "debridlink": DebridLink}


def override_api_url(name: str, url: str) -> None:
    """Point a client at another API host (tests, or a compatible mirror)."""
    import importlib

    cls = PROVIDERS[name]
    module = importlib.import_module(f"program.services.downloaders.{cls.module}")
    getattr(module, cls.class_name.replace("Downloader", "API")).BASE_URL = url


def make_provider(config):
    extra = {"maintenance": config.torbox_maintenance} if config.provider == "torbox" else {}
    return PROVIDERS[config.provider](config.api_key, config.proxy_url, **extra)
