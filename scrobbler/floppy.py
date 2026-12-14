"""Klient pro Floppy (self-hosted tracker, https://github.com/dannyvfilms/Floppy).

Zápis jde přes obecný scrobble endpoint `POST /api/v1/scrobble/` s akcí `stop`,
stejně jako to dělají jiné přehrávače. Přihlášení je osobní token z Floppy
(Settings → Integrations → App tokens), posílá se jako `Authorization: Bearer`.

Každé zhlédnutí nese `client_event_id` odvozený z obsahu požadavku, takže
opakované poslání téhož (např. po výpadku sítě) Floppy nezapíše podruhé.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

log = logging.getLogger(__name__)

MODES = ("play", "mark")


class FloppyError(RuntimeError):
    """Dočasná chyba (síť, 5xx, 429, špatný token): zkusí se to při dalším běhu znovu."""


class FloppyRejected(FloppyError):
    """Floppy záznam odmítl (400/404/409): opakování nepomůže, je potřeba se podívat ručně."""


def _played_at(value: str) -> str:
    """ISO čas s časovou zónou; Floppy naivní čas nebere."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_scrobble(e: dict[str, Any], mode: str = "play") -> dict[str, Any]:
    """Z řádku tabulky events postaví tělo pro POST /api/v1/scrobble/."""
    body: dict[str, Any] = {
        "action": "stop",
        "completed": True,
        "manual": mode == "mark",
        "played_at": _played_at(e["watched_at"]),
    }
    if e["kind"] == "movie":
        ids: dict[str, str] = {"tmdb": str(int(e["tmdb_id"]))}
        if e.get("imdb_id"):
            ids["imdb"] = str(e["imdb_id"])
        body.update(media_type="movie", ids=ids, title=e["title"])
    else:
        body.update(
            media_type="episode",
            # u dílu jde o ID seriálu; čísla řady a dílu jsou v pořadí TMDB
            ids={"tmdb": str(int(e["tmdb_show_id"]))},
            coordinate_source="tmdb",
            season_number=int(e["season"]),
            episode_number=int(e["episode"]),
            title=e["title"],
            series_title=e.get("show_title") or e["title"],
        )
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]
    body["client_event_id"] = f"watch-scrobbler-{e['id']}-{digest}"
    return body


class Floppy:
    def __init__(self, url: str, token: str, mode: str = "play", verify_ssl: bool = True):
        if not url or not token:
            raise ValueError("Chybí FLOPPY_URL / FLOPPY_TOKEN")
        if mode not in MODES:
            raise ValueError(f"floppy.mode musí být jedno z {MODES}")
        self.url = url.rstrip("/")
        self.mode = mode
        self.client = httpx.Client(
            base_url=self.url,
            timeout=30,
            verify=verify_ssl,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "watch-scrobbler/1.0",
            },
        )

    def close(self) -> None:
        self.client.close()

    def _request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> httpx.Response:
        for attempt in range(4):
            try:
                r = self.client.request(method, path, json=body)
            except httpx.HTTPError as exc:
                raise FloppyError(f"{path}: {type(exc).__name__}: {exc}") from exc
            if r.status_code == 429 or (r.status_code == 503 and attempt < 3):
                time.sleep(int(r.headers.get("Retry-After", "2") or 2) + attempt)
                continue
            return r
        raise FloppyError(f"{path}: opakovaně HTTP {r.status_code}")

    @staticmethod
    def _detail(r: httpx.Response) -> str:
        try:
            data = r.json()
            text = data.get("detail") or data.get("code") or json.dumps(data, ensure_ascii=False)
        except ValueError:
            text = r.text
        return f"HTTP {r.status_code} {str(text)[:300]}"

    def scrobble(self, e: dict[str, Any]) -> dict[str, Any]:
        """Zapíše jedno zhlédnutí. Vyhodí FloppyRejected (trvalé) nebo FloppyError (dočasné)."""
        body = build_scrobble(e, self.mode)
        r = self._request("POST", "/api/v1/scrobble/", body)
        if r.status_code == 200:
            return r.json() if r.content else {}
        if r.status_code in (400, 404, 409):
            raise FloppyRejected(self._detail(r))
        if r.status_code in (401, 403):
            raise FloppyError(f"{self._detail(r)} (neplatný token, nebo mu chybí oprávnění scrobble:write)")
        raise FloppyError(self._detail(r))

    def check(self) -> tuple[bool, str]:
        """Ověří adresu a token na endpointu s nejmenším oprávněním (doporučení z dokumentace Floppy)."""
        try:
            r = self._request("GET", "/api/v1/sync/connections/")
        except FloppyError as exc:
            return False, str(exc)
        if r.status_code == 200:
            return True, "spojení i token fungují"
        if r.status_code in (401, 403):
            return False, "Floppy odmítl token (neplatný, odvolaný nebo bez oprávnění sync:read)"
        if r.status_code == 404:
            return False, "na té adrese Floppy API není (zkontroluj FLOPPY_URL)"
        return False, self._detail(r)
