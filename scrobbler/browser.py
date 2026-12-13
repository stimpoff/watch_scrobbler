"""Playwright: přihlášení uložené jako storage state a zachytávání JSON odpovědí stránky.

Přihlašuje se jednou ručně příkazem `login <služba>` na počítači s obrazovkou.
Uložený stav (cookies + localStorage) se pak používá v kontejneru bez okna
a po každém běhu se znovu uloží, aby se tokeny průběžně obnovovaly.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Optional

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class Captured:
    url: str
    kind: str          # "http" nebo "ws"
    data: Any


@dataclass
class Capture:
    """Sbírá JSON z HTTP odpovědí a websocket rámců, které stránka sama dostane."""
    url_filter: Optional[re.Pattern[str]] = None
    items: list[Captured] = field(default_factory=list)

    def add(self, url: str, kind: str, text: str) -> None:
        if self.url_filter and not self.url_filter.search(url):
            return
        text = text.strip()
        if not text or text[0] not in "[{":
            return
        try:
            self.items.append(Captured(url, kind, json.loads(text)))
        except json.JSONDecodeError:
            pass

    def dump(self, directory: Path) -> int:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for i, c in enumerate(self.items):
            safe = re.sub(r"[^A-Za-z0-9]+", "_", c.url)[-80:]
            (directory / f"{stamp}_{i:03d}_{c.kind}_{safe}.json").write_text(
                json.dumps({"url": c.url, "kind": c.kind, "data": c.data}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return len(self.items)


class Browser:
    def __init__(self, state_dir: Path, headless: bool = True):
        self.state_dir = state_dir
        self.headless = headless
        self._pw = None
        self._browser = None

    async def start(self) -> None:
        from playwright.async_api import async_playwright  # import až při použití
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=self.headless,
            args=["--disable-blink-features=AutomationControlled"],
        )

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()
        self._browser = self._pw = None

    def state_file(self, service: str) -> Path:
        return self.state_dir / f"{service}.json"

    def has_state(self, service: str) -> bool:
        return self.state_file(service).exists()

    @asynccontextmanager
    async def page(self, service: str, capture: Optional[Capture] = None) -> AsyncIterator[Any]:
        """Otevře stránku s uloženým přihlášením služby; na konci stav znovu uloží."""
        if not self._browser:
            await self.start()
        state = self.state_file(service)
        context = await self._browser.new_context(
            storage_state=str(state) if state.exists() else None,
            user_agent=USER_AGENT,
            locale="cs-CZ",
            timezone_id="Europe/Prague",
            viewport={"width": 1440, "height": 900},
        )
        page = await context.new_page()
        pending: set[asyncio.Task[Any]] = set()

        if capture is not None:
            async def on_response(resp: Any) -> None:
                try:
                    ctype = resp.headers.get("content-type", "")
                    is_api = resp.request.resource_type in ("xhr", "fetch") and "javascript" not in ctype
                    if "json" in ctype or is_api:
                        capture.add(resp.url, "http", await resp.text())
                except Exception:  # odpověď už nemusí být k dispozici
                    pass

            def on_response_sync(resp: Any) -> None:
                task = asyncio.ensure_future(on_response(resp))
                pending.add(task)
                task.add_done_callback(pending.discard)

            def on_ws(ws: Any) -> None:
                ws.on("framereceived", lambda payload: capture.add(
                    ws.url, "ws", payload if isinstance(payload, str) else payload.decode("utf-8", "ignore")))

            page.on("response", on_response_sync)
            page.on("websocket", on_ws)

        try:
            yield page
        finally:
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            try:
                await context.storage_state(path=str(state))
            except Exception as exc:
                log.warning("Nepodařilo se uložit stav přihlášení %s: %s", service, exc)
            await context.close()


async def settle(page: Any, seconds: float = 4.0) -> None:
    """Počká, až stránka dotáhne data (síť utichne), a projede ji dolů kvůli líně načítaným řadám."""
    try:
        await page.wait_for_load_state("networkidle", timeout=20_000)
    except Exception:
        pass
    for _ in range(6):
        await page.mouse.wheel(0, 1600)
        await asyncio.sleep(0.6)
    await asyncio.sleep(seconds)


async def interactive_login(state_dir: Path, service: str, url: str) -> Path:
    """Otevře viditelný prohlížeč, uživatel se přihlásí, stav se uloží."""
    from playwright.async_api import async_playwright
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / f"{service}.json"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False, args=["--disable-blink-features=AutomationControlled"])
        context = await browser.new_context(
            storage_state=str(path) if path.exists() else None,
            user_agent=USER_AGENT, locale="cs-CZ", timezone_id="Europe/Prague",
        )
        page = await context.new_page()
        await page.goto(url)
        print(f"\nPřihlas se v otevřeném okně do služby {service} (a vyber svůj profil).")
        await asyncio.get_running_loop().run_in_executor(
            None, input, "Až budeš přihlášený, stiskni zde Enter… ")
        await context.storage_state(path=str(path))
        await browser.close()
    print(f"Uloženo: {path}")
    return path
