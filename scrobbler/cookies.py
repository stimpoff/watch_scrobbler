"""Import cookies exportovaných z běžného prohlížeče do přihlášení služby.

Přijímá tři formáty:
- cookies.txt (Netscape), jak ho uloží rozšíření „Get cookies.txt LOCALLY“ apod.,
- JSON pole cookies z rozšíření Cookie-Editor / EditThisCookie,
- Playwright storage state ({"cookies": [...], "origins": [...]}).

Výsledkem je Playwright storage state v data/state/<služba>.json, stejný soubor,
jaký vytváří `python -m scrobbler login <služba>`.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Iterable

# Domény, jejichž cookies služba potřebuje (bez tečky na začátku, porovnává se i se subdoménami).
SERVICE_DOMAINS: dict[str, tuple[str, ...]] = {
    "netflix": ("netflix.com",),
    "hbomax": ("hbomax.com", "max.com", "discomax.com", "wbd.com"),
    "appletv": ("apple.com",),
}

SAMESITE = {
    "strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None",
}


class CookieImportError(ValueError):
    pass


def _bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().upper() in ("TRUE", "1", "YES")
    return bool(value)


def _normalize(c: dict[str, Any]) -> dict[str, Any]:
    """Jedna cookie do tvaru, který přijme Playwright (Chromium)."""
    name = str(c.get("name", ""))
    domain = str(c.get("domain", "")).strip()
    if not name or not domain:
        raise CookieImportError("cookie bez jména nebo domény")
    if c.get("hostOnly") is True:
        domain = domain.lstrip(".")
    expires = c.get("expires", c.get("expirationDate", c.get("expiry")))
    if c.get("session") is True or expires in (None, "", 0):
        expires = -1
    try:
        expires = float(expires)
    except (TypeError, ValueError):
        expires = -1
    if expires > 1e11:          # některé nástroje ukládají milisekundy
        expires /= 1000
    secure = _bool(c.get("secure", False))
    same_site = SAMESITE.get(str(c.get("sameSite") or "").lower(), "Lax")
    if same_site == "None" and not secure:
        same_site = "Lax"       # Chromium jinak cookie odmítne
    return {
        "name": name,
        "value": str(c.get("value", "")),
        "domain": domain,
        "path": str(c.get("path") or "/"),
        "expires": expires if expires > 0 else -1,
        "httpOnly": _bool(c.get("httpOnly", False)),
        "secure": secure,
        "sameSite": same_site,
    }


def parse_netscape(text: str) -> list[dict[str, Any]]:
    out = []
    for raw in text.splitlines():
        line = raw.strip("\r\n")
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only = True
            line = line[len("#HttpOnly_"):]
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            parts = line.split()   # některé nástroje místo tabulátorů dají mezery
        if len(parts) < 7:
            continue
        domain, include_sub, path, secure, expires, name = parts[:6]
        value = "\t".join(parts[6:]) if "\t" in line else " ".join(parts[6:])
        if _bool(include_sub) and not domain.startswith("."):
            domain = "." + domain
        out.append(_normalize({
            "domain": domain, "path": path, "secure": secure, "expires": expires,
            "name": name, "value": value, "httpOnly": http_only,
        }))
    return out


def parse_cookies(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Vrátí (cookies, origins). Formát pozná sám."""
    text = text.lstrip("﻿").strip()
    if not text:
        raise CookieImportError("soubor je prázdný")
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CookieImportError(f"neplatný JSON: {exc}") from exc
        origins: list[dict[str, Any]] = []
        if isinstance(data, dict):
            origins = data.get("origins") or []
            data = data.get("cookies")
        if not isinstance(data, list):
            raise CookieImportError("JSON neobsahuje seznam cookies")
        return [_normalize(c) for c in data if isinstance(c, dict)], origins
    cookies = parse_netscape(text)
    if not cookies:
        raise CookieImportError("nenašel jsem žádné cookies (čekám cookies.txt nebo JSON)")
    return cookies, []


def domain_matches(domain: str, wanted: Iterable[str]) -> bool:
    d = domain.lstrip(".").lower()
    return any(d == w or d.endswith("." + w) for w in wanted)


def filter_for_service(service: str, cookies: list[dict[str, Any]],
                       origins: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    wanted = SERVICE_DOMAINS.get(service)
    if not wanted:
        return cookies, origins
    from urllib.parse import urlparse
    keep_c = [c for c in cookies if domain_matches(c["domain"], wanted)]
    keep_o = [o for o in origins if domain_matches(urlparse(o.get("origin", "")).hostname or "", wanted)]
    return keep_c, keep_o


def import_cookies(state_dir: Path, service: str, text: str) -> dict[str, Any]:
    """Uloží cookies jako přihlášení služby. Původní soubor zůstane jako .bak."""
    cookies, origins = parse_cookies(text)
    total = len(cookies)
    cookies, origins = filter_for_service(service, cookies, origins)
    if not cookies:
        domains = ", ".join(SERVICE_DOMAINS.get(service, ()))
        raise CookieImportError(
            f"v souboru ({total} cookies) nejsou žádné cookies pro {domains}; "
            "exportuj je na stránce služby, když jsi přihlášený")
    now = time.time()
    expired = [c for c in cookies if 0 < c["expires"] < now]
    cookies = [c for c in cookies if not 0 < c["expires"] < now]
    if not cookies:
        raise CookieImportError("všechny cookies už vypršely, přihlas se v prohlížeči znovu a exportuj je")
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / f"{service}.json"
    if path.exists():
        shutil.copy2(path, path.with_suffix(".json.bak"))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"cookies": cookies, "origins": origins}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)
    return {"path": str(path), "cookies": len(cookies), "ignored": total - len(cookies) - len(expired),
            "expired": len(expired), "origins": len(origins)}
