"""HBO Max (platforma Warner Bros. Discovery, JSON:API).

Web při načítání domovské stránky a „Mého seznamu“ stahuje videa s dekorátorem
viewingHistory (viewed / completed / position / lastReportedTimestamp).
Adaptér stránky projde, odpovědi zachytí a z videí sestaví zhlédnutí.
Navíc si z odchycené adresy API zkusí přímo vyžádat „my-stuff“ s historií.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from ..browser import Capture, settle
from ..models import WatchItem, from_iso
from .base import Adapter, LoginRequired

HOST = "https://play.hbomax.com"
API_HOST_RE = re.compile(r"https://default\.[a-z0-9-]+\.[a-z0-9-]+\.api\.[a-z.]+", re.I)
MOVIE_TYPES = {"MOVIE", "STANDALONE", "STANDALONE_FEATURE", "FEATURE", "FILM"}


def _documents(captured: Iterable[Any]) -> Iterable[dict[str, Any]]:
    for doc in captured:
        if isinstance(doc, dict) and ("data" in doc or "included" in doc):
            yield doc


def parse_documents(docs: Iterable[dict[str, Any]], threshold: float) -> list[WatchItem]:
    """Z JSON:API dokumentů vytáhne videa s historií sledování."""
    shows: dict[str, dict[str, Any]] = {}
    videos: dict[str, dict[str, Any]] = {}
    for doc in docs:
        entries: list[Any] = []
        data = doc.get("data")
        entries.extend(data if isinstance(data, list) else [data] if isinstance(data, dict) else [])
        entries.extend(doc.get("included") or [])
        for e in entries:
            if not isinstance(e, dict):
                continue
            etype, eid = e.get("type"), e.get("id")
            if not eid:
                continue
            if etype == "show":
                shows[eid] = e
            elif etype == "video" and (e.get("attributes") or {}).get("viewingHistory"):
                prev = videos.get(eid)
                if prev is None or _ts(e) >= _ts(prev):
                    videos[eid] = e

    items: list[WatchItem] = []
    for vid, v in videos.items():
        a = v.get("attributes") or {}
        vh = a.get("viewingHistory") or {}
        if not vh.get("viewed"):
            continue
        progress = _progress(vh, a)
        if vh.get("completed"):
            progress = max(progress or 0, 100.0)
        when = vh.get("lastReportedTimestamp") or a.get("airDate") or a.get("firstAvailableDate")
        if not when:
            continue
        show_id = (((v.get("relationships") or {}).get("show") or {}).get("data") or {}).get("id")
        show = shows.get(show_id or "", {})
        show_attr = show.get("attributes") or {}
        video_type = (a.get("videoType") or "").upper()
        year = _year(a.get("airDate") or a.get("firstAvailableDate") or show_attr.get("premiereDate"))
        is_movie = video_type in MOVIE_TYPES or (show_attr.get("showType") or "").upper() == "MOVIE"
        if is_movie:
            items.append(WatchItem(
                service="hbomax", service_item_id=vid, kind="movie",
                title=(show_attr.get("name") or a.get("name") or "").strip(), year=_year(show_attr.get("premiereDate")) or year,
                watched_at=from_iso(when), progress=progress, raw={"video": a, "show": show_attr},
            ))
        elif video_type == "EPISODE":
            items.append(WatchItem(
                service="hbomax", service_item_id=vid, kind="episode",
                title=(a.get("name") or "").strip(), show_title=(show_attr.get("name") or "").strip() or None,
                season=a.get("seasonNumber"), episode=a.get("episodeNumber"), year=year,
                watched_at=from_iso(when), progress=progress, raw={"video": a, "show": show_attr},
            ))
        # trailery, upoutávky a extra obsah ignorujeme
    return items


def _ts(e: dict[str, Any]) -> str:
    return ((e.get("attributes") or {}).get("viewingHistory") or {}).get("lastReportedTimestamp") or ""


def _year(value: Optional[str]) -> Optional[int]:
    return int(value[:4]) if value and value[:4].isdigit() else None


def _progress(vh: dict[str, Any], a: dict[str, Any]) -> Optional[float]:
    pos = vh.get("position")
    dur = a.get("videoDuration") or a.get("duration")
    if isinstance(pos, (int, float)) and isinstance(dur, (int, float)) and dur > 0:
        if dur > 100_000 and pos < dur / 500:   # délka v ms, pozice v s
            pos *= 1000
        return round(min(100.0, pos / dur * 100), 2)
    return None


class HboMaxAdapter(Adapter):
    name = "hbomax"
    login_url = f"{HOST}/signIn"

    async def _crawl(self, cap: Capture) -> None:
        assert self.browser is not None
        async with self.browser.page(self.name, cap) as page:
            await page.goto(HOST, wait_until="domcontentloaded")
            await settle(page)
            if re.search(r"/(signIn|sign-in|login)", page.url, re.I):
                raise LoginRequired("HBO Max: přihlášení vypršelo")
            for path in self.opt("extra_paths", ["/my-stuff"]):
                try:
                    await page.goto(HOST + path, wait_until="domcontentloaded")
                    await settle(page, 3)
                except Exception as exc:
                    self.log.debug("HBO Max %s: %s", path, exc)
            # přímý dotaz na „my-stuff“ s historií, pokud známe adresu API
            api = next((m.group(0) for c in cap.items if (m := API_HOST_RE.match(c.url))), None)
            if api:
                url = (f"{api}/cms/routes/my-stuff?include=default&decorators=viewingHistory,isFavorite"
                       f"&page[items.size]=100")
                res = await page.evaluate(
                    "async (u) => { const r = await fetch(u, {credentials: 'include'}); "
                    "return {status: r.status, text: await r.text()}; }", url)
                if res["status"] == 200:
                    cap.add(url, "http", res["text"])

    async def fetch(self) -> list[WatchItem]:
        cap = Capture(url_filter=re.compile(r"api\.|/cms/|/content/", re.I))
        await self._crawl(cap)
        items = parse_documents(_documents(c.data for c in cap.items), self.cfg.watched_threshold)
        self.log.info("HBO Max: %d odpovědí, %d zhlédnutí", len(cap.items), len(items))
        return items

    async def discover(self) -> int:
        cap = Capture()
        await self._crawl(cap)
        return cap.dump(self.cfg.discovery_dir / self.name)
