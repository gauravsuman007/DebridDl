import http.cookiejar
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

from debriddl.api import make_server, parse_multipart
from debriddl.config import Config, ConfigError, parse_tag_paths
from debriddl.engine import Engine
from debriddl.paths import PathError, file_path, save_path
from debriddl.store import Store
from debriddl.providers import make_provider, redact
from debriddl.settings import Settings
from debriddl.torrent import parse_magnet, parse_torrent

from .fake_debrid import CONTENT, FakeDebrid, point_at

HASH = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=Release&tr=udp%3A%2F%2Ftracker"


class Units(unittest.TestCase):
    def test_tag_paths(self):
        self.assertEqual(parse_tag_paths("a=/x; b=/y/"), {"a": "/x", "b": "/y"})
        self.assertEqual(parse_tag_paths('{"a": "/x"}'), {"a": "/x"})
        with self.assertRaises(ConfigError):
            parse_tag_paths("a=relative")

    def test_config_requires_key_and_password(self):
        self.assertEqual(Config.from_env({}).api_key, "")  # set later in the web UI
        self.assertEqual(Config.from_env({"TORBOX_API_KEY": "k", "QBT_USERNAME": "", "QBT_PASSWORD": ""}).password, "")
        with self.assertRaises(ConfigError):
            Config.from_env({"TORBOX_API_KEY": "k", "QBT_USERNAME": "me"})
        self.assertEqual(Config.from_env({"TORBOX_API_KEY": "k", "QBT_PASSWORD": "p"}).provider, "torbox")
        both = {"TORBOX_API_KEY": "k", "ALLDEBRID_API_KEY": "a", "QBT_PASSWORD": "p"}
        with self.assertRaises(ConfigError):
            Config.from_env(both)
        self.assertEqual(Config.from_env({**both, "DEBRID_PROVIDER": "alldebrid"}).api_key, "a")

    def test_redact(self):
        self.assertNotIn("sekret", redact("failed https://x.test/dl?token=sekret now"))

    def test_save_path(self):
        c = Config("k", download_dir=Path("/dl"), tag_paths={"films": "/media/films"})
        self.assertEqual(save_path(c, [], ""), "/dl")
        self.assertEqual(save_path(c, ["x"], ""), "/dl/x")
        self.assertEqual(save_path(c, ["x"], "tv"), "/dl/tv")
        self.assertEqual(save_path(c, ["x", "films"], "tv"), "/media/films")
        self.assertEqual(save_path(c, ["../../etc"], ""), "/dl/_.._etc")
        self.assertEqual(save_path(c, [], "", "/media/films/new"), "/media/films/new")
        for bad in ("/etc", "/dl/../etc", "relative"):
            with self.assertRaises(PathError):
                save_path(c, [], "", bad)

    def test_unsafe_file_names(self):
        for bad in ("../x", "a/../../x", ""):
            with self.assertRaises(PathError):
                file_path("/dl", bad)

    def test_infohash(self):
        self.assertEqual(parse_magnet(MAGNET), (HASH, "Release"))
        torrent = b"d8:announce3:url4:infod6:lengthi1e4:name1:aee"
        import hashlib
        self.assertEqual(parse_torrent(torrent), (hashlib.sha1(b"d6:lengthi1e4:name1:ae").hexdigest(), "a"))
        with self.assertRaises(ValueError):
            parse_torrent(b"<html>")

    def test_multipart_keeps_binary(self):
        data = b"d\x00\r\n\xff\n"
        body = (b'--B\r\nContent-Disposition: form-data; name="torrents"; filename="a"\r\n\r\n' + data +
                b'\r\n--B\r\nContent-Disposition: form-data; name="tags"\r\n\r\nx\r\n--B--\r\n')
        self.assertEqual(parse_multipart(body, "B"), ({"tags": "x"}, [data]))


class EndToEnd(unittest.TestCase):
    PROVIDER = "torbox"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.fake = FakeDebrid()
        point_at(self.fake.url)
        self.config = Config(
            "test-key", download_dir=root / "dl", data_dir=root, password="secret",
            tag_paths={"films": str(root / "films")}, host="127.0.0.1", port=0,
            retry_delay=0, throttle_delay=0, provider=self.PROVIDER,
        )
        self.config.download_dir.mkdir()
        self.engine = Engine(self.config, Store(root / "db"), make_provider(self.config))
        self.settings = Settings(self.config)
        self.settings.engine = self.engine
        self.server = make_server(self.config, self.engine, self.settings)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/api/v2/"
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def tearDown(self):
        self.engine.stop()
        for server in (self.server, self.fake):
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def call(self, route, **form):
        data = urlencode(form).encode() if form else None
        with self.http.open(self.base + route, data=data, timeout=10) as response:
            body = response.read()
        return json.loads(body) if body[:1] in (b"[", b"{") else body.decode()

    def login(self):
        self.assertEqual(self.call("auth/login", username="admin", password="secret"), "Ok.")

    def wait_for(self, state):
        for _ in range(200):
            self.engine.tick()
            job = self.call("torrents/info")[0]
            if job["state"] == state:
                return job
            time.sleep(0.02)
        self.fail(f"never reached {state}: {job}")

    def test_auth(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.call("torrents/info")
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.call("auth/login", username="admin", password="no"), "Fails.")

    def save(self, **changes):
        request = urllib.request.Request(
            self.base.replace("/api/v2/", "/ui/settings"), json.dumps(changes).encode(),
            {"Content-Type": "application/json"})
        with self.http.open(request, timeout=10) as response:
            return json.load(response)

    def test_ui_and_settings(self):
        with self.http.open(self.base.replace("/api/v2/", "/")) as response:
            self.assertIn(b"<title>DebridDl</title>", response.read())
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.save(concurrency=3)
        self.assertEqual(caught.exception.code, 403)
        self.login()
        folder = str(Path(self.tmp.name).resolve() / "shows")
        view = self.save(concurrency=3, tag_paths={"tv": folder}, api_key="test-key")
        self.assertEqual((view["concurrency"], view["tag_paths"]), (3, {"tv": folder}))
        self.assertNotIn("test-key", json.dumps(view))
        self.assertEqual(os.stat(self.settings.path).st_mode & 0o777, 0o600)
        again = Config("", data_dir=self.config.data_dir, provider=self.PROVIDER)
        Settings(again)
        self.assertEqual((again.concurrency, again.api_key), (3, "test-key"))
        for bad in ({"tag_paths": {"x": "relative"}}, {"provider": "nope"}):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.save(**bad)
            self.assertEqual(caught.exception.code, 400)
        # A form post from another website must not change anything.
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.http.open(self.base.replace("/api/v2/", "/ui/settings"), b"concurrency=9", timeout=10)
        self.assertEqual(caught.exception.code, 415)

    def test_unconfigured_refuses_torrents(self):
        self.login()
        self.engine.provider = None
        self.engine.tick()
        with self.assertRaises(urllib.error.HTTPError):
            self.call("torrents/add", urls=MAGNET)
        self.assertEqual(self.call("torrents/info"), [])

    def test_no_auth_when_unset(self):
        self.config.password = ""
        self.assertEqual(self.call("torrents/info"), [])
        self.assertEqual(self.call("auth/login", username="wrong", password="wrong"), "Ok.")
        self.assertEqual(self.call("torrents/info"), [])

    def test_add_download_delete(self):
        self.login()
        self.call("torrents/add", urls=MAGNET, tags="films")
        self.engine.tick()
        self.assertEqual(self.call("torrents/info")[0]["state"], "stalledDL")
        self.fake.ready = True
        job = self.wait_for("pausedUP")
        self.assertEqual(job["progress"], 1.0)
        self.assertEqual(job["save_path"], self.config.tag_paths["films"])
        root = Path(job["save_path"])
        self.assertEqual((root / "Release/video.mkv").read_bytes(), CONTENT[0])
        self.assertEqual((root / "Release/Subs/en.srt").read_bytes(), CONTENT[1])
        self.assertEqual(len(self.call(f"torrents/files?hash={HASH}")), 2)

        (root / "unrelated.txt").write_text("keep")
        self.call("torrents/delete", hashes=HASH, deleteFiles="true")
        self.assertEqual(self.call("torrents/info"), [])
        self.assertEqual(os.listdir(root), ["unrelated.txt"])
        self.assertEqual(self.fake.deleted, [self.PROVIDER])

    def test_resume_and_throttle(self):
        self.login()
        self.call("torrents/add", urls=MAGNET, category="tv")
        part = self.config.download_dir / "tv/Release/video.mkv.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(CONTENT[0][:1000])
        self.fake.throttle = 1
        self.fake.ready = True
        self.wait_for("pausedUP")
        self.assertIn("bytes=1000-", self.fake.ranges)
        self.assertEqual(part.with_suffix("").read_bytes(), CONTENT[0])

    def test_provider_cannot_escape_folder(self):
        self.login()
        self.call("torrents/add", urls=MAGNET)
        self.fake.files = [("x/../../../escape", 8)]
        self.fake.ready = True
        self.config.max_retries = 0
        self.wait_for("error")
        self.assertFalse((self.config.download_dir.parent / "escape").exists())

    def test_savepath_outside_roots_is_refused(self):
        self.login()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.call("torrents/add", urls=MAGNET, savepath="/etc")
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(self.fake.infohash, "0" * 40)

    def test_single_file(self):
        self.login()
        self.fake.files = self.fake.files[:1]
        self.fake.ready = True
        self.call("torrents/add", urls=MAGNET)
        job = self.wait_for("pausedUP")
        self.assertEqual(len(self.call(f"torrents/files?hash={HASH}")), 1)
        self.assertTrue(os.path.isfile(job["content_path"]), job["content_path"])


class RealDebridEndToEnd(EndToEnd):
    PROVIDER = "realdebrid"


class AllDebridEndToEnd(EndToEnd):
    PROVIDER = "alldebrid"


class DebridLinkEndToEnd(EndToEnd):
    PROVIDER = "debridlink"


if __name__ == "__main__":
    unittest.main()
