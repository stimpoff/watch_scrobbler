"""Načtení konfigurace z config.yaml a proměnných prostředí."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


@dataclass
class Config:
    data_dir: Path
    # Klíče a tokeny (z prostředí, ne z YAML)
    tmdb_token: str | None
    trakt_client_id: str | None
    trakt_client_secret: str | None
    plex_url: str | None
    plex_token: str | None
    webhook_secret: str | None
    # Chování
    watched_threshold: float = 90.0         # % délky, od kdy je dokoukáno
    accept_unknown_progress: bool = True    # když služba průběh neřekne
    language: str = "cs-CZ"
    region: str = "CZ"
    nightly_at: str = "03:30"               # místní čas noční kontroly
    timezone: str = "Europe/Prague"
    dry_run: bool = False                   # nic nezapisovat do Traktu
    services: dict[str, dict[str, Any]] = field(default_factory=dict)
    # mapování aplikace z HA (app_id / app_name) -> adaptér služby
    ha_app_map: dict[str, str] = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scrobbler.sqlite3"

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "state"

    @property
    def discovery_dir(self) -> Path:
        return self.data_dir / "discovery"

    def service_enabled(self, name: str) -> bool:
        return bool(self.services.get(name, {}).get("enabled", False))

    def service_opt(self, name: str, key: str, default: Any = None) -> Any:
        return self.services.get(name, {}).get(key, default)


DEFAULT_SERVICES: dict[str, dict[str, Any]] = {
    "netflix": {"enabled": True, "interval_minutes": 0},
    "hbomax": {"enabled": True, "interval_minutes": 0},
    "oneplay": {"enabled": True, "interval_minutes": 0},
    "primaplus": {"enabled": True, "interval_minutes": 0},
    "plex": {"enabled": True, "interval_minutes": 15},
    "ha": {"enabled": True},
}

DEFAULT_HA_APP_MAP: dict[str, str] = {
    # Apple TV (pyatv) app_id
    "com.netflix.Netflix": "netflix",
    "com.wbd.stream": "hbomax",
    "com.hbo.hbonow": "hbomax",
    "com.plexapp.plex": "plex",
    # podle názvu aplikace (app_name), pro jistotu
    "Netflix": "netflix",
    "HBO Max": "hbomax",
    "Max": "hbomax",
    "Plex": "plex",
    "Oneplay": "oneplay",
    "prima+": "primaplus",
    "Prima+": "primaplus",
}


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    data_dir = Path(_env("SCROBBLER_DATA", "/data") or "/data")
    cfg_path = Path(path) if path else data_dir / "config.yaml"
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    services = {k: dict(v) for k, v in DEFAULT_SERVICES.items()}
    for name, opts in (raw.get("services") or {}).items():
        services.setdefault(name, {}).update(opts or {})

    app_map = dict(DEFAULT_HA_APP_MAP)
    app_map.update(raw.get("ha_app_map") or {})

    cfg = Config(
        data_dir=data_dir,
        tmdb_token=_env("TMDB_TOKEN"),
        trakt_client_id=_env("TRAKT_CLIENT_ID"),
        trakt_client_secret=_env("TRAKT_CLIENT_SECRET"),
        plex_url=_env("PLEX_URL", raw.get("plex_url")),
        plex_token=_env("PLEX_TOKEN"),
        webhook_secret=_env("WEBHOOK_SECRET"),
        watched_threshold=float(raw.get("watched_threshold", 90)),
        accept_unknown_progress=bool(raw.get("accept_unknown_progress", True)),
        language=raw.get("language", "cs-CZ"),
        region=raw.get("region", "CZ"),
        nightly_at=str(raw.get("nightly_at", "03:30")),
        timezone=raw.get("timezone", "Europe/Prague"),
        dry_run=bool(raw.get("dry_run", False)) or _env("DRY_RUN") == "1",
        services=services,
        ha_app_map=app_map,
    )
    for d in (cfg.data_dir, cfg.state_dir, cfg.discovery_dir):
        d.mkdir(parents=True, exist_ok=True)
    return cfg
