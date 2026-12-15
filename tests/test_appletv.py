"""Parser řady Up Next z tv.apple.com na umělých datech (skutečný tvar odpovědí je k ověření
přes `discover appletv`). Spuštění: pytest tests/"""
from __future__ import annotations

from scrobbler.adapters.appletv import extract, find_up_next_items
from scrobbler.heuristics import diff_continue_watching

EP = {"type": "Episode", "id": "umc.cmc.ep1", "title": "Pilot", "showTitle": "Severance",
      "showId": "umc.cmc.sev", "seasonNumber": 1, "episodeNumber": 1}
MOVIE = {"type": "Movie", "id": "umc.cmc.mov", "title": "Greyhound", "releaseDate": 1594339200000}


def page(items, shelf_id="uts.col.UpNext", title="Pokračovat ve sledování"):
    return {"data": {"canvas": {"shelves": [
        {"id": "uts.col.Trending", "title": "Populární", "items": [{"type": "Movie", "id": "x", "title": "Jiný"}]},
        {"id": shelf_id, "title": title, "items": items},
    ]}}}


def test_only_up_next_shelf():
    found, items = find_up_next_items([page([{"content": EP}])])
    assert found and len(items) == 1


def test_episode_and_movie_tiles():
    tiles = {t.key: t for t in extract([page([
        {"content": EP, "playbackProgress": 0.42},
        {"content": MOVIE, "bookmarkInSeconds": 3000, "duration": 5460},
    ])])}
    ep = tiles["show:umc.cmc.sev"]
    assert (ep.kind, ep.title, ep.episode_title, ep.season, ep.episode) == ("episode", "Severance", "Pilot", 1, 1)
    assert ep.progress == 42.0
    mv = tiles["movie:umc.cmc.mov"]
    assert (mv.kind, mv.title, mv.year) == ("movie", "Greyhound", 2020)
    assert 54 < mv.progress < 56


def test_next_episode_marks_previous_watched():
    before = extract([page([{"content": EP, "playbackProgress": 0.95}])])
    prev = {t.key: {"data": t.to_dict(), "progress": t.progress} for t in before}
    nxt = dict(EP, id="umc.cmc.ep2", title="Half Loop", episodeNumber=2)
    now = extract([page([{"content": nxt}])])
    done = diff_continue_watching("appletv", prev, now, 90)
    assert [(d.show_title, d.season, d.episode) for d in done] == [("Severance", 1, 1)]


def test_no_shelf():
    found, items = find_up_next_items([{"shelves": [{"id": "uts.col.Trending", "items": []}]}])
    assert not found and not items
