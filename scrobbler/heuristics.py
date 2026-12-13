"""Pomůcky pro služby bez historie: hledání průběhu v JSON, čísla dílů v textu,
a vyhodnocení změn v seznamu „Pokračovat ve sledování“."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

from .models import WatchItem, utcnow

# ---------- procházení JSON ----------

def walk(obj: Any) -> Iterator[dict[str, Any]]:
    """Projde všechny slovníky ve vnořené struktuře."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


_PERCENT_KEYS = re.compile(r"(progress|percent|watched.?ratio|completion)", re.I)
_POSITION_KEYS = re.compile(r"^(position|offset|bookmark|watched.?(time|seconds|position)|playback.?position|resume.?(time|position)|last.?position|current.?time)$", re.I)
_DURATION_KEYS = re.compile(r"^(duration|runtime|length|total.?(time|duration)|video.?duration)$", re.I)


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def find_progress(d: dict[str, Any], depth: int = 2) -> Optional[float]:
    """Pokusí se v dlaždici najít průběh v procentech (0–100).

    Hledá klíče typu progress/percent, nebo dvojici pozice + délka.
    Prohledává i vnořené objekty do zadané hloubky.
    """
    position = duration = None
    for k, v in d.items():
        n = _num(v)
        if n is not None:
            if _PERCENT_KEYS.search(k):
                if 0 <= n <= 1 and not float(n).is_integer():
                    return round(n * 100, 2)
                if 0 <= n <= 100:
                    return round(n, 2)
            elif _POSITION_KEYS.match(k):
                position = n
            elif _DURATION_KEYS.match(k):
                duration = n
        elif isinstance(v, dict) and depth > 0:
            p = find_progress(v, depth - 1)
            if p is not None:
                return p
    if position is not None and duration and duration > 0:
        return round(min(100.0, max(0.0, position / duration * 100)), 2)
    return None


# ---------- čísla sezóny a dílu v textu ----------

_SE_PATTERNS = [
    re.compile(r"\bS(?P<s>\d{1,2})\s*[:.]?\s*E(?P<e>\d{1,4})\b", re.I),                       # S01E03, S1 E3, S1:E3
    re.compile(r"(?P<s>\d{1,2})\.\s*(?:řada|série|serie|sezóna|sezona)\D{0,6}(?P<e>\d{1,4})\.\s*(?:díl|dil|epizoda|část)", re.I),
    re.compile(r"(?:řada|série|serie|sezóna|sezona)\s*(?P<s>\d{1,2})\D{1,12}(?:díl|dil|epizoda|ep\.?)\s*(?P<e>\d{1,4})", re.I),
    re.compile(r"\b(?P<s>\d{1,2})x(?P<e>\d{1,3})\b"),
]
_EP_ONLY = re.compile(r"(?:(?P<e1>\d{1,4})\.\s*(?:díl|dil|epizoda|část))|(?:(?:díl|dil|epizoda|ep\.?)\s*(?P<e2>\d{1,4}))", re.I)


def parse_season_episode(*texts: Optional[str]) -> tuple[Optional[int], Optional[int]]:
    for t in texts:
        if not t:
            continue
        for p in _SE_PATTERNS:
            m = p.search(t)
            if m:
                return int(m.group("s")), int(m.group("e"))
    for t in texts:
        if not t:
            continue
        m = _EP_ONLY.search(t)
        if m:
            return None, int(m.group("e1") or m.group("e2"))
    return None, None


# ---------- vyhodnocení „Pokračovat ve sledování“ ----------

@dataclass
class Tile:
    """Jedna dlaždice ze seznamu rozkoukaných."""
    key: str                       # stabilní id ve službě
    title: str                     # film, nebo název seriálu
    kind: str = "unknown"          # movie / episode / unknown
    episode_title: Optional[str] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    year: Optional[int] = None
    progress: Optional[float] = None
    series_key: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k != "raw"}


def diff_continue_watching(service: str, previous: dict[str, dict[str, Any]], current: list[Tile],
                           threshold: float, disappear_threshold: float = 60.0) -> list[WatchItem]:
    """Porovná minulý a aktuální stav seznamu a odvodí dokoukané položky.

    Pravidla:
      1. průběh dlaždice >= threshold                         -> dokoukáno
      2. dlaždice zmizela a minule měla >= disappear_threshold -> nejspíš dokoukáno
      3. u seriálu se objevil vyšší díl stejné řady/seriálu    -> předchozí díl dokoukán
    """
    now = utcnow()
    out: dict[str, WatchItem] = {}
    current_by_key = {t.key: t for t in current}

    def make(t: dict[str, Any], progress: Optional[float], reason: str) -> WatchItem:
        kind = t.get("kind") or "unknown"
        is_ep = kind == "episode" or t.get("season") is not None or t.get("episode") is not None
        item_id = t["key"]
        if is_ep and t.get("episode") is not None:
            # dlaždice bývá klíčovaná seriálem -> id dílu odvodíme z čísel
            item_id = f'{t.get("series_key") or t["key"]}:s{t.get("season") or 0}e{t["episode"]}'
        return WatchItem(
            service=service,
            service_item_id=item_id,
            kind="episode" if is_ep else ("movie" if kind == "movie" else "unknown"),
            title=(t.get("episode_title") or t["title"]) if is_ep else t["title"],
            show_title=t["title"] if is_ep else None,
            season=t.get("season"),
            episode=t.get("episode"),
            year=t.get("year"),
            watched_at=now,
            progress=progress,
            raw={"reason": reason, "tile": t},
        )

    # 1) aktuální dlaždice nad prahem
    for t in current:
        if t.progress is not None and t.progress >= threshold:
            done = make(t.to_dict(), t.progress, "progress")
            out[done.service_item_id] = done

    # 2) zmizelé dlaždice
    for key, prev in previous.items():
        if key in current_by_key:
            continue
        p = prev.get("progress")
        if p is not None and p >= disappear_threshold:
            done = make(prev["data"], 100.0, "disappeared")
            out.setdefault(done.service_item_id, done)

    # 3) posun na další díl
    for key, prev in previous.items():
        pd = prev["data"]
        if pd.get("episode") is None or not pd.get("series_key"):
            continue
        for t in current:
            if t.series_key != pd["series_key"] or t.episode is None:
                continue
            same_season = (t.season or 0) == (pd.get("season") or 0)
            later = (t.season or 0) > (pd.get("season") or 0) or (same_season and t.episode > pd["episode"])
            if later:
                done = make(pd, 100.0, "next-episode")
                out.setdefault(done.service_item_id, done)
    return list(out.values())
