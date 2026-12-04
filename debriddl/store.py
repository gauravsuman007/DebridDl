import json
import sqlite3
import threading


class Store:
    """Jobs, categories and tags in SQLite, so restarts lose nothing."""

    def __init__(self, path):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        with self._lock, self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS kv (kind TEXT, key TEXT, value TEXT, PRIMARY KEY (kind, key))")

    def put(self, kind, key, value):
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?, ?)", (kind, key, json.dumps(value)))

    def get(self, kind, key):
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE kind=? AND key=?", (kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def all(self, kind) -> dict:
        with self._lock:
            rows = self._db.execute("SELECT key, value FROM kv WHERE kind=?", (kind,)).fetchall()
        return {k: json.loads(v) for k, v in rows}

    def delete(self, kind, key):
        with self._lock, self._db:
            self._db.execute("DELETE FROM kv WHERE kind=? AND key=?", (kind, key))

    def update(self, kind, key, **changes):
        """Merge into an existing row; a deleted row is never brought back."""
        with self._lock:
            value = self.get(kind, key)
            if value is None:
                return None
            value.update(changes)
            self.put(kind, key, value)
            return value
