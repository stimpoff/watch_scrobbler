"""Příkazová řádka.

  python -m scrobbler serve [--host 0.0.0.0] [--port 8765]   web + plánovač + webhook
  python -m scrobbler login <služba>                          ruční přihlášení (viditelný prohlížeč)
  python -m scrobbler sync [<služba>|all]                     jednorázová synchronizace
  python -m scrobbler discover <služba>                       uloží zachycená JSON data pro ladění
  python -m scrobbler trakt-auth                              přihlášení do Traktu kódem
  python -m scrobbler floppy-check                            ověří FLOPPY_URL a FLOPPY_TOKEN
  python -m scrobbler floppy-backfill [--days N]              pošle do Floppy starší zhlédnutí z Traktu
  python -m scrobbler review                                  vypíše frontu ke kontrole
  python -m scrobbler status                                  souhrn stavu
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from .config import load_config
from .pipeline import ADAPTERS, Pipeline, adapter_class
from .store import Store


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="scrobbler", description="watch_scrobbler")
    p.add_argument("--config", help="cesta ke config.yaml (výchozí $SCROBBLER_DATA/config.yaml)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8765)
    s = sub.add_parser("login")
    s.add_argument("service", choices=list(ADAPTERS))
    s = sub.add_parser("sync")
    s.add_argument("service", nargs="?", default="all")
    s = sub.add_parser("discover")
    s.add_argument("service", choices=list(ADAPTERS))
    sub.add_parser("trakt-auth")
    sub.add_parser("floppy-check")
    s = sub.add_parser("floppy-backfill")
    s.add_argument("--days", type=int, default=None, help="jen za posledních N dní")
    sub.add_parser("review")
    sub.add_parser("status")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "serve":
        import uvicorn
        from .server import create_app
        uvicorn.run(create_app(args.config), host=args.host, port=args.port, log_level="info")
        return 0

    cfg = load_config(args.config)

    if args.cmd == "login":
        from .browser import interactive_login
        cls = adapter_class(args.service)
        if cls is None or not cls.login_url:
            print(f"{args.service}: přihlášení přes prohlížeč není potřeba nebo adaptér chybí.")
            return 1
        asyncio.run(interactive_login(cfg.state_dir, args.service, cls.login_url))
        return 0

    store = Store(cfg.db_path)
    pipe = Pipeline(cfg, store)
    try:
        if args.cmd == "sync":
            async def run():
                try:
                    if args.service == "all":
                        return await pipe.sync_all("CLI")
                    return [await pipe.sync_service(args.service, "CLI")]
                finally:
                    await pipe.close()
            for r in asyncio.run(run()):
                print(json.dumps(r, ensure_ascii=False))
            return 0
        if args.cmd == "discover":
            async def disc():
                try:
                    return await pipe.discover(args.service)
                finally:
                    await pipe.close()
            n = asyncio.run(disc())
            print(f"Uloženo {n} souborů do {cfg.discovery_dir / args.service}")
            return 0
        if args.cmd == "trakt-auth":
            trakt = pipe.trakt()
            if trakt is None:
                print("Chybí TRAKT_CLIENT_ID / TRAKT_CLIENT_SECRET")
                return 1
            trakt.device_auth()
            user = trakt.whoami()
            if user:
                store.kv_set("trakt_username", user)
                print(f"Přihlášen jako {user}")
            return 0
        if args.cmd == "floppy-check":
            client = pipe.floppy()
            if client is None:
                print("Chybí FLOPPY_URL / FLOPPY_TOKEN")
                return 1
            try:
                ok, msg = client.check()
            finally:
                client.close()
            print(("OK: " if ok else "Chyba: ") + msg)
            return 0 if ok else 1
        if args.cmd == "floppy-backfill":
            res = pipe.floppy_backfill(args.days)
            print(json.dumps(res, ensure_ascii=False))
            return 1 if res.get("error") else 0
        if args.cmd == "review":
            for e in store.events("review"):
                what = (f"{e['show_title']} S{e['season']}E{e['episode']}" if e["kind"] == "episode"
                        else f"{e['title']} ({e['year']})")
                print(f"#{e['id']:<5} {e['service']:<10} {what}  {e['note'] or ''}")
            return 0
        if args.cmd == "status":
            print(json.dumps({"stats": store.stats(), "trakt": pipe.trakt_status(),
                              "floppy": pipe.floppy_status(), "targets": pipe.targets(),
                              "services": {n: pipe.service_state(n) for n in ADAPTERS}},
                             ensure_ascii=False, indent=2, default=str))
            return 0
    finally:
        store.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
