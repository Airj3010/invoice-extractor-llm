"""SQLite store for extraction results (keyed by file hash) and daily usage counts.

Only extracted data is stored, never the uploaded file itself. Entries expire after
`ttl_seconds` so other people's invoice data is not kept around indefinitely.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from .extractor import SCHEMA_VERSION, ExtractionResult


def cache_key(data: bytes, model: str) -> str:
    """Same file + same model + same schema version => same result."""
    digest = hashlib.sha256(data).hexdigest()
    return f"{digest}:{model}:{SCHEMA_VERSION}"


class ResultStore:
    def __init__(self, path: str | Path, ttl_seconds: float = 24 * 3600):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_seconds
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS results (
                key TEXT PRIMARY KEY, created REAL NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS usage (
                day TEXT PRIMARY KEY, calls INTEGER NOT NULL);
            """
        )
        self._db.commit()

    # ---- results -------------------------------------------------------------

    def get(self, key: str) -> Optional[ExtractionResult]:
        if self.ttl <= 0:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT created, payload FROM results WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        created, payload = row
        if time.time() - created > self.ttl:
            return None
        return ExtractionResult.from_dict(json.loads(payload), cached=True)

    def put(self, key: str, result: ExtractionResult) -> None:
        if self.ttl <= 0:
            return
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO results (key, created, payload) VALUES (?, ?, ?)",
                (key, time.time(), json.dumps(result.to_dict())),
            )
            self._db.commit()

    def purge_expired(self) -> int:
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM results WHERE created < ?", (time.time() - max(self.ttl, 0),)
            )
            self._db.commit()
            return cur.rowcount

    # ---- daily usage (protects the API bill) ---------------------------------

    @staticmethod
    def _today() -> str:
        return dt.datetime.now(dt.timezone.utc).date().isoformat()

    def calls_today(self) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT calls FROM usage WHERE day = ?", (self._today(),)
            ).fetchone()
        return row[0] if row else 0

    def try_reserve_call(self, daily_cap: int) -> bool:
        """Atomically count one model call; False if today's cap is already reached."""
        day = self._today()
        with self._lock:
            row = self._db.execute("SELECT calls FROM usage WHERE day = ?", (day,)).fetchone()
            calls = row[0] if row else 0
            if daily_cap > 0 and calls >= daily_cap:
                return False
            self._db.execute(
                "INSERT INTO usage (day, calls) VALUES (?, 1) "
                "ON CONFLICT(day) DO UPDATE SET calls = calls + 1",
                (day,),
            )
            self._db.commit()
            return True

    def close(self) -> None:
        with self._lock:
            self._db.close()
