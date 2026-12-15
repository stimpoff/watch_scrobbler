"""Apple TV+ (web tv.apple.com).

Apple nemá veřejné API ani stránku s historií sledování. Web ale při načtení „Sledovat nyní“
stahuje z interního API (`/api/uts/v3/...`) řadu „Pokračovat ve sledování“ (Up Next).
Adaptér stránku projde, odpovědi zachytí, najde v nich tuto řadu a dokoukané odvodí
z rozdílu snímků (viz `ContinueWatchingAdapter`). Zpětně se starší historie nenačte.

Struktura odpovědí není veřejně popsaná, parser proto hledá obecně:
řadu (shelf) s `items`, jejíž id nebo název zní jako Up Next / Pokračovat, a v ní položky
typu Movie / Episode / Show. Když Apple formát změní, `discover appletv` uloží odpovědi
do data/discovery/appletv/ a parser se podle nich upraví.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from ..browser import Capture, Captured, settle
from ..heuristics import Tile, find_progress, parse_season_episode, walk
from .base import LoginRequired
from .continue_watching import ContinueWatchingAdapter, first_str

HOST = "https://tv.apple.com"
UP_NEXT_RE = re.compile(r"up.?next|continue.?watching|pokra[cč]ovat", re.I)
# cookies, které web nastaví po přihlášení k Apple účtu (orientační, k ověření)
AUTH_COOKIES = ("media-user-token", "myacinfo", "itua")
_WRAPPERS = ("content", "playable", "item", "episode", "movie", "show")


def _shelf_id(d: dict[str, Any]) -> str:
    parts = [d.get(k) for k in ("id", "title", "header", "displayType", "type", "name", "collectionId")]
    header = d.get("header")
    if isinstance(header, dict):
        parts += [header.get("title"), header.get("id")]
    return " ".join(p for p in parts if isinstance(p, str))


def find_up_next_items(captured: Iterable[Any]) -> tuple[bool, list[dict[str, Any]]]:
    """Vrátí (řada nalezena, položky řady)."""
    found = False
    items: list[dict[str, Any]] = []
    for data in captured:
        for d in walk(data):
            lst = d.get("items")
            if not isinstance(lst, list) or not UP_NEXT_RE.search(_shelf_id(d)):
                continue
            found = True
            items.extend(x for x in lst if isinstance(x, dict))
    return found, items


def _unwrap(item: dict[str, Any]) -> dict[str, Any]:
    """Položka řady bývá obal kolem vlastního obsahu (content / playable …)."""
    for k in _WRAPPERS:
        inner = item.get(k)
        if isinstance(inner, dict) and (inner.get("type") or inner.get("title")):
            merged = dict(inner)
            for kk, vv in item.items():   # průběh bývá na obalu
                merged.setdefault(kk, vv)
            return merged
    return item


def _year(value: Any) -> Optional[int]:
    if isinstance(value, (int, float)) and value > 0:        # ms od epochy
        secs = value / 1000 if value > 10_000_000_000 else value
        try:
            return datetime.fromtimestamp(secs, tz=timezone.utc).year
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value[:4].isdigit():
        return int(value[:4])
    return None


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _progress(c: dict[str, Any]) -> Optional[float]:
    p = find_progress(c, depth=3)
    if p is not None:
        return p
    # Apple: záložka v sekundách (bookmark / playbackPosition) a délka v sekundách nebo ms
    pos = dur = None
    for d in walk(c):
        for k, v in d.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            lk = k.lower()
            if pos is None and ("bookmark" in lk or "elapsed" in lk or "resume" in lk):
                pos = float(v)
            elif dur is None and lk in ("duration", "durationinmilliseconds", "runtime", "durationinseconds"):
                dur = float(v) / 1000 if "milli" in lk else float(v)
    if pos is not None and dur:
        if dur > 100_000 and pos < dur / 500:
            pos *= 1000
        return round(min(100.0, max(0.0, pos / dur * 100)), 2)
    return None


def parse_item(raw: dict[str, Any]) -> Optional[Tile]:
    c = _unwrap(raw)
    ctype = (first_str(c, "type", "contentType", "kind") or "").lower()
    cid = first_str(c, "id", "adamId", "contentId", "canonicalId")
    show = c.get("show") if isinstance(c.get("show"), dict) else {}
    show_title = first_str(c, "showTitle", "seriesTitle") or first_str(show, "title", "name")
    show_id = first_str(c, "showId", "seriesId", "showCanonicalId") or first_str(show, "id")
    title = first_str(c, "title", "name")
    if not title and not show_title:
        return None
    progress = _progress(c)

    if ctype in ("episode",) or (show_title and ctype not in ("movie",)):
        season, episode = _int(c.get("seasonNumber")), _int(c.get("episodeNumber"))
        if episode is None:
            season, episode = parse_season_episode(first_str(c, "subtitle", "episodeTitle"), title)
        series = show_id or show_title or cid or ""
        return Tile(
            key=f"show:{series}", title=show_title or title or "", kind="episode",
            episode_title=title if show_title else None, season=season, episode=episode,
            year=_year(show.get("releaseDate")) if show else None,
            progress=progress, series_key=series, raw=c,
        )
    if ctype in ("show", "season"):
        # dlaždice celého seriálu bez dílu: aspoň se pamatuje průběh
        series = cid or show_id or title or ""
        # průběh se nebere, bez čísla dílu by se nedalo říct, co je dokoukané
        return Tile(key=f"show:{series}", title=title or show_title or "", kind="episode",
                    series_key=series, raw=c)
    key = cid or title or ""
    return Tile(key=f"movie:{key}", title=title or "", kind="movie" if ctype == "movie" else "unknown",
                year=_year(c.get("releaseDate") or c.get("releaseYear")), progress=progress, raw=c)


def extract(captured: Iterable[Any]) -> list[Tile]:
    _, items = find_up_next_items(captured)
    tiles = []
    for it in items:
        t = parse_item(it)
        if t and t.key.split(":", 1)[1]:
            tiles.append(t)
    return tiles


class AppleTvAdapter(ContinueWatchingAdapter):
    name = "appletv"
    login_url = HOST
    home_url = HOST
    capture_filter = r"tv\.apple\.com/api/|/uts/"

    def _storefront_url(self) -> str:
        sf = str(self.opt("storefront", "cz") or "").strip("/")
        return f"{HOST}/{sf}" if sf else HOST

    async def _crawl(self, cap: Capture) -> None:
        assert self.browser is not None
        async with self.browser.page(self.name, cap) as page:
            await page.goto(self._storefront_url(), wait_until="domcontentloaded")
            await settle(page)
            for path in self.opt("extra_paths", []):
                try:
                    await page.goto(HOST + path, wait_until="domcontentloaded")
                    await settle(page, 3)
                except Exception as exc:
                    self.log.debug("Apple TV %s: %s", path, exc)
            # Přihlášení je na tv.apple.com jen dialog, adresa se nemění. Odhlášení se proto pozná
            # podle chybějících přihlašovacích cookies a chybějící řady Up Next.
            names = {c.get("name", "") for c in await page.context.cookies()}
            found, _ = find_up_next_items(c.data for c in cap.items)
            if not found and not any(n in names for n in AUTH_COOKIES):
                raise LoginRequired("Apple TV+: nejsi přihlášený, spusť `login appletv`")

    def extract_tiles(self, captured: list[Captured]) -> list[Tile]:
        return extract(c.data for c in captured)
