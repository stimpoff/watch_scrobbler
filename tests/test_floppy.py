"""Zápis do Floppy proti falešnému serveru (httpx.MockTransport). Spuštění: pytest tests/"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from scrobbler import floppy as floppy_mod
from scrobbler.config import load_config
from scrobbler.floppy import build_scrobble
from scrobbler.models import WatchItem
from scrobbler.pipeline import Pipeline
from scrobbler.store import Store


class FakeFloppy:
    """Zaznamená požadavky a odpoví podle pravidel testu."""

    def __init__(self):
        self.requests: list[dict] = []
        self.reject_tmdb: set[str] = set()
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer flp_test"
        if self.down:
            return httpx.Response(502, text="bad gateway")
        if request.url.path == "/api/v1/sync/connections/":
            return httpx.Response(200, json=[])
        body = json.loads(request.content)
        self.requests.append(body)
        if body["ids"]["tmdb"] in self.reject_tmdb:
            return httpx.Response(404, json={"detail": "Media not found."})
        return httpx.Response(200, json={"detail": "accepted"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCROBBLER_DATA", str(tmp_path))
    monkeypatch.setenv("FLOPPY_URL", "http://floppy.local:8000/")
    monkeypatch.setenv("FLOPPY_TOKEN", "flp_test")
    for k in ("TRAKT_CLIENT_ID", "TRAKT_CLIENT_SECRET", "DRY_RUN"):
        monkeypatch.delenv(k, raising=False)
    fake = FakeFloppy()
    real_client = httpx.Client

    def client(**kw):
        kw.pop("verify", None)
        return real_client(transport=httpx.MockTransport(fake.handler), **kw)

    shim = type("httpx_shim", (), {"Client": staticmethod(client), "HTTPError": httpx.HTTPError,
                                     "Response": httpx.Response})
    monkeypatch.setattr(floppy_mod, "httpx", shim)
    monkeypatch.setattr(floppy_mod.time, "sleep", lambda s: None)
    cfg = load_config()
    store = Store(cfg.db_path)
    yield cfg, store, Pipeline(cfg, store), fake
    store.close()


def add(store, n, kind="movie", service="netflix", **ids):
    item = WatchItem(service=service, service_item_id=str(n), kind=kind, title=f"Titul {n}",
                     show_title="Seriál" if kind == "episode" else None,
                     season=1 if kind == "episode" else None, episode=n if kind == "episode" else None,
                     watched_at=datetime(2026, 12, 1, 20, n, tzinfo=timezone.utc), progress=100)
    eid, _ = store.upsert_event(item, "matched")
    store.set_event(eid, **ids)
    return eid


def test_body_movie_and_episode():
    movie = {"id": 1, "kind": "movie", "tmdb_id": 603, "imdb_id": "tt0133093", "title": "Matrix",
             "watched_at": "2026-12-01T21:30:00+01:00"}
    b = build_scrobble(movie)
    assert b["action"] == "stop" and b["media_type"] == "movie" and b["completed"] is True
    assert b["ids"] == {"tmdb": "603", "imdb": "tt0133093"}
    assert b["played_at"] == "2026-12-01T20:30:00Z"
    assert b["manual"] is False
    assert b["client_event_id"] == build_scrobble(movie)["client_event_id"]
    assert build_scrobble(movie, "mark")["manual"] is True

    ep = {"id": 2, "kind": "episode", "tmdb_show_id": 1396, "season": 1, "episode": 2, "title": "Pilot",
          "show_title": "Breaking Bad", "watched_at": "2026-12-01T20:00:00"}
    b = build_scrobble(ep)
    assert b["media_type"] == "episode" and b["ids"] == {"tmdb": "1396"}
    assert (b["season_number"], b["episode_number"], b["coordinate_source"]) == (1, 2, "tmdb")
    assert b["series_title"] == "Breaking Bad"
    # oprava párování = jiné tělo = jiný klíč (Floppy by jinak vrátil 409)
    assert build_scrobble({**ep, "episode": 3})["client_event_id"] != b["client_event_id"]


def test_push_only_floppy(env):
    cfg, store, pipe, fake = env
    assert pipe.targets() == ["floppy"]
    a = add(store, 1, tmdb_id=603)
    b = add(store, 2, kind="episode", tmdb_show_id=1396)
    c = add(store, 3, tmdb_id=999)
    fake.reject_tmdb.add("999")
    res = pipe.push_matched()
    assert res["floppy"] == 2 and res["floppy_rejected"] == 1 and res["synced"] == 3
    assert "error" not in res
    assert store.event(a)["floppy_status"] == "ok" and store.event(a)["status"] == "synced"
    assert store.event(c)["floppy_status"] == "rejected"
    assert "404" in store.event(c)["floppy_note"]
    assert len(fake.requests) == 3
    assert pipe.push_matched() == {"synced": 0}
    assert len(fake.requests) == 3


def test_floppy_down_retries_later(env):
    cfg, store, pipe, fake = env
    a = add(store, 1, tmdb_id=603)
    fake.down = True
    res = pipe.push_matched()
    assert "Floppy" in res["error"] and res["synced"] == 0
    assert store.event(a)["status"] == "matched" and store.event(a)["floppy_status"] is None
    fake.down = False
    assert pipe.push_matched()["synced"] == 1


def test_skip_services_and_backfill(env):
    cfg, store, pipe, fake = env
    cfg.floppy["skip_services"] = ["plex"]
    p = add(store, 1, service="plex", tmdb_id=1)
    pipe.push_matched()
    assert store.event(p)["floppy_status"] == "skipped" and fake.requests == []
    # zhlédnutí zapsané dřív jen do Traktu
    old = add(store, 2, tmdb_id=2)
    store.set_event(old, status="synced", trakt_synced_at="2026-11-01T00:00:00")
    assert pipe.floppy_backlog() == 1
    res = pipe.floppy_backfill()
    assert res["ok"] == 1 and pipe.floppy_backlog() == 0


def test_with_trakt_both_targets(env, monkeypatch):
    cfg, store, pipe, fake = env
    cfg.trakt_client_id, cfg.trakt_client_secret = "id", "secret"
    sent = []

    class FakeTrakt:
        def add_history(self, batch):
            sent.extend(batch)

        def close(self):
            pass

    monkeypatch.setattr(pipe, "trakt", lambda: FakeTrakt())
    a = add(store, 1, tmdb_id=603)
    fake.down = True
    res = pipe.push_matched()
    assert res["trakt"] == 1 and res["synced"] == 0
    assert store.event(a)["trakt_synced_at"] and store.event(a)["status"] == "matched"
    fake.down = False
    res = pipe.push_matched()
    assert res.get("trakt", 0) == 0 and res["floppy"] == 1 and res["synced"] == 1
    assert len(sent) == 1  # Trakt nedostal nic dvakrát


def test_check(env):
    cfg, store, pipe, fake = env
    client = pipe.floppy()
    assert client.check() == (True, "spojení i token fungují")
    client.close()


def test_web_pages(env):
    from fastapi.testclient import TestClient

    from scrobbler.server import create_app
    cfg, store, pipe, fake = env
    add(store, 1, tmdb_id=999)
    fake.reject_tmdb.add("999")
    with TestClient(create_app(start_scheduler=False)) as client:
        assert client.post("/floppy/push", follow_redirects=False).status_code == 303
        for url in ("/", "/floppy", "/events", "/events/1", "/runs", "/settings", "/review", "/api/status"):
            r = client.get(url)
            assert r.status_code == 200, url
        assert "Odmítnuté Floppy" in client.get("/floppy").text
        r = client.post("/floppy/settings", data={"enabled": "on", "mode": "mark", "skip_plex": "on",
                                                  "verify_ssl": "on"}, follow_redirects=False)
        assert r.status_code == 303
        saved = (cfg.data_dir / "config.yaml").read_text()
        assert "mode: mark" in saved and "plex" in saved
        r = client.post("/floppy/check", follow_redirects=False)
        assert "fungují" in r.headers["location"] or "fungu" in r.headers["location"]
