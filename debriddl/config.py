import json
import os
from dataclasses import dataclass, field
from pathlib import Path


PROVIDER_NAMES = ("torbox", "realdebrid", "alldebrid", "debridlink")


class ConfigError(Exception):
    pass


def parse_tag_paths(raw: str) -> dict[str, str]:
    """Accept `tag=/path;tag2=/path2` or a JSON object."""
    raw = raw.strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        pairs = json.loads(raw).items()
    else:
        pairs = [part.partition("=")[::2] for part in raw.split(";") if part.strip()]
    result = {}
    for tag, path in pairs:
        tag, path = str(tag).strip(), str(path).strip()
        if not tag or not os.path.isabs(path):
            raise ConfigError(f"TAG_PATHS entry {tag!r} needs a tag and an absolute path")
        result[tag] = os.path.normpath(path)
    return result


@dataclass
class Config:
    api_key: str
    provider: str = "torbox"
    proxy_url: str = ""
    torbox_maintenance: bool = False
    download_dir: Path = Path("/downloads")
    data_dir: Path = Path("/data")
    tag_paths: dict[str, str] = field(default_factory=dict)
    username: str = "admin"
    password: str = ""  # empty: no authentication
    host: str = "0.0.0.0"
    port: int = 8080
    concurrency: int = 2
    poll_interval: float = 30
    retry_delay: float = 60
    throttle_delay: float = 600
    max_retries: int = 20
    remove_remote: bool = True
    keys: dict[str, str] = field(default_factory=dict)  # from the environment

    @classmethod
    def from_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env

        def flag(name, default):
            return env.get(name, default).strip().lower() in ("1", "true", "yes")

        keys = {name: env.get(f"{name.upper()}_API_KEY", "").strip() for name in PROVIDER_NAMES}
        provider = env.get("DEBRID_PROVIDER", "").strip().lower()
        if not provider:
            present = [name for name, key in keys.items() if key]
            if len(present) > 1:
                raise ConfigError("Set exactly one <PROVIDER>_API_KEY, or choose with DEBRID_PROVIDER")
            provider = present[0] if present else "torbox"
        if provider not in PROVIDER_NAMES:
            raise ConfigError(f"DEBRID_PROVIDER must be one of {', '.join(PROVIDER_NAMES)}")
        api_key = keys[provider]

        try:
            config = cls(
                api_key=api_key,
                keys=keys,
                provider=provider,
                proxy_url=env.get("PROXY_URL", "").strip(),
                torbox_maintenance=flag("TORBOX_MAINTENANCE", "false"),
                download_dir=Path(env.get("DOWNLOAD_DIR", "/downloads")),
                data_dir=Path(env.get("DATA_DIR", "/data")),
                tag_paths=parse_tag_paths(env.get("TAG_PATHS", "")),
                username=env.get("QBT_USERNAME", "") or "admin",
                password=env.get("QBT_PASSWORD", ""),
                host=env.get("HOST", "0.0.0.0"),
                port=int(env.get("PORT", "8080")),
                concurrency=max(1, int(env.get("CONCURRENCY", "2"))),
                poll_interval=max(5, float(env.get("POLL_INTERVAL", "30"))),
                remove_remote=flag("REMOVE_REMOTE", "true"),
            )
        except (ValueError, AttributeError) as e:
            raise ConfigError(f"Invalid configuration: {e}") from e

        if env.get("QBT_USERNAME") and not config.password:
            # Half a login must not silently leave the API open.
            raise ConfigError("QBT_USERNAME is set but QBT_PASSWORD is empty")
        return config
