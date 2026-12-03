"""Lightweight SQLite TTL cache for normalized search provider responses."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path


class SearchCache:
    """Persistent SQLite TTL cache keyed by provider namespace, language, and query."""

    def __init__(self, db_path: Path, ttl_seconds: int) -> None:
        self.db_path = db_path
        self.ttl_seconds = ttl_seconds

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_cache (
                cache_key TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                results_json TEXT NOT NULL,
                unresponsive_json TEXT NOT NULL
            )
            """
        )
        return conn

    @staticmethod
    def make_key(namespace: str, language: str, query_text: str) -> str:
        raw = json.dumps([namespace, language, query_text], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(
        self,
        cache_key: str,
    ) -> tuple[list[dict], list[tuple[str, str]]] | None:
        if self.ttl_seconds <= 0 or not self.db_path.exists():
            return None
        cutoff = time.time() - self.ttl_seconds
        with self._connect() as conn:
            row = conn.execute(
                "SELECT created_at, results_json, unresponsive_json FROM search_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            created_at, results_json, unresponsive_json = row
            if created_at < cutoff:
                conn.execute("DELETE FROM search_cache WHERE cache_key = ?", (cache_key,))
                return None
            results = json.loads(results_json)
            unresponsive = [(str(item[0]), str(item[1])) for item in json.loads(unresponsive_json)]
            return results, unresponsive

    def set(
        self,
        cache_key: str,
        results: list[dict],
        unresponsive: list[tuple[str, str]],
    ) -> None:
        if self.ttl_seconds <= 0:
            return
        # Never cache transient empty responses when engines failed on CAPTCHA / rate limit.
        if not results and unresponsive:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO search_cache (cache_key, created_at, results_json, unresponsive_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    cache_key,
                    time.time(),
                    json.dumps(results, ensure_ascii=False),
                    json.dumps(unresponsive, ensure_ascii=False),
                ),
            )
