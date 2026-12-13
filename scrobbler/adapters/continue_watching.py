"""Společný základ pro služby, které nemají historii, jen „Pokračovat ve sledování“.

Při každém běhu se stránka projde, z odpovědí se vytáhnou dlaždice rozkoukaných
položek, porovnají se s minulým snímkem a z rozdílu se odvodí dokoukané položky.
"""
from __future__ import annotations

import abc
import re
from typing import Any, ClassVar, Optional

from ..browser import Capture, Captured, settle
from ..heuristics import Tile, diff_continue_watching
from ..models import WatchItem
from .base import Adapter, LoginRequired


class ContinueWatchingAdapter(Adapter):
    home_url: ClassVar[str]
    pages: ClassVar[list[str]] = []          # další stránky k projití (relativní cesty)
    capture_filter: ClassVar[Optional[str]] = None
    login_markers: ClassVar[tuple[str, ...]] = ("login", "prihlaseni", "sign-in", "signin")

    @abc.abstractmethod
    def extract_tiles(self, captured: list[Captured]) -> list[Tile]:
        """Z odchycených JSON odpovědí vrátí dlaždice z řady rozkoukaných."""

    async def _crawl(self, cap: Capture) -> None:
        assert self.browser is not None
        async with self.browser.page(self.name, cap) as page:
            await page.goto(self.home_url, wait_until="domcontentloaded")
            await settle(page)
            if any(m in page.url.lower() for m in self.login_markers):
                raise LoginRequired(f"{self.name}: přihlášení vypršelo")
            for path in self.opt("extra_paths", self.pages):
                try:
                    await page.goto(self.home_url.rstrip("/") + path, wait_until="domcontentloaded")
                    await settle(page, 3)
                except Exception as exc:
                    self.log.debug("%s %s: %s", self.name, path, exc)

    async def fetch(self) -> list[WatchItem]:
        flt = re.compile(self.capture_filter, re.I) if self.capture_filter else None
        cap = Capture(url_filter=flt)
        await self._crawl(cap)
        tiles = self.extract_tiles(cap.items)
        # deduplikace dlaždic (stejná řada se často načte víckrát)
        uniq: dict[str, Tile] = {}
        for t in tiles:
            if t.key not in uniq or (t.progress or -1) > (uniq[t.key].progress or -1):
                uniq[t.key] = t
        tiles = list(uniq.values())

        if not tiles and cap.items:
            self.log.warning(
                "%s: v %d odpovědích nebyla nalezena řada rozkoukaných. Pokud ji na webu vidíte, "
                "spusťte `discover %s` a upravte parser.", self.name, len(cap.items), self.name)
            return []   # snímek neměníme, ať se nic falešně „nedokouká“

        previous = self.store.snapshot_items(self.name)
        done = diff_continue_watching(
            self.name, previous, tiles, self.cfg.watched_threshold,
            float(self.opt("disappear_threshold", 60)),
        )
        current_keys = {t.key for t in tiles}
        for key in previous:
            if key not in current_keys:
                self.store.snapshot_delete(self.name, key)
        for t in tiles:
            self.store.snapshot_put(self.name, t.key, t.to_dict(), t.progress)
        self.log.info("%s: %d rozkoukaných, %d nově dokoukaných", self.name, len(tiles), len(done))
        return done

    async def discover(self) -> int:
        cap = Capture()
        await self._crawl(cap)
        return cap.dump(self.cfg.discovery_dir / self.name)


def first_str(d: dict[str, Any], *keys: str) -> Optional[str]:
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None
