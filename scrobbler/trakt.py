"""Klient Trakt API: přihlášení přes device code, obnova tokenu, zápis historie."""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

import httpx

from .store import Store

log = logging.getLogger(__name__)

API = "https://api.trakt.tv"
TOKEN_KEY = "trakt_token"


class TraktError(RuntimeError):
    pass


class Trakt:
    def __init__(self, client_id: str, client_secret: str, store: Store):
        if not client_id or not client_secret:
            raise ValueError("Chybí TRAKT_CLIENT_ID / TRAKT_CLIENT_SECRET")
        self.client_id = client_id
        self.client_secret = client_secret
        self.store = store
        self.client = httpx.Client(
            base_url=API,
            timeout=30,
            headers={
                "Content-Type": "application/json",
                "trakt-api-version": "2",
                "trakt-api-key": client_id,
                "User-Agent": "watch-scrobbler/1.0",
            },
        )

    def close(self) -> None:
        self.client.close()

    # ---------- přihlášení ----------
    def device_auth(self, show: Callable[[str], None] = print) -> None:
        """Jednorázové přihlášení: vypíše kód, uživatel ho zadá na trakt.tv/activate."""
        r = self.client.post("/oauth/device/code", json={"client_id": self.client_id})
        r.raise_for_status()
        code = r.json()
        show(f"Otevři {code['verification_url']} a zadej kód: {code['user_code']}")
        interval = int(code.get("interval", 5))
        deadline = time.time() + int(code.get("expires_in", 600))
        while time.time() < deadline:
            time.sleep(interval)
            t = self.client.post(
                "/oauth/device/token",
                json={"code": code["device_code"], "client_id": self.client_id,
                      "client_secret": self.client_secret},
            )
            if t.status_code == 200:
                self._save_token(t.json())
                show("Přihlášení do Traktu proběhlo.")
                return
            if t.status_code == 400:      # ještě nepotvrzeno
                continue
            if t.status_code == 429:      # moc rychle
                interval += 1
                continue
            raise TraktError(f"Přihlášení selhalo: HTTP {t.status_code}")
        raise TraktError("Vypršel čas na zadání kódu.")

    def _save_token(self, token: dict[str, Any]) -> None:
        token["expires_at"] = int(token.get("created_at", time.time())) + int(token.get("expires_in", 0))
        self.store.kv_set(TOKEN_KEY, token)

    def _access_token(self) -> str:
        token = self.store.kv_get(TOKEN_KEY)
        if not token:
            raise TraktError("Trakt není přihlášený. Spusť: python -m scrobbler trakt-auth")
        if token.get("expires_at", 0) - time.time() < 24 * 3600:
            r = self.client.post(
                "/oauth/token",
                json={
                    "refresh_token": token["refresh_token"],
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
                    "grant_type": "refresh_token",
                },
            )
            if r.status_code != 200:
                raise TraktError(f"Obnova tokenu selhala: HTTP {r.status_code}")
            token = r.json()
            self._save_token(token)
        return token["access_token"]

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(4):
            r = self.client.post(path, json=body, headers={"Authorization": f"Bearer {self._access_token()}"})
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", "2"))
                time.sleep(wait + attempt)
                continue
            if r.status_code >= 400:
                raise TraktError(f"{path}: HTTP {r.status_code} {r.text[:300]}")
            return r.json() if r.content else {}
        raise TraktError(f"{path}: opakovaně 429")

    # ---------- zápis ----------
    @staticmethod
    def build_history_body(events: list[dict[str, Any]]) -> dict[str, Any]:
        """Z řádků tabulky events postaví tělo pro POST /sync/history."""
        movies: list[dict[str, Any]] = []
        shows: dict[int, dict[int, list[dict[str, Any]]]] = {}
        for e in events:
            watched_at = e["watched_at"]
            if e["kind"] == "movie":
                movies.append({"watched_at": watched_at, "ids": {"tmdb": int(e["tmdb_id"])}})
            else:
                show_id = int(e["tmdb_show_id"])
                shows.setdefault(show_id, {}).setdefault(int(e["season"]), []).append(
                    {"number": int(e["episode"]), "watched_at": watched_at}
                )
        body: dict[str, Any] = {}
        if movies:
            body["movies"] = movies
        if shows:
            body["shows"] = [
                {"ids": {"tmdb": sid}, "seasons": [{"number": s, "episodes": eps} for s, eps in seasons.items()]}
                for sid, seasons in shows.items()
            ]
        return body

    def add_history(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        body = self.build_history_body(events)
        if not body:
            return {}
        return self._post("/sync/history", body)

    def whoami(self) -> Optional[str]:
        r = self.client.get("/users/settings", headers={"Authorization": f"Bearer {self._access_token()}"})
        if r.status_code != 200:
            return None
        return r.json().get("user", {}).get("username")
