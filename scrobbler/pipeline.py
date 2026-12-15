"""Pipeline: adaptér služby -> úložiště -> párování na TMDB -> zápis do Traktu a/nebo Floppy.

Každý krok jde spustit samostatně (web, CLI, plánovač). Stav běhů se ukládá
do tabulky kv, aby ho webové rozhraní mohlo ukázat.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import time
from datetime import timedelta
from typing import Any, Optional

from .adapters.base import Adapter, LoginRequired
from .config import Config
from .models import WatchItem, utcnow
from .store import Store
from .tmdb import TMDB, normalize
from .floppy import Floppy, FloppyError, FloppyRejected
from .trakt import Trakt, TraktError, TOKEN_KEY

log = logging.getLogger(__name__)

# služba -> (modul, třída). Moduly, které zatím neexistují, se v rozhraní ukážou jako „neimplementováno“.
ADAPTERS: dict[str, tuple[str, str]] = {
    "netflix": ("scrobbler.adapters.netflix", "NetflixAdapter"),
    "hbomax": ("scrobbler.adapters.hbomax", "HboMaxAdapter"),
    "plex": ("scrobbler.adapters.plex", "PlexAdapter"),
    "oneplay": ("scrobbler.adapters.oneplay", "OneplayAdapter"),
    "primaplus": ("scrobbler.adapters.primaplus", "PrimaPlusAdapter"),
    "appletv": ("scrobbler.adapters.appletv", "AppleTvAdapter"),
}

SERVICE_LABELS = {
    "netflix": "Netflix", "hbomax": "HBO Max", "plex": "Plex", "oneplay": "Oneplay",
    "primaplus": "Prima+", "appletv": "Apple TV+", "ha": "Home Assistant (Apple TV)",
}

RUNS_KEY = "runs"
MAX_RUNS = 100


def adapter_class(name: str) -> Optional[type[Adapter]]:
    spec = ADAPTERS.get(name)
    if not spec:
        return None
    try:
        module = importlib.import_module(spec[0])
    except ModuleNotFoundError:
        return None
    return getattr(module, spec[1], None)


def cache_key(kind: str, title: str, year: Optional[int]) -> str:
    return f"{kind}|{normalize(title)}|{year or ''}"


class Pipeline:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self._locks: dict[str, asyncio.Lock] = {}
        self._browser = None

    # ---------- klienti ----------
    def tmdb(self) -> Optional[TMDB]:
        return TMDB(self.cfg.tmdb_token, self.cfg.language) if self.cfg.tmdb_token else None

    def trakt(self) -> Optional[Trakt]:
        if not (self.cfg.trakt_client_id and self.cfg.trakt_client_secret):
            return None
        return Trakt(self.cfg.trakt_client_id, self.cfg.trakt_client_secret, self.store)

    def floppy(self) -> Optional[Floppy]:
        if not self.cfg.floppy_configured:
            return None
        return Floppy(self.cfg.floppy_url, self.cfg.floppy_token,
                      mode=str(self.cfg.floppy.get("mode", "play")),
                      verify_ssl=bool(self.cfg.floppy.get("verify_ssl", True)))

    def targets(self) -> list[str]:
        """Kam se zapisuje. Trakt, když má client id/secret; Floppy, když má adresu, token a je zapnutý."""
        out = []
        if self.cfg.trakt_configured:
            out.append("trakt")
        if self.cfg.floppy_enabled:
            out.append("floppy")
        return out

    async def _get_browser(self):
        if self._browser is None:
            from .browser import Browser
            self._browser = Browser(self.cfg.state_dir)
        return self._browser

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.stop()
            self._browser = None

    def lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    # ---------- stav ----------
    def service_state(self, name: str) -> dict[str, Any]:
        return self.store.kv_get(f"service:{name}") or {}

    def _set_service_state(self, name: str, **values: Any) -> None:
        state = self.service_state(name)
        state.update(values)
        self.store.kv_set(f"service:{name}", state)

    def _log_run(self, entry: dict[str, Any]) -> None:
        runs = self.store.kv_get(RUNS_KEY) or []
        runs.insert(0, entry)
        self.store.kv_set(RUNS_KEY, runs[:MAX_RUNS])

    def runs(self) -> list[dict[str, Any]]:
        return self.store.kv_get(RUNS_KEY) or []

    # ---------- 1) uložení zhlédnutí ----------
    def classify(self, item: WatchItem) -> str:
        if item.progress is None:
            return "pending" if self.cfg.accept_unknown_progress else "partial"
        return "pending" if item.progress >= self.cfg.watched_threshold else "partial"

    def ingest(self, service: str, items: list[WatchItem]) -> dict[str, int]:
        counts = {"seen": len(items), "new": 0, "skipped_old": 0}
        first_run = not self.service_state(service).get("first_import_done")
        cutoff = utcnow() - timedelta(days=self.cfg.import_since_days)
        for item in items:
            if first_run and item.watched_at < cutoff:
                counts["skipped_old"] += 1
                continue
            _, changed = self.store.upsert_event(item, self.classify(item))
            if changed:
                counts["new"] += 1
        if first_run:
            self._set_service_state(service, first_import_done=True)
        return counts

    # ---------- 2) párování ----------
    def match_pending(self) -> dict[str, int]:
        counts = {"matched": 0, "review": 0}
        pending = self.store.events("pending", limit=1000)
        if not pending:
            return counts
        tmdb = self.tmdb()
        if tmdb is None:
            log.warning("Chybí TMDB_TOKEN, párování se přeskakuje")
            return counts
        try:
            for e in pending:
                status, fields = self._match_one(tmdb, e)
                self.store.set_event(e["id"], status=status, **fields)
                counts["matched" if status == "matched" else "review"] += 1
        finally:
            tmdb.close()
        return counts

    def _match_one(self, tmdb: TMDB, e: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        kind = e["kind"]
        if kind == "movie":
            if e["tmdb_id"]:
                return "matched", {}
            if e["imdb_id"]:
                found = tmdb.find_by_imdb(e["imdb_id"]).get("movie_results") or []
                if found:
                    return "matched", {"tmdb_id": int(found[0]["id"])}
            tmdb_id, note = self._lookup(tmdb, "movie", e["title"], e["year"])
            return ("matched", {"tmdb_id": tmdb_id}) if tmdb_id else ("review", {"note": note})

        if kind == "episode":
            show_id = e["tmdb_show_id"]
            if not show_id:
                show_id, note = self._lookup(tmdb, "tv", e["show_title"] or e["title"], None)
                if not show_id:
                    return "review", {"note": note}
            season, episode = e["season"], e["episode"]
            if season is None or episode is None:
                found = tmdb.episode_by_title(show_id, e["title"]) if e["title"] != e["show_title"] else None
                if not found:
                    return "review", {"tmdb_show_id": show_id,
                                      "note": json.dumps({"reason": "chybí číslo řady/dílu"}, ensure_ascii=False)}
                season, episode = found
            if not tmdb.episode_exists(show_id, season, episode):
                return "review", {"tmdb_show_id": show_id, "season": season, "episode": episode,
                                  "note": json.dumps({"reason": "díl v TMDB neexistuje"}, ensure_ascii=False)}
            return "matched", {"tmdb_show_id": show_id, "season": season, "episode": episode}

        # neznámý druh: zkusíme film, jinak ruční kontrola
        tmdb_id, note = self._lookup(tmdb, "movie", e["title"], e["year"])
        if tmdb_id:
            return "matched", {"tmdb_id": tmdb_id, "kind": "movie"}
        return "review", {"note": note}

    def _lookup(self, tmdb: TMDB, kind: str, title: str, year: Optional[int]) -> tuple[Optional[int], str]:
        key = cache_key(kind, title, year)
        cached = self.store.match_get(key)
        if cached and cached["tmdb_id"]:
            return int(cached["tmdb_id"]), ""
        best, cands = tmdb.match(kind, title, year)
        if best is not None:
            self.store.match_put(key, best.tmdb_id, kind)
            return best.tmdb_id, ""
        note = {
            "reason": "nejisté párování" if cands else "nic nenalezeno",
            "search_kind": kind,
            "candidates": [{"tmdb_id": c.tmdb_id, "title": c.title, "year": c.year,
                            "score": round(c.score, 3)} for c in cands],
        }
        return None, json.dumps(note, ensure_ascii=False)

    # ---------- 3) zápis do cílů (Trakt, Floppy) ----------
    def push_matched(self) -> dict[str, Any]:
        """Pošle spárovaná zhlédnutí do všech cílů.

        Každý cíl si pamatuje, co už má (trakt_synced_at, floppy_status), takže když
        jeden selže, druhý nic nedostane dvakrát. Stav `synced` dostane zhlédnutí,
        až ho mají všechny zapnuté cíle.
        """
        matched = self.store.events("matched", limit=1000)
        if not matched:
            return {"synced": 0}
        if self.cfg.dry_run:
            return {"synced": 0, "dry_run": len(matched)}
        targets = self.targets()
        if not targets:
            return {"synced": 0, "error": "Není nastavený žádný cíl: chybí TRAKT_CLIENT_ID/SECRET i FLOPPY_URL/TOKEN"}
        out: dict[str, Any] = {"synced": 0}
        errors: list[str] = []
        if "trakt" in targets:
            n, err = self._push_trakt([e for e in matched if not e.get("trakt_synced_at")])
            out["trakt"] = n
            if err:
                errors.append(f"Trakt: {err}")
        if "floppy" in targets:
            res = self._push_floppy([e for e in matched if not e.get("floppy_status")])
            out["floppy"] = res["ok"]
            if res.get("rejected"):
                out["floppy_rejected"] = res["rejected"]
            if res.get("error"):
                errors.append(f"Floppy: {res['error']}")
        out["synced"] = self._finish_synced(targets)
        if errors:
            out["error"] = "; ".join(errors)
        return out

    def _finish_synced(self, targets: list[str]) -> int:
        conds = ["status='matched'"]
        if "trakt" in targets:
            conds.append("trakt_synced_at IS NOT NULL")
        if "floppy" in targets:
            conds.append("floppy_status IS NOT NULL")
        done = self.store.events_where(" AND ".join(conds))
        now = utcnow().isoformat()
        for e in done:
            self.store.set_event(e["id"], status="synced", synced_at=now)
        return len(done)

    def _push_trakt(self, events: list[dict[str, Any]]) -> tuple[int, Optional[str]]:
        if not events:
            return 0, None
        trakt = self.trakt()
        assert trakt is not None
        synced = 0
        try:
            for i in range(0, len(events), 100):
                batch = events[i:i + 100]
                trakt.add_history(batch)
                now = utcnow().isoformat()
                for e in batch:
                    self.store.set_event(e["id"], trakt_synced_at=now)
                synced += len(batch)
        except TraktError as exc:
            return synced, str(exc)
        finally:
            trakt.close()
        return synced, None

    def _push_floppy(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        res: dict[str, Any] = {"ok": 0, "rejected": 0, "skipped": 0}
        if not events:
            return res
        skip = set(self.cfg.floppy.get("skip_services") or [])
        floppy = self.floppy()
        assert floppy is not None
        try:
            for e in events:
                now = utcnow().isoformat()
                if e["service"] in skip:
                    self.store.set_event(e["id"], floppy_status="skipped", floppy_at=now,
                                         floppy_note="služba je vynechaná (floppy.skip_services)")
                    res["skipped"] += 1
                    continue
                try:
                    floppy.scrobble(e)
                except FloppyRejected as exc:
                    log.warning("Floppy odmítl #%s: %s", e["id"], exc)
                    self.store.set_event(e["id"], floppy_status="rejected", floppy_at=now, floppy_note=str(exc))
                    res["rejected"] += 1
                    continue
                self.store.set_event(e["id"], floppy_status="ok", floppy_at=now, floppy_note=None)
                res["ok"] += 1
        except FloppyError as exc:  # síť / token / server: zbytek zkusíme příště
            res["error"] = str(exc)
        finally:
            floppy.close()
        return res

    def floppy_backfill(self, since_days: Optional[int] = None) -> dict[str, Any]:
        """Pošle do Floppy i starší zhlédnutí, která už byla zapsaná jen do Traktu."""
        if not self.cfg.floppy_configured:
            return {"ok": 0, "error": "Chybí FLOPPY_URL / FLOPPY_TOKEN"}
        if self.cfg.dry_run:
            return {"ok": 0, "dry_run": self.floppy_backlog()}
        where, params = "status='synced' AND floppy_status IS NULL", []
        if since_days:
            where += " AND watched_at>=?"
            params.append((utcnow() - timedelta(days=since_days)).isoformat())
        total: dict[str, Any] = {"ok": 0, "rejected": 0, "skipped": 0}
        while True:
            batch = self.store.events_where(where, params, limit=200)
            if not batch:
                break
            res = self._push_floppy(batch)
            for k in ("ok", "rejected", "skipped"):
                total[k] += res[k]
            if res.get("error"):
                total["error"] = res["error"]
                break
        return total

    def floppy_backlog(self) -> int:
        return self.store.count("status='synced' AND floppy_status IS NULL")

    def floppy_status(self) -> dict[str, Any]:
        f = self.cfg.floppy
        return {
            "configured": self.cfg.floppy_configured,
            "enabled": self.cfg.floppy_enabled,
            "url": self.cfg.floppy_url,
            "mode": f.get("mode", "play"),
            "skip_services": list(f.get("skip_services") or []),
            "verify_ssl": bool(f.get("verify_ssl", True)),
            "waiting": self.store.count("status='matched' AND floppy_status IS NULL"),
            "sent": self.store.count("floppy_status='ok'"),
            "rejected": self.store.count("floppy_status='rejected'"),
            "backlog": self.floppy_backlog() if self.cfg.floppy_configured else 0,
            "check": self.store.kv_get("floppy_check"),
        }

    # ---------- celé kolo ----------
    async def sync_service(self, name: str, trigger: str = "ruční") -> dict[str, Any]:
        started = time.time()
        entry: dict[str, Any] = {"service": name, "trigger": trigger, "started_at": utcnow().isoformat()}
        async with self.lock(name):
            try:
                cls = adapter_class(name)
                if cls is None:
                    raise RuntimeError("adaptér zatím není implementovaný")
                browser = await self._get_browser() if cls.uses_browser else None
                adapter = cls(self.cfg, self.store, browser)
                items = await adapter.fetch()
                entry.update(self.ingest(name, items))
                entry.update(await asyncio.to_thread(self.match_pending))
                entry.update(await asyncio.to_thread(self.push_matched))
                entry["ok"] = "error" not in entry
                self._set_service_state(name, last_run=entry["started_at"], ok=entry["ok"],
                                        error=entry.get("error"), login_required=False,
                                        last_items=len(items))
            except LoginRequired as exc:
                entry.update(ok=False, error=str(exc), login_required=True)
                self._set_service_state(name, last_run=entry["started_at"], ok=False,
                                        error=str(exc), login_required=True)
            except Exception as exc:  # chyba jedné služby nesmí shodit ostatní
                log.exception("Sync %s selhal", name)
                entry.update(ok=False, error=f"{type(exc).__name__}: {exc}")
                self._set_service_state(name, last_run=entry["started_at"], ok=False, error=entry["error"])
        entry["duration_s"] = round(time.time() - started, 1)
        self._log_run(entry)
        return entry

    async def sync_all(self, trigger: str = "noční") -> list[dict[str, Any]]:
        out = []
        for name in ADAPTERS:
            if self.cfg.service_enabled(name) and adapter_class(name) is not None:
                out.append(await self.sync_service(name, trigger))
        return out

    async def discover(self, name: str) -> int:
        cls = adapter_class(name)
        if cls is None:
            raise RuntimeError(f"{name}: adaptér zatím není implementovaný")
        browser = await self._get_browser() if cls.uses_browser else None
        return await cls(self.cfg, self.store, browser).discover()

    # ---------- ruční zásahy z rozhraní ----------
    def resolve_review(self, event_id: int, kind: str, tmdb_id: int,
                       season: Optional[int] = None, episode: Optional[int] = None,
                       remember: bool = True) -> None:
        e = self.store.event(event_id)
        if not e:
            raise KeyError(event_id)
        if kind == "movie":
            self.store.set_event(event_id, kind="movie", tmdb_id=tmdb_id, status="matched", note=None)
            if remember:
                self.store.match_put(cache_key("movie", e["title"], e["year"]), tmdb_id, "movie", manual=True)
        else:
            self.store.set_event(event_id, kind="episode", tmdb_show_id=tmdb_id, season=season,
                                 episode=episode, status="matched", note=None)
            if remember:
                self.store.match_put(cache_key("tv", e["show_title"] or e["title"], None), tmdb_id, "tv",
                                     manual=True)

    def trakt_status(self) -> dict[str, Any]:
        token = self.store.kv_get(TOKEN_KEY)
        status: dict[str, Any] = {
            "configured": self.cfg.trakt_configured,
            "logged_in": bool(token),
            "username": self.store.kv_get("trakt_username"),
        }
        if token:
            status["expires_at"] = token.get("expires_at")
            status["expires_in_days"] = round((token.get("expires_at", 0) - time.time()) / 86400, 1)
        return status
