"""Přihlášení přes webové rozhraní: Chromium běží na serveru, stránka ho ovládá na dálku.

Rozhraní každou chvíli stáhne snímek obrazovky a posílá zpět kliknutí, psaní a klávesy.
Po kliknutí na „Uložit přihlášení“ se stav (cookies + localStorage) zapíše do
data/state/<služba>.json. Najednou běží nejvýš jedno okno; po 15 minutách nečinnosti se zavře.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

from .browser import USER_AGENT

log = logging.getLogger(__name__)

VIEWPORT = {"width": 1280, "height": 800}
IDLE_TIMEOUT = 15 * 60
# Klávesy, které rozhraní posílá jako „stisk“ (ostatní znaky se píšou jako text).
KEYS = {"Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowLeft", "ArrowRight",
        "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown", "Space"}


class RemoteLogin:
    def __init__(self) -> None:
        self.service: Optional[str] = None
        self.state_path: Optional[Path] = None
        self.started_at = 0.0
        self.last_used = 0.0
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._lock = asyncio.Lock()
        self._watchdog: Optional[asyncio.Task[Any]] = None

    @property
    def active(self) -> bool:
        return self._page is not None

    def info(self) -> dict[str, Any]:
        url = ""
        if self._page is not None:
            try:
                url = self._page.url
            except Exception:
                pass
        return {"active": self.active, "service": self.service, "url": url,
                "started_at": self.started_at, "idle_s": round(time.time() - self.last_used) if self.active else 0}

    async def start(self, service: str, url: str, state_path: Path) -> None:
        from playwright.async_api import async_playwright
        async with self._lock:
            await self._close()
            self._pw = await async_playwright().start()
            launch: dict[str, Any] = {"headless": True, "args": ["--disable-blink-features=AutomationControlled"]}
            if os.environ.get("SCROBBLER_CHROMIUM"):           # jen pro vývoj mimo Docker
                launch["executable_path"] = os.environ["SCROBBLER_CHROMIUM"]
            self._browser = await self._pw.chromium.launch(**launch)
            self._context = await self._browser.new_context(
                storage_state=str(state_path) if state_path.exists() else None,
                user_agent=USER_AGENT, locale="cs-CZ", timezone_id="Europe/Prague",
                viewport=VIEWPORT,
            )
            self._page = await self._context.new_page()
            # vyskakovací okna (např. přihlášení Apple) otevře ve stejné záložce
            self._context.on("page", self._adopt_page)
            self.service, self.state_path = service, state_path
            self.started_at = self.last_used = time.time()
        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        except Exception as exc:
            log.warning("Vzdálené přihlášení: stránka %s se nenačetla: %s", url, exc)
        if self._watchdog is None or self._watchdog.done():
            self._watchdog = asyncio.create_task(self._idle_watch())

    def _adopt_page(self, page: Any) -> None:
        self._page = page

    async def _idle_watch(self) -> None:
        while self.active:
            await asyncio.sleep(30)
            if self.active and time.time() - self.last_used > IDLE_TIMEOUT:
                log.info("Vzdálené přihlášení %s zavřeno po nečinnosti", self.service)
                await self.close()

    def _need(self) -> Any:
        if self._page is None:
            raise RuntimeError("okno prohlížeče neběží")
        self.last_used = time.time()
        return self._page

    async def screenshot(self) -> bytes:
        page = self._need()
        if page.is_closed():
            pages = self._context.pages
            if not pages:
                raise RuntimeError("okno prohlížeče bylo zavřeno")
            self._page = page = pages[-1]
        return await page.screenshot(type="jpeg", quality=70)

    async def click(self, x: float, y: float) -> None:
        page = self._need()
        await page.mouse.click(max(0, min(x, VIEWPORT["width"])), max(0, min(y, VIEWPORT["height"])))

    async def scroll(self, dy: float) -> None:
        page = self._need()
        await page.mouse.wheel(0, max(-3000, min(dy, 3000)))

    async def type(self, text: str) -> None:
        page = self._need()
        await page.keyboard.type(text[:500])

    async def key(self, key: str) -> None:
        page = self._need()
        if key not in KEYS:
            raise ValueError(f"neznámá klávesa {key}")
        await page.keyboard.press(" " if key == "Space" else key)

    async def goto(self, url: str) -> None:
        page = self._need()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)

    async def back(self) -> None:
        await self._need().go_back()

    async def save(self) -> Path:
        self._need()
        assert self.state_path is not None
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        await self._context.storage_state(path=str(self.state_path))
        return self.state_path

    async def close(self) -> None:
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        for obj in (self._context, self._browser):
            if obj is not None:
                try:
                    await obj.close()
                except Exception:
                    pass
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._pw = self._browser = self._context = self._page = None
        self.service = self.state_path = None
