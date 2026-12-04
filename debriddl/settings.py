"""Options editable in the web UI, saved in DATA_DIR/settings.json.

Environment variables give the starting values; anything saved from the UI
overrides them. The API login, port and folders' base stay environment-only.
"""

import json
import os
import tempfile
import threading

from .config import PROVIDER_NAMES, ConfigError, parse_tag_paths
from .providers import make_provider, redact

FIELDS = ("provider", "proxy_url", "torbox_maintenance", "tag_paths", "concurrency", "poll_interval", "remove_remote")


class Settings:
    def __init__(self, config):
        self.config = config
        self.path = config.data_dir / "settings.json"
        self.engine = None
        self.error = ""
        self._lock = threading.Lock()
        try:
            self.saved = json.loads(self.path.read_text())
        except FileNotFoundError:
            self.saved = {}
        for name in FIELDS:
            if name in self.saved:
                setattr(config, name, self.saved[name])
        config.api_key = self.saved.get("keys", {}).get(config.provider) or config.keys.get(config.provider, "")

    def connect(self):
        """The provider client for the current settings, or None with `error` set."""
        self.error = ""
        if not self.config.api_key:
            self.error = "No API key set"
            return None
        try:
            return make_provider(self.config)
        except Exception as e:
            self.error = redact(e)[:300]
            return None

    def view(self) -> dict:
        """Everything the UI shows. Keys are never sent back, only whether set."""
        config = self.config
        keys = {**config.keys, **self.saved.get("keys", {})}
        return {
            **{name: getattr(config, name) for name in FIELDS},
            "providers": list(PROVIDER_NAMES),
            "keys_set": {name: bool(keys.get(name)) for name in PROVIDER_NAMES},
            "connected": self.engine.provider is not None,
            "error": self.error,
            "download_dir": str(config.download_dir),
            "auth": bool(config.password),
        }

    def update(self, changes: dict):
        with self._lock:
            config = self.config
            new = {name: getattr(config, name) for name in FIELDS}
            if "provider" in changes:
                if changes["provider"] not in PROVIDER_NAMES:
                    raise ValueError("unknown provider")
                new["provider"] = changes["provider"]
            if "proxy_url" in changes:
                new["proxy_url"] = str(changes["proxy_url"]).strip()
            for name in ("torbox_maintenance", "remove_remote"):
                if name in changes:
                    new[name] = changes[name] is True
            if "concurrency" in changes:
                new["concurrency"] = min(16, max(1, int(changes["concurrency"])))
            if "poll_interval" in changes:
                new["poll_interval"] = min(3600.0, max(5.0, float(changes["poll_interval"])))
            if "tag_paths" in changes:
                new["tag_paths"] = self._folders(changes["tag_paths"])

            keys = dict(self.saved.get("keys", {}))
            if typed := str(changes.get("api_key", "")).strip():
                keys[new["provider"]] = typed
            key = keys.get(new["provider"]) or config.keys.get(new["provider"], "")

            reconnect = (
                self.engine.provider is None
                or key != config.api_key
                or any(new[n] != getattr(config, n) for n in ("provider", "proxy_url", "torbox_maintenance"))
            )
            if new["provider"] != config.provider and self.engine.unfinished():
                raise ValueError("remove or finish the unfinished torrents before changing provider")

            before = {name: getattr(config, name) for name in (*FIELDS, "api_key")}
            for name, value in new.items():
                setattr(config, name, value)
            config.api_key = key
            if reconnect and key:
                provider = self.connect()
                if provider is None:
                    # Keep what worked; nothing is saved.
                    for name, value in before.items():
                        setattr(config, name, value)
                    raise ValueError(f"could not connect: {self.error}")
                self.engine.provider = provider
            elif reconnect:
                self.engine.provider = None
                self.error = "No API key set"
            self._save({**new, "keys": keys})

    def _folders(self, value) -> dict:
        if not isinstance(value, dict):
            raise ValueError("tag_paths must be an object")
        try:
            paths = parse_tag_paths(json.dumps(value)) if value else {}
        except ConfigError as e:
            raise ValueError(str(e)) from None
        for path in paths.values():
            try:
                os.makedirs(path, exist_ok=True)
                with tempfile.TemporaryFile(dir=path):
                    pass
            except OSError:
                raise ValueError(f"{path} is not writable; mount it into the container first") from None
        return paths

    def _save(self, data):
        # 0600 from the start: the file holds API keys.
        temporary = self.path.with_suffix(".tmp")
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            json.dump(data, out, indent=2)
        os.replace(temporary, self.path)
        self.saved = data
