"""SQLite úložiště: zhlédnutí, snímky „pokračovat ve sledování“, cache párování, tokeny."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from .models import WatchItem, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key       TEXT UNIQUE NOT NULL,
    service         TEXT NOT NULL,
    service_item_id TEXT NOT NULL,
    kind            TEXT NOT NULL,
    title           TEXT NOT NULL,
    show_title      TEXT,
    season          INTEGER,
    episode         INTEGER,
    year            INTEGER,
    watched_at      TEXT NOT NULL,
    progress        REAL,
    tmdb_id         INTEGER,
    tmdb_show_id    INTEGER,
    imdb_id         TEXT,
    -- partial: nedokoukáno | pending: čeká na párování | review: nutná ruční kontrola
    -- matched: spárováno, čeká na zápis | synced: zapsáno do všech cílů | ignored: ručně zahozeno
    status          TEXT NOT NULL,
    note            TEXT,
    raw             TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    synced_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);

CREATE TABLE IF NOT EXISTS snapshots (
    service     TEXT NOT NULL,
    item_key    TEXT NOT NULL,
    data        TEXT NOT NULL,
    progress    REAL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (service, item_key)
);

CREATE TABLE IF NOT EXISTS match_cache (
    cache_key   TEXT PRIMARY KEY,
    tmdb_id     INTEGER,
    kind        TEXT,
    manual      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Doplní sloupce přidané později do starší databáze."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(events)")}
        added = {
            # kdy zhlédnutí odešlo do Traktu (synced_at = kdy je zapsané ve všech cílech)
            "trakt_synced_at": "TEXT",
            # Floppy: NULL čeká | ok | rejected (Floppy odmítl) | skipped (služba vynechaná)
            "floppy_status": "TEXT",
            "floppy_at": "TEXT",
            "floppy_note": "TEXT",
        }
        for name, typ in added.items():
            if name not in cols:
                self._conn.execute(f"ALTER TABLE events ADD COLUMN {name} {typ}")
                if name == "trakt_synced_at":
                    # do teď byl jediným cílem Trakt
                    self._conn.execute(
                        "UPDATE events SET trakt_synced_at=synced_at WHERE status='synced'")

    # ---------- obecné ----------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(params)))

    # ---------- kv ----------
    def kv_get(self, key: str) -> Optional[Any]:
        rows = self._query("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else None

    def kv_set(self, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    # ---------- zhlédnutí ----------
    def upsert_event(self, item: WatchItem, status: str) -> tuple[int, bool]:
        """Vloží nové zhlédnutí, nebo aktualizuje průběh existujícího.

        Vrací (id, změněno). Už zapsané (synced/ignored) záznamy se nemění.
        """
        now = utcnow().isoformat()
        rows = self._query("SELECT * FROM events WHERE dedup_key=?", (item.dedup_key,))
        if not rows:
            cur = self._exec(
                """INSERT INTO events(dedup_key,service,service_item_id,kind,title,show_title,season,
                   episode,year,watched_at,progress,tmdb_id,tmdb_show_id,imdb_id,status,raw,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item.dedup_key, item.service, item.service_item_id, item.kind, item.title,
                    item.show_title, item.season, item.episode, item.year,
                    item.watched_at.isoformat(), item.progress, item.tmdb_id, item.tmdb_show_id,
                    item.imdb_id, status, json.dumps(item.raw, ensure_ascii=False, default=str), now, now,
                ),
            )
            return int(cur.lastrowid), True

        row = rows[0]
        if row["status"] in ("synced", "ignored", "matched", "review"):
            return int(row["id"]), False
        old_progress = row["progress"] if row["progress"] is not None else -1
        new_progress = item.progress if item.progress is not None else -1
        if row["status"] == "partial" and (status != "partial" or new_progress > old_progress):
            self._exec(
                """UPDATE events SET progress=?, status=?, watched_at=?, raw=?, updated_at=? WHERE id=?""",
                (
                    item.progress, status, item.watched_at.isoformat(),
                    json.dumps(item.raw, ensure_ascii=False, default=str), now, row["id"],
                ),
            )
            return int(row["id"]), status != "partial"
        return int(row["id"]), False

    def events(self, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if status:
            rows = self._query(
                "SELECT * FROM events WHERE status=? ORDER BY watched_at DESC LIMIT ?", (status, limit)
            )
        else:
            rows = self._query("SELECT * FROM events ORDER BY watched_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def event(self, event_id: int) -> Optional[dict[str, Any]]:
        rows = self._query("SELECT * FROM events WHERE id=?", (event_id,))
        return dict(rows[0]) if rows else None

    def set_event(self, event_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utcnow().isoformat()
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE events SET {cols} WHERE id=?", (*fields.values(), event_id))

    def events_where(self, where: str, params: Iterable[Any] = (), limit: int = 1000) -> list[dict[str, Any]]:
        rows = self._query(f"SELECT * FROM events WHERE {where} ORDER BY watched_at ASC LIMIT ?",
                           (*params, limit))
        return [dict(r) for r in rows]

    def count(self, where: str, params: Iterable[Any] = ()) -> int:
        return int(self._query(f"SELECT COUNT(*) AS n FROM events WHERE {where}", params)[0]["n"])

    def stats(self) -> dict[str, int]:
        rows = self._query("SELECT status, COUNT(*) AS n FROM events GROUP BY status")
        return {r["status"]: r["n"] for r in rows}

    # ---------- snímky „pokračovat ve sledování“ ----------
    def snapshot_items(self, service: str) -> dict[str, dict[str, Any]]:
        rows = self._query("SELECT * FROM snapshots WHERE service=?", (service,))
        return {
            r["item_key"]: {
                "data": json.loads(r["data"]),
                "progress": r["progress"],
                "first_seen": r["first_seen"],
                "last_seen": r["last_seen"],
            }
            for r in rows
        }

    def snapshot_put(self, service: str, item_key: str, data: dict[str, Any], progress: float | None) -> None:
        now = utcnow().isoformat()
        self._exec(
            """INSERT INTO snapshots(service,item_key,data,progress,first_seen,last_seen)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(service,item_key) DO UPDATE SET data=excluded.data,
               progress=excluded.progress, last_seen=excluded.last_seen""",
            (service, item_key, json.dumps(data, ensure_ascii=False, default=str), progress, now, now),
        )

    def snapshot_delete(self, service: str, item_key: str) -> None:
        self._exec("DELETE FROM snapshots WHERE service=? AND item_key=?", (service, item_key))

    # ---------- cache párování ----------
    def match_get(self, key: str) -> Optional[dict[str, Any]]:
        rows = self._query("SELECT * FROM match_cache WHERE cache_key=?", (key,))
        return dict(rows[0]) if rows else None

    def match_put(self, key: str, tmdb_id: int | None, kind: str, manual: bool = False) -> None:
        self._exec(
            """INSERT INTO match_cache(cache_key,tmdb_id,kind,manual,created_at) VALUES(?,?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET tmdb_id=excluded.tmdb_id, kind=excluded.kind,
               manual=excluded.manual""",
            (key, tmdb_id, kind, int(manual), utcnow().isoformat()),
        )


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)
