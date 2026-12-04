"""Just enough bencode and magnet parsing to know a torrent's infohash."""

import base64
import hashlib
import re
from urllib.parse import parse_qs, urlsplit


def _end(data: bytes, i: int, depth: int = 0) -> int:
    """Index just past the bencoded value starting at `i`."""
    if depth > 64:
        raise ValueError("torrent nested too deeply")
    c = data[i : i + 1]
    if c == b"i":
        return data.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while data[i : i + 1] != b"e":
            i = _end(data, i, depth + 1)
        return i + 1
    colon = data.index(b":", i)
    end = colon + 1 + int(data[i:colon])
    if end <= colon or end > len(data):
        raise ValueError("bad string length")
    return end


def _string(data: bytes, i: int) -> tuple[bytes, int]:
    end = _end(data, i)
    return data[data.index(b":", i) + 1 : end], end


def parse_torrent(data: bytes) -> tuple[str, str]:
    """Return (v1 infohash, name) of a .torrent file."""
    if data[:1] != b"d":
        raise ValueError("not a torrent file")
    i = 1
    while data[i : i + 1] != b"e":
        key, i = _string(data, i)
        end = _end(data, i)
        if key == b"info":
            info = data[i:end]
            name, j = "", 1
            while info[j : j + 1] != b"e":
                k, j = _string(info, j)
                if k == b"name":
                    name = _string(info, j)[0].decode("utf-8", "replace")
                j = _end(info, j)
            return hashlib.sha1(info).hexdigest(), name
        i = end
    raise ValueError("torrent has no info dictionary")


def parse_magnet(magnet: str) -> tuple[str, str]:
    """Return (v1 infohash, display name) of a magnet link."""
    query = parse_qs(urlsplit(magnet).query)
    for xt in query.get("xt", []):
        value = xt.removeprefix("urn:btih:")
        if value == xt:
            continue
        if re.fullmatch(r"[0-9a-fA-F]{40}", value):
            return value.lower(), query.get("dn", [""])[0]
        if re.fullmatch(r"[A-Za-z2-7]{32}", value):
            return base64.b32decode(value.upper()).hex(), query.get("dn", [""])[0]
    raise ValueError("magnet has no v1 infohash")
