"""Import cookies z běžného prohlížeče (cookies.txt, JSON z rozšíření, Playwright state)."""
from __future__ import annotations

import json
import time

import pytest

from scrobbler.cookies import CookieImportError, import_cookies, parse_cookies

FUTURE = int(time.time()) + 86400 * 300

NETSCAPE = f"""# Netscape HTTP Cookie File
# http://curl.haxx.se/rfc/cookie_spec.html
.netflix.com\tTRUE\t/\tTRUE\t{FUTURE}\tNetflixId\tv%3D3%26ct%3Dabc
#HttpOnly_.netflix.com\tTRUE\t/\tTRUE\t{FUTURE}\tSecureNetflixId\tv%3D3%26mac%3Dxyz
www.netflix.com\tFALSE\t/\tFALSE\t0\tnfvdid\tsession-value
.netflix.com\tTRUE\t/\tFALSE\t1000\told\texpired
.google.com\tTRUE\t/\tTRUE\t{FUTURE}\tSID\tnot-for-us
"""

EDITOR_JSON = [
    {"domain": ".hbomax.com", "hostOnly": False, "httpOnly": True, "name": "st", "path": "/",
     "sameSite": "no_restriction", "secure": True, "session": False, "expirationDate": FUTURE + 0.5,
     "value": "token"},
    {"domain": "play.hbomax.com", "hostOnly": True, "httpOnly": False, "name": "prof", "path": "/",
     "sameSite": "unspecified", "secure": False, "session": True, "value": "p1"},
    {"domain": ".max.com", "hostOnly": False, "name": "legacy", "path": "/", "sameSite": "no_restriction",
     "secure": False, "expirationDate": FUTURE, "value": "x"},
    {"domain": ".example.org", "name": "other", "value": "y", "path": "/"},
]


def test_netscape_parsed_and_filtered(tmp_path):
    res = import_cookies(tmp_path, "netflix", NETSCAPE)
    assert res == {"path": str(tmp_path / "netflix.json"), "cookies": 3, "ignored": 1, "expired": 1, "origins": 0}
    state = json.loads((tmp_path / "netflix.json").read_text())
    by_name = {c["name"]: c for c in state["cookies"]}
    assert set(by_name) == {"NetflixId", "SecureNetflixId", "nfvdid"}
    assert by_name["SecureNetflixId"]["httpOnly"] is True
    assert by_name["NetflixId"]["httpOnly"] is False
    assert by_name["NetflixId"]["domain"] == ".netflix.com"
    assert by_name["nfvdid"]["domain"] == "www.netflix.com"
    assert by_name["nfvdid"]["expires"] == -1
    assert by_name["NetflixId"]["expires"] == FUTURE
    assert state["origins"] == []


def test_cookie_editor_json(tmp_path):
    import_cookies(tmp_path, "hbomax", json.dumps(EDITOR_JSON))
    cookies = {c["name"]: c for c in json.loads((tmp_path / "hbomax.json").read_text())["cookies"]}
    assert set(cookies) == {"st", "prof", "legacy"}
    assert cookies["st"]["sameSite"] == "None" and cookies["st"]["secure"] is True
    assert cookies["prof"]["domain"] == "play.hbomax.com" and cookies["prof"]["expires"] == -1
    assert cookies["prof"]["sameSite"] == "Lax"
    assert cookies["legacy"]["sameSite"] == "Lax"      # None bez secure by Chromium odmítl


def test_playwright_state_keeps_origins_and_backup(tmp_path):
    (tmp_path / "appletv.json").write_text('{"cookies": [], "origins": []}')
    state = {"cookies": [{"name": "myacinfo", "value": "a", "domain": ".apple.com", "path": "/",
                          "expires": FUTURE, "httpOnly": True, "secure": True, "sameSite": "Lax"}],
             "origins": [{"origin": "https://tv.apple.com", "localStorage": [{"name": "k", "value": "v"}]},
                         {"origin": "https://evil.example", "localStorage": []}]}
    res = import_cookies(tmp_path, "appletv", json.dumps(state))
    assert res["cookies"] == 1 and res["origins"] == 1
    assert (tmp_path / "appletv.json.bak").exists()


def test_errors(tmp_path):
    with pytest.raises(CookieImportError, match="prázdný"):
        parse_cookies("  ")
    with pytest.raises(CookieImportError, match="žádné cookies"):
        parse_cookies("hello world")
    with pytest.raises(CookieImportError, match="netflix.com"):
        import_cookies(tmp_path, "netflix", json.dumps(EDITOR_JSON))
    assert not (tmp_path / "netflix.json").exists()


def test_upload_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from scrobbler.server import create_app
    monkeypatch.setenv("SCROBBLER_DATA", str(tmp_path))
    monkeypatch.delenv("UI_PASSWORD", raising=False)
    with TestClient(create_app(start_scheduler=False)) as client:
        r = client.post("/services/netflix/cookies", files={"file": ("cookies.txt", NETSCAPE, "text/plain")},
                        follow_redirects=False)
        from urllib.parse import unquote
        assert r.status_code == 303 and "uloženo 3 cookies" in unquote(r.headers["location"])
        assert (tmp_path / "state" / "netflix.json").exists()
        r = client.post("/services/netflix/cookies", data={"text": "nesmysl"}, follow_redirects=False)
        assert "nepodařilo" in unquote(r.headers["location"])
        assert client.post("/services/plex/cookies", data={"text": "x"}).status_code == 404
        page = client.get("/services").text
        assert "Nahrát cookies" in page and "z cookies" in page
        assert "neběží" in client.get("/login").text
        assert client.get("/login/screen.jpg").status_code == 409
