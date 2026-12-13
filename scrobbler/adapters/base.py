"""Rozhraní adaptéru služby."""
from __future__ import annotations

import abc
import logging
from typing import TYPE_CHECKING, ClassVar, Optional

from ..models import WatchItem

if TYPE_CHECKING:
    from ..browser import Browser
    from ..config import Config
    from ..store import Store


class AdapterError(RuntimeError):
    pass


class LoginRequired(AdapterError):
    """Uložené přihlášení vypršelo, je potřeba znovu spustit `login <služba>`."""


class Adapter(abc.ABC):
    name: ClassVar[str]
    login_url: ClassVar[Optional[str]] = None   # None = nepotřebuje prohlížeč
    uses_browser: ClassVar[bool] = True

    def __init__(self, cfg: "Config", store: "Store", browser: Optional["Browser"] = None):
        self.cfg = cfg
        self.store = store
        self.browser = browser
        self.log = logging.getLogger(f"adapter.{self.name}")

    @abc.abstractmethod
    async def fetch(self) -> list[WatchItem]:
        """Vrátí zhlédnutí, která služba aktuálně ukazuje (i ta už dřív zpracovaná,
        o duplicity se postará úložiště)."""

    async def discover(self) -> int:
        """Uloží všechna zachycená JSON data stránky do data/discovery/<služba>/.
        Slouží k ladění parseru, když služba změní API."""
        raise NotImplementedError

    def opt(self, key: str, default=None):
        return self.cfg.service_opt(self.name, key, default)
