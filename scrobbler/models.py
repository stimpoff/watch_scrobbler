"""Společné datové struktury."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Literal, Optional

Kind = Literal["movie", "episode", "unknown"]


@dataclass
class WatchItem:
    """Jedno zhlédnutí, jak ho nahlásil adaptér služby.

    Adaptér vyplní, co ví. Párování na TMDB a zápis do Traktu řeší pipeline.
    """

    service: str                      # "netflix", "hbomax", "plex", ...
    service_item_id: str              # id položky ve službě (díl/film)
    kind: Kind
    title: str                        # název filmu, nebo název dílu
    watched_at: datetime              # kdy (UTC)
    show_title: Optional[str] = None  # u dílů název seriálu
    season: Optional[int] = None
    episode: Optional[int] = None
    year: Optional[int] = None
    progress: Optional[float] = None  # 0–100, None = neznámé
    tmdb_id: Optional[int] = None     # pokud ho služba rovnou dá (Plex)
    tmdb_show_id: Optional[int] = None
    imdb_id: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.watched_at.tzinfo is None:
            self.watched_at = self.watched_at.replace(tzinfo=timezone.utc)

    @property
    def dedup_key(self) -> str:
        """Jedno zhlédnutí jedné položky za den = jeden záznam."""
        return f"{self.service}|{self.service_item_id}|{self.watched_at.date().isoformat()}"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["watched_at"] = self.watched_at.isoformat()
        return d


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def from_unix(ts: float) -> datetime:
    """Unixový čas v sekundách nebo milisekundách -> datetime UTC."""
    if ts > 10_000_000_000:  # milisekundy
        ts = ts / 1000
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def from_iso(value: str) -> datetime:
    value = value.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
