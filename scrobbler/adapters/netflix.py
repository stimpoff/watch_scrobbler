"""Netflix: historie sledování z účtu (stejná interní API, jaká používá web
a rozšíření Universal Trakt Scrobbler). Volání běží uvnitř přihlášené stránky,
takže jdou se stejnými cookies a hlavičkami jako běžný prohlížeč.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from ..browser import Capture, settle
from ..models import WatchItem, from_unix
from .base import Adapter, AdapterError, LoginRequired

HOST = "https://www.netflix.com"

# Načte session údaje z objektu window.netflix (profil, userGuid, BUILD_IDENTIFIER).
JS_SESSION = """
() => {
  const n = window.netflix;
  if (!n || !n.reactContext) return null;
  const u = n.reactContext.models.userInfo.data;
  const sd = n.reactContext.models.serverDefs && n.reactContext.models.serverDefs.data;
  return {authURL: u.authURL, name: u.name, userGuid: u.userGuid,
          membershipStatus: u.membershipStatus,
          buildIdentifier: sd ? sd.BUILD_IDENTIFIER : null};
}
"""

# Stránka historie (pathEvaluator, callPath ["aui","viewingActivity",page,size]).
JS_HISTORY = """
async ({page, size, guid}) => {
  const callPath = JSON.stringify(["aui", "viewingActivity", page, size]);
  const url = "/api/aui/pathEvaluator/web/%5E2.0.0?method=call&callPath="
              + encodeURIComponent(callPath) + "&falcor_server=0.1.0";
  const r = await fetch(url, {
    method: "POST", credentials: "include",
    headers: {"content-type": "application/x-www-form-urlencoded",
              "x-netflix.request.routing": '{"path":"/nq/aui/endpoint/%5E1.0.0-web/pathEvaluator","control_tag":"auinqweb"}'},
    body: "param=" + encodeURIComponent(JSON.stringify({guid}))
  });
  return {status: r.status, text: await r.text()};
}
"""

# Metadata titulu (seriál vrátí všechny sezóny a díly s čísly).
JS_METADATA = """
async ({id, bases}) => {
  for (const base of bases) {
    try {
      const r = await fetch(base + "/metadata?languages=en-US&movieid=" + id, {credentials: "include"});
      if (r.ok) { const j = await r.json(); if (j && j.video) return {base, data: j}; }
    } catch (e) {}
  }
  return null;
}
"""


def history_from_response(text: str) -> list[dict[str, Any]]:
    data = json.loads(text)
    return (((data.get("jsonGraph") or {}).get("aui") or {}).get("viewingActivity") or {}).get("value", {}).get("viewedItems") or []


def progress_of(item: dict[str, Any]) -> Optional[float]:
    b, d = item.get("bookmark"), item.get("duration")
    if isinstance(b, (int, float)) and isinstance(d, (int, float)) and d > 0:
        return round(min(100.0, max(0.0, b / d * 100)), 2)
    return None


def episode_numbers(meta: Optional[dict[str, Any]], movie_id: int) -> tuple[Optional[int], Optional[int], Optional[int], Optional[int], Optional[float]]:
    """Z metadat seriálu najde (sezóna, díl, rok, runtime, bookmark) pro dané id dílu."""
    if not meta:
        return None, None, None, None, None
    video = meta.get("video") or {}
    if video.get("hiddenEpisodeNumbers"):
        return None, None, video.get("year"), None, None
    for season in video.get("seasons") or []:
        for ep in season.get("episodes") or []:
            if ep.get("id") == movie_id or ep.get("episodeId") == movie_id:
                bookmark = (ep.get("bookmark") or {}).get("offset")
                return season.get("seq"), ep.get("seq"), video.get("year"), ep.get("runtime"), bookmark
    return None, None, video.get("year"), None, None


def to_watch_item(h: dict[str, Any], meta: Optional[dict[str, Any]]) -> WatchItem:
    movie_id = int(h["movieID"])
    watched_at = from_unix(h["date"])
    progress = progress_of(h)
    if "series" in h:
        season, episode, year, runtime, bookmark = episode_numbers(meta, movie_id)
        if progress is None and isinstance(bookmark, (int, float)) and runtime:
            progress = round(min(100.0, bookmark / runtime * 100), 2)
        show_title = ((meta or {}).get("video") or {}).get("title") or h.get("seriesTitle") or ""
        return WatchItem(
            service="netflix", service_item_id=str(movie_id), kind="episode",
            title=h.get("episodeTitle") or h.get("title") or "", show_title=show_title.strip(),
            season=season, episode=episode, year=year, watched_at=watched_at, progress=progress,
            raw={"history": h},
        )
    video = (meta or {}).get("video") or {}
    if progress is None:
        bookmark = (video.get("bookmark") or {}).get("offset")
        if isinstance(bookmark, (int, float)) and video.get("runtime"):
            progress = round(min(100.0, bookmark / video["runtime"] * 100), 2)
    return WatchItem(
        service="netflix", service_item_id=str(movie_id), kind="movie",
        title=(video.get("title") or h.get("title") or "").strip(), year=video.get("year"),
        watched_at=watched_at, progress=progress, raw={"history": h},
    )


class NetflixAdapter(Adapter):
    name = "netflix"
    login_url = f"{HOST}/login"

    async def fetch(self) -> list[WatchItem]:
        assert self.browser is not None
        pages = int(self.opt("pages", 2))         # 2 × 50 posledních položek stačí na běžný provoz
        async with self.browser.page(self.name) as page:
            await page.goto(f"{HOST}/browse", wait_until="domcontentloaded")
            if "/login" in page.url:
                raise LoginRequired("Netflix: přihlášení vypršelo")
            session = await page.evaluate(JS_SESSION)
            if not session or not session.get("userGuid"):
                raise LoginRequired("Netflix: nepodařilo se načíst session (vyber profil a zkus login znovu)")

            history: list[dict[str, Any]] = []
            for p in range(pages):
                res = await page.evaluate(JS_HISTORY, {"page": p, "size": 50, "guid": session["userGuid"]})
                if res["status"] != 200:
                    raise AdapterError(f"Netflix historie: HTTP {res['status']}")
                items = history_from_response(res["text"])
                history.extend(items)
                if len(items) < 50:
                    break

            bases = [f"{HOST}/nq/website/memberapi/release"]
            if session.get("buildIdentifier"):
                bases += [f"{HOST}/nq/website/memberapi/{session['buildIdentifier']}",
                          f"{HOST}/api/shakti/{session['buildIdentifier']}"]
            bases.append(f"{HOST}/api/shakti/mre")

            metadata: dict[int, Optional[dict[str, Any]]] = {}
            for h in history:
                key = int(h.get("series") or h["movieID"])
                if key not in metadata:
                    res = await page.evaluate(JS_METADATA, {"id": key, "bases": bases})
                    metadata[key] = res["data"] if res else None
                    if res:
                        bases = [res["base"]] + [b for b in bases if b != res["base"]]

        self.log.info("Netflix: %d položek historie", len(history))
        return [to_watch_item(h, metadata.get(int(h.get("series") or h["movieID"]))) for h in history]

    async def discover(self) -> int:
        assert self.browser is not None
        cap = Capture()
        async with self.browser.page(self.name, cap) as page:
            await page.goto(f"{HOST}/settings/viewed/", wait_until="domcontentloaded")
            await settle(page)
        return cap.dump(self.cfg.discovery_dir / self.name)
