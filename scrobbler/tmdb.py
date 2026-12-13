"""Párování názvů ze služeb na TMDB id."""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Optional

import httpx

log = logging.getLogger(__name__)

API = "https://api.themoviedb.org/3"


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def similarity(a: str, b: str) -> float:
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class Match:
    tmdb_id: int
    title: str
    year: Optional[int]
    score: float


def score_candidate(query: str, year: Optional[int], cand: dict[str, Any], kind: str) -> float:
    """0–1. Název (lokalizovaný i originální), rok, popularita jako slabý tiebreak."""
    if kind == "movie":
        titles = [cand.get("title", ""), cand.get("original_title", "")]
        date = cand.get("release_date") or ""
    else:
        titles = [cand.get("name", ""), cand.get("original_name", "")]
        date = cand.get("first_air_date") or ""
    title_score = max(similarity(query, t) for t in titles if t is not None) if titles else 0.0
    cand_year = int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else None

    year_score = 0.5
    if year and cand_year:
        diff = abs(year - cand_year)
        year_score = 1.0 if diff == 0 else 0.8 if diff == 1 else 0.3 if diff <= 3 else 0.0
    popularity = min(float(cand.get("popularity") or 0) / 100.0, 1.0)
    return 0.75 * title_score + 0.2 * year_score + 0.05 * popularity


def pick_best(query: str, year: Optional[int], results: list[dict[str, Any]], kind: str,
              min_score: float = 0.82, min_gap: float = 0.04) -> tuple[Optional[Match], list[Match]]:
    """Vybere nejlepší kandidát. Když je nejistý (nízké skóre, nebo dva skoro stejní), vrátí None."""
    scored: list[Match] = []
    for cand in results[:10]:
        s = score_candidate(query, year, cand, kind)
        title = cand.get("title") or cand.get("name") or ""
        date = cand.get("release_date") or cand.get("first_air_date") or ""
        scored.append(Match(int(cand["id"]), title, int(date[:4]) if date[:4].isdigit() else None, s))
    scored.sort(key=lambda m: m.score, reverse=True)
    if not scored:
        return None, []
    best = scored[0]
    if best.score < min_score:
        return None, scored[:5]
    if len(scored) > 1 and best.score - scored[1].score < min_gap and normalize(best.title) == normalize(scored[1].title):
        # dvě stejně pojmenované věci (remake, stejný název) a rok nerozhodl
        if not year:
            return None, scored[:5]
    return best, scored[:5]


class TMDB:
    def __init__(self, token: str, language: str = "cs-CZ"):
        if not token:
            raise ValueError("Chybí TMDB_TOKEN")
        self.language = language
        headers = {"Accept": "application/json"}
        params: dict[str, str] = {}
        if token.startswith("ey"):           # v4 Read Access Token
            headers["Authorization"] = f"Bearer {token}"
        else:                                 # v3 api_key
            params["api_key"] = token
        self.client = httpx.Client(base_url=API, headers=headers, params=params, timeout=20)

    def close(self) -> None:
        self.client.close()

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        r = self.client.get(path, params={k: v for k, v in params.items() if v is not None})
        r.raise_for_status()
        return r.json()

    def search(self, kind: str, query: str, year: Optional[int] = None,
               language: Optional[str] = None) -> list[dict[str, Any]]:
        lang = language or self.language
        if kind == "movie":
            data = self._get("/search/movie", query=query, year=year, language=lang)
            results = data.get("results", [])
            if not results and year:
                results = self._get("/search/movie", query=query, language=lang).get("results", [])
        else:
            data = self._get("/search/tv", query=query, language=lang)
            results = data.get("results", [])
        return results

    def match(self, kind: str, query: str, year: Optional[int] = None) -> tuple[Optional[Match], list[Match]]:
        # u seriálů je rok z dílu často pozdější než rok premiéry seriálu -> rok jen u filmů
        y = year if kind == "movie" else None
        best, cands = pick_best(query, y, self.search(kind, query, year), kind)
        if best is None and not self.language.startswith("en"):
            # služba mohla poslat anglický název, zkusíme i anglické názvy z TMDB
            best_en, cands_en = pick_best(query, y, self.search(kind, query, year, "en-US"), kind)
            if best_en is not None:
                return best_en, cands_en
            cands = sorted(cands + cands_en, key=lambda m: m.score, reverse=True)[:5]
        return best, cands

    def find_by_imdb(self, imdb_id: str) -> dict[str, Any]:
        return self._get(f"/find/{imdb_id}", external_source="imdb_id")

    def episode_exists(self, show_id: int, season: int, episode: int) -> bool:
        try:
            self._get(f"/tv/{show_id}/season/{season}/episode/{episode}")
            return True
        except httpx.HTTPStatusError:
            return False

    def episode_by_title(self, show_id: int, episode_title: str) -> Optional[tuple[int, int]]:
        """Najde (sezóna, díl) podle názvu dílu. Pro služby, které čísla nedají."""
        show = self._get(f"/tv/{show_id}", language=self.language)
        best: tuple[float, Optional[tuple[int, int]]] = (0.0, None)
        for season in show.get("seasons", []):
            num = season.get("season_number")
            if num is None or num == 0:
                continue
            data = self._get(f"/tv/{show_id}/season/{num}", language=self.language)
            for ep in data.get("episodes", []):
                s = similarity(episode_title, ep.get("name", ""))
                if s > best[0]:
                    best = (s, (num, ep.get("episode_number")))
        return best[1] if best[0] >= 0.85 else None
