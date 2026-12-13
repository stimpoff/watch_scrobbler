"""Plex: historie přehrávání přímo z vašeho Plex Media Serveru.

Nepotřebuje Plex Pass ani webhooky; čte /status/sessions/history/all.
Plex sám zapisuje do historie až dokoukané položky, takže průběh je 100 %.
TMDB id bere z GUID položek (agent Plex Movie / Plex TV Series).
"""
from __future__ import annotations

from typing import Any, Optional

import httpx

from ..models import WatchItem, from_unix
from .base import Adapter, AdapterError

LAST_KEY = "plex_last_viewed_at"


def guid_ids(meta: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for g in meta.get("Guid") or []:
        gid = g.get("id", "")
        if "://" in gid:
            scheme, value = gid.split("://", 1)
            out[scheme] = value
    return out


class PlexAdapter(Adapter):
    name = "plex"
    uses_browser = False

    def _client(self) -> httpx.Client:
        if not self.cfg.plex_url or not self.cfg.plex_token:
            raise AdapterError("Plex: chybí PLEX_URL nebo PLEX_TOKEN")
        return httpx.Client(
            base_url=self.cfg.plex_url.rstrip("/"),
            headers={"X-Plex-Token": self.cfg.plex_token, "Accept": "application/json"},
            timeout=20,
            verify=bool(self.opt("verify_ssl", False)),
        )

    def _metadata(self, client: httpx.Client, rating_key: str, cache: dict[str, dict[str, Any]]) -> dict[str, Any]:
        if rating_key not in cache:
            r = client.get(f"/library/metadata/{rating_key}", params={"includeGuids": 1})
            cache[rating_key] = (r.json().get("MediaContainer", {}).get("Metadata") or [{}])[0] if r.status_code == 200 else {}
        return cache[rating_key]

    async def fetch(self) -> list[WatchItem]:
        last = int(self.store.kv_get(LAST_KEY) or 0)
        account_id = self.opt("account_id")         # jen vaše přehrávání, pokud Plex sdílíte
        items: list[WatchItem] = []
        newest = last
        cache: dict[str, dict[str, Any]] = {}
        with self._client() as client:
            params: dict[str, Any] = {"sort": "viewedAt:desc", "viewedAt>": max(0, last - 1),
                                      "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 200}
            if account_id:
                params["accountID"] = account_id
            r = client.get("/status/sessions/history/all", params=params)
            if r.status_code == 401:
                raise AdapterError("Plex: neplatný token")
            r.raise_for_status()
            for h in r.json().get("MediaContainer", {}).get("Metadata") or []:
                viewed = int(h.get("viewedAt") or 0)
                newest = max(newest, viewed)
                item = self._to_item(client, h, cache)
                if item:
                    items.append(item)
        self.store.kv_set(LAST_KEY, newest)
        self.log.info("Plex: %d nových přehrání", len(items))
        return items

    def _to_item(self, client: httpx.Client, h: dict[str, Any], cache: dict[str, dict[str, Any]]) -> Optional[WatchItem]:
        kind = h.get("type")
        rating_key = str(h.get("ratingKey") or "")
        watched_at = from_unix(int(h["viewedAt"]))
        if kind == "movie":
            meta = self._metadata(client, rating_key, cache) if rating_key else {}
            ids = guid_ids(meta)
            return WatchItem(
                service="plex", service_item_id=rating_key or h.get("key", ""), kind="movie",
                title=h.get("title", ""), year=h.get("year") or meta.get("year"), watched_at=watched_at,
                progress=100.0, tmdb_id=int(ids["tmdb"]) if ids.get("tmdb", "").isdigit() else None,
                imdb_id=ids.get("imdb"), raw={"history": h},
            )
        if kind == "episode":
            show_key = str(h.get("grandparentRatingKey") or h.get("grandparentKey", "").rsplit("/", 1)[-1])
            show_meta = self._metadata(client, show_key, cache) if show_key else {}
            ids = guid_ids(show_meta)
            return WatchItem(
                service="plex", service_item_id=rating_key, kind="episode",
                title=h.get("title", ""), show_title=h.get("grandparentTitle"),
                season=h.get("parentIndex"), episode=h.get("index"),
                year=show_meta.get("year"), watched_at=watched_at, progress=100.0,
                tmdb_show_id=int(ids["tmdb"]) if ids.get("tmdb", "").isdigit() else None,
                raw={"history": h},
            )
        return None   # hudba, fotky, klipy
