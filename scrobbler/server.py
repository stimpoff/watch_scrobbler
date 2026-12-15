"""FastAPI server: webové rozhraní, webhook z Home Assistantu a plánovač.

Spuštění: `python -m scrobbler serve` (výchozí port 8765).
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import yaml
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import Config, EDITABLE_KEYS, load_config, save_config
from .cookies import SERVICE_DOMAINS, CookieImportError, import_cookies
from .models import WatchItem, utcnow
from .pipeline import ADAPTERS, SERVICE_LABELS, Pipeline, adapter_class
from .remote_login import RemoteLogin
from .store import Store
from .trakt import TOKEN_KEY

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
STATUSES = {
    "partial": "nedokoukáno",
    "pending": "čeká na párování",
    "review": "ke kontrole",
    "matched": "spárováno",
    "synced": "zapsáno",
    "ignored": "zahozeno",
}
HA_EVENTS_KEY = "ha_events"


class App:
    """Sdílený stav serveru (konfigurace se dá za běhu znovu načíst)."""

    def __init__(self, config_path: Optional[str] = None):
        self.config_path = config_path
        self.cfg: Config = load_config(config_path)
        self.store = Store(self.cfg.db_path)
        self.pipeline = Pipeline(self.cfg, self.store)
        self.started_at = utcnow()
        self.tasks: set[asyncio.Task[Any]] = set()
        self.trakt_auth: dict[str, Any] = {}
        self.remote = RemoteLogin()

    def reload(self) -> None:
        self.cfg = load_config(self.config_path)
        self.pipeline.cfg = self.cfg

    def spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def running(self) -> list[str]:
        return [name for name, lock in self.pipeline._locks.items() if lock.locked()]


def next_nightly(cfg: Config, now: Optional[datetime] = None) -> datetime:
    tz = ZoneInfo(cfg.timezone)
    now = (now or utcnow()).astimezone(tz)
    hh, mm = (int(x) for x in cfg.nightly_at.split(":"))
    run = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    return run


async def scheduler(app: App) -> None:
    """Noční kontrola všech služeb + služby s vlastním intervalem (interval_minutes > 0)."""
    nightly = next_nightly(app.cfg)
    last_interval: dict[str, float] = {}
    while True:
        await asyncio.sleep(30)
        try:
            now = utcnow()
            if now >= nightly:
                app.spawn(app.pipeline.sync_all("noční"))
                nightly = next_nightly(app.cfg, now + timedelta(minutes=1))
            for name in ADAPTERS:
                minutes = int(app.cfg.service_opt(name, "interval_minutes", 0) or 0)
                if minutes <= 0 or not app.cfg.service_enabled(name) or adapter_class(name) is None:
                    continue
                if time.time() - last_interval.get(name, 0) >= minutes * 60:
                    last_interval[name] = time.time()
                    if not app.pipeline.lock(name).locked():
                        app.spawn(app.pipeline.sync_service(name, "interval"))
        except Exception:
            log.exception("Plánovač")


def create_app(config_path: Optional[str] = None, start_scheduler: bool = True) -> FastAPI:
    state = App(config_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(scheduler(state)) if start_scheduler else None
        yield
        if task:
            task.cancel()
        await state.remote.close()
        await state.pipeline.close()
        state.store.close()

    app = FastAPI(title="watch_scrobbler", lifespan=lifespan)
    app.state.scrobbler = state
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=WEB_DIR / "templates")
    templates.env.filters["dt"] = format_dt
    templates.env.filters["ago"] = format_ago
    templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else {}
    basic = HTTPBasic(auto_error=False)

    def ui_auth(creds: Optional[HTTPBasicCredentials] = Depends(basic)) -> None:
        pw = state.cfg.ui_password
        if not pw:
            return
        if not creds or not secrets.compare_digest(creds.password.encode(), pw.encode()):
            raise HTTPException(401, "Přihlášení", headers={"WWW-Authenticate": 'Basic realm="scrobbler"'})

    def hook_auth(request: Request) -> None:
        secret = state.cfg.webhook_secret
        if not secret:
            return
        given = request.headers.get("X-Webhook-Secret") or request.query_params.get("secret") or ""
        if not secrets.compare_digest(given.encode(), secret.encode()):
            raise HTTPException(403, "Špatný WEBHOOK_SECRET")

    def render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        ctx.update(
            request=request, cfg=state.cfg, labels=SERVICE_LABELS, statuses=STATUSES,
            running=state.running(), review_count=state.store.stats().get("review", 0),
            flash=request.query_params.get("msg"),
        )
        return templates.TemplateResponse(request, name, ctx)

    def back(url: str, msg: str) -> RedirectResponse:
        from urllib.parse import quote
        sep = "&" if "?" in url else "?"
        return RedirectResponse(f"{url}{sep}msg={quote(msg)}", status_code=303)

    # ------------------------------------------------------------ data pro přehled
    def services_overview() -> list[dict[str, Any]]:
        out = []
        for name in list(ADAPTERS) + ["ha"]:
            cls = adapter_class(name) if name != "ha" else None
            st = state.pipeline.service_state(name)
            state_file = state.cfg.state_dir / f"{name}.json"
            uses_browser = bool(cls and cls.uses_browser)
            login: dict[str, Any] = {"needed": uses_browser}
            if uses_browser:
                login["present"] = state_file.exists()
                if state_file.exists():
                    login["saved_at"] = datetime.fromtimestamp(state_file.stat().st_mtime).astimezone()
                    login["expires"] = cookie_expiry(state_file)
            if name == "plex":
                login["plex"] = bool(state.cfg.plex_url and state.cfg.plex_token)
            out.append({
                "name": name,
                "label": SERVICE_LABELS.get(name, name),
                "enabled": state.cfg.service_enabled(name),
                "implemented": name == "ha" or cls is not None,
                "interval": state.cfg.service_opt(name, "interval_minutes", 0),
                "login": login,
                "state": st,
                "running": name in state.running(),
                "events": state.store._query(
                    "SELECT COUNT(*) AS n FROM events WHERE service=?", (name,))[0]["n"],
                "snapshots": state.store._query(
                    "SELECT COUNT(*) AS n FROM snapshots WHERE service=?", (name,))[0]["n"],
            })
        return out

    def env_status() -> list[dict[str, Any]]:
        c = state.cfg
        return [
            {"name": "TMDB_TOKEN", "set": bool(c.tmdb_token), "why": "párování názvů na TMDB"},
            {"name": "TRAKT_CLIENT_ID", "set": bool(c.trakt_client_id), "why": "aplikace na trakt.tv"},
            {"name": "TRAKT_CLIENT_SECRET", "set": bool(c.trakt_client_secret), "why": "aplikace na trakt.tv"},
            {"name": "FLOPPY_URL", "set": bool(c.floppy_url), "why": "adresa Floppy (nepovinné)",
             "value": c.floppy_url},
            {"name": "FLOPPY_TOKEN", "set": bool(c.floppy_token), "why": "token z Floppy (nepovinné)"},
            {"name": "PLEX_URL", "set": bool(c.plex_url), "why": "adresa Plex serveru", "value": c.plex_url},
            {"name": "PLEX_TOKEN", "set": bool(c.plex_token), "why": "přístup k Plex serveru"},
            {"name": "WEBHOOK_SECRET", "set": bool(c.webhook_secret), "why": "ochrana webhooku z HA"},
            {"name": "UI_PASSWORD", "set": bool(c.ui_password), "why": "heslo k tomuto rozhraní"},
            {"name": "SCROBBLER_DATA", "set": True, "why": "datová složka", "value": str(c.data_dir)},
        ]

    # ------------------------------------------------------------ stránky
    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def dashboard(request: Request):
        stats = state.store.stats()
        week_ago = (utcnow() - timedelta(days=7)).isoformat()
        per_service = state.store._query(
            "SELECT service, COUNT(*) AS n FROM events WHERE status='synced' GROUP BY service")
        recent_week = state.store._query(
            "SELECT COUNT(*) AS n FROM events WHERE status='synced' AND watched_at>=?", (week_ago,))[0]["n"]
        return render(
            request, "dashboard.html",
            stats=stats, total=sum(stats.values()), recent_week=recent_week,
            per_service={r["service"]: r["n"] for r in per_service},
            services=services_overview(), trakt=state.pipeline.trakt_status(),
            floppy=state.pipeline.floppy_status(), targets=state.pipeline.targets(),
            events=state.store.events(limit=15), runs=state.pipeline.runs()[:8],
            next_nightly=next_nightly(state.cfg), env=env_status(),
            started_at=state.started_at,
        )

    @app.get("/events", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def events_page(request: Request, status: str = "", service: str = "", q: str = "", limit: int = 200):
        sql = "SELECT * FROM events WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if service:
            sql += " AND service=?"
            params.append(service)
        if q:
            sql += " AND (title LIKE ? OR show_title LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        sql += " ORDER BY watched_at DESC LIMIT ?"
        params.append(min(limit, 2000))
        rows = [dict(r) for r in state.store._query(sql, params)]
        return render(request, "events.html", events=rows, f_status=status, f_service=service, q=q,
                      stats=state.store.stats(), services=list(ADAPTERS) + ["ha"])

    @app.get("/events/{event_id}", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def event_detail(request: Request, event_id: int):
        e = state.store.event(event_id)
        if not e:
            raise HTTPException(404)
        raw = json.dumps(json.loads(e["raw"] or "{}"), ensure_ascii=False, indent=2)
        return render(request, "event.html", e=e, raw=raw)

    @app.post("/events/{event_id}/action", dependencies=[Depends(ui_auth)])
    def event_action(event_id: int, action: str = Form(...), next: str = Form("/events")):
        e = state.store.event(event_id)
        if not e:
            raise HTTPException(404)
        if action == "ignore":
            state.store.set_event(event_id, status="ignored")
            msg = f"„{e['title']}“ zahozeno"
        elif action == "retry":
            state.store.set_event(event_id, status="pending", note=None)
            msg = f"„{e['title']}“ vráceno k párování"
        elif action == "force":
            state.store.set_event(event_id, status="pending")
            msg = f"„{e['title']}“ označeno jako dokoukané"
        elif action == "unsync":
            state.store.set_event(event_id, status="matched", synced_at=None, trakt_synced_at=None,
                                  floppy_status=None, floppy_at=None, floppy_note=None)
            msg = f"„{e['title']}“ se při dalším běhu znovu zapíše"
        elif action == "floppy_retry":
            state.store.set_event(event_id, floppy_status=None, floppy_at=None, floppy_note=None)
            if e["status"] == "synced":
                state.store.set_event(event_id, status="matched")
            msg = f"„{e['title']}“ se při dalším běhu znovu pošle do Floppy"
        else:
            raise HTTPException(400, "Neznámá akce")
        return back(next, msg)

    @app.get("/review", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def review_page(request: Request):
        return render(request, "review.html", events=state.store.events("review"))

    @app.post("/review/push", dependencies=[Depends(ui_auth)])
    async def review_push():
        res = await asyncio.to_thread(state.pipeline.push_matched)
        return back("/review", push_message(res))

    @app.post("/review/{event_id}", dependencies=[Depends(ui_auth)])
    def review_resolve(event_id: int, kind: str = Form(...), tmdb_id: int = Form(...),
                       season: Optional[str] = Form(None), episode: Optional[str] = Form(None),
                       remember: Optional[str] = Form(None)):
        s = int(season) if season not in (None, "") else None
        ep = int(episode) if episode not in (None, "") else None
        if kind == "tv" and (s is None or ep is None):
            return back("/review", "U dílu vyplň číslo řady i dílu.")
        state.pipeline.resolve_review(event_id, kind, tmdb_id, s, ep, remember is not None)
        return back("/review", "Uloženo, při dalším běhu se zapíše.")

    @app.post("/rematch", dependencies=[Depends(ui_auth)])
    async def rematch():
        res = await asyncio.to_thread(state.pipeline.match_pending)
        return back("/", f"Spárováno {res['matched']}, ke kontrole {res['review']}.")

    @app.get("/services", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def services_page(request: Request):
        snapshots = {}
        for name in ADAPTERS:
            snapshots[name] = state.store.snapshot_items(name)
        return render(request, "services.html", services=services_overview(), snapshots=snapshots,
                      domains=SERVICE_DOMAINS, remote=state.remote.info())

    @app.post("/services/all/sync", dependencies=[Depends(ui_auth)])
    async def ui_sync_all():
        state.spawn(state.pipeline.sync_all("web"))
        return back("/", "Spuštěna synchronizace všech zapnutých služeb.")

    @app.post("/services/{name}/sync", dependencies=[Depends(ui_auth)])
    async def ui_sync(name: str):
        if name not in ADAPTERS:
            raise HTTPException(404)
        if state.pipeline.lock(name).locked():
            return back("/services", f"{SERVICE_LABELS[name]} už běží.")
        state.spawn(state.pipeline.sync_service(name, "web"))
        return back("/services", f"Spuštěna synchronizace: {SERVICE_LABELS[name]}. Výsledek uvidíš v Bězích.")

    @app.post("/services/{name}/discover", dependencies=[Depends(ui_auth)])
    async def ui_discover(name: str):
        async def run() -> None:
            try:
                n = await state.pipeline.discover(name)
                state.store.kv_set(f"discover:{name}", {"at": utcnow().isoformat(), "files": n})
            except Exception as exc:
                state.store.kv_set(f"discover:{name}", {"at": utcnow().isoformat(), "error": str(exc)})
        state.spawn(run())
        return back("/services", f"Discovery {SERVICE_LABELS.get(name, name)} běží, výsledek v data/discovery/{name}/.")

    @app.post("/services/{name}/reset", dependencies=[Depends(ui_auth)])
    def ui_reset_snapshots(name: str):
        state.store._exec("DELETE FROM snapshots WHERE service=?", (name,))
        return back("/services", f"Snímek rozkoukaných pro {SERVICE_LABELS.get(name, name)} smazán.")

    # ------------------------------------------------------------ přihlášení ke službám
    def browser_service(name: str) -> Any:
        cls = adapter_class(name) if name in ADAPTERS else None
        if cls is None or not cls.uses_browser:
            raise HTTPException(404, "Služba nepoužívá přihlášení v prohlížeči")
        return cls

    def login_done(name: str, how: str) -> None:
        state.pipeline._set_service_state(name, login_required=False, login_source=how,
                                          login_updated_at=utcnow().isoformat())

    @app.post("/services/{name}/cookies", dependencies=[Depends(ui_auth)])
    async def ui_import_cookies(name: str, file: Optional[UploadFile] = File(None), text: str = Form("")):
        browser_service(name)
        raw = text
        if file is not None and file.filename:
            data = await file.read(5_000_000)
            raw = data.decode("utf-8", "replace")
        if not raw.strip():
            return back("/services", "Vyber soubor s cookies, nebo je vlož do textového pole.")
        try:
            res = import_cookies(state.cfg.state_dir, name, raw)
        except CookieImportError as exc:
            return back("/services", f"{SERVICE_LABELS[name]}: cookies se nepodařilo načíst: {exc}")
        login_done(name, "cookies")
        extra = f" ({res['expired']} prošlých vynecháno)" if res["expired"] else ""
        return back("/services", f"{SERVICE_LABELS[name]}: uloženo {res['cookies']} cookies{extra}. "
                                 "Ověř to tlačítkem Synchronizovat.")

    @app.post("/services/{name}/login/start", dependencies=[Depends(ui_auth)])
    async def ui_remote_start(name: str):
        cls = browser_service(name)
        try:
            await state.remote.start(name, cls.login_url, state.cfg.state_dir / f"{name}.json")
        except Exception as exc:
            log.exception("Vzdálené přihlášení")
            return back("/services", f"Prohlížeč na serveru se nespustil: {exc}")
        return RedirectResponse("/login", status_code=303)

    @app.get("/login", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def ui_remote_page(request: Request):
        return render(request, "login.html", remote=state.remote.info())

    @app.get("/login/screen.jpg", dependencies=[Depends(ui_auth)])
    async def ui_remote_screen():
        if not state.remote.active:
            raise HTTPException(409, "Okno prohlížeče neběží")
        try:
            img = await state.remote.screenshot()
        except Exception as exc:
            raise HTTPException(409, str(exc))
        return Response(img, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/login/input", dependencies=[Depends(ui_auth)])
    async def ui_remote_input(ev: dict[str, Any] = Body(...)):
        r = state.remote
        if not r.active:
            raise HTTPException(409, "Okno prohlížeče neběží")
        try:
            kind = ev.get("type")
            if kind == "click":
                await r.click(float(ev["x"]), float(ev["y"]))
            elif kind == "scroll":
                await r.scroll(float(ev.get("dy", 0)))
            elif kind == "text":
                await r.type(str(ev.get("text", "")))
            elif kind == "key":
                await r.key(str(ev.get("key", "")))
            elif kind == "goto":
                await r.goto(str(ev.get("url", "")))
            elif kind == "back":
                await r.back()
            else:
                raise HTTPException(400, "neznámá akce")
        except HTTPException:
            raise
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=200)
        return {"ok": True, "url": r.info()["url"]}

    @app.post("/login/save", dependencies=[Depends(ui_auth)])
    async def ui_remote_save():
        r = state.remote
        if not r.active:
            return back("/services", "Okno prohlížeče už neběží (zavírá se po 15 minutách nečinnosti).")
        name = r.service
        await r.save()
        await r.close()
        login_done(name, "web")
        return back("/services", f"{SERVICE_LABELS[name]}: přihlášení uloženo. Ověř ho tlačítkem Synchronizovat.")

    @app.post("/login/close", dependencies=[Depends(ui_auth)])
    async def ui_remote_close():
        await state.remote.close()
        return back("/services", "Okno prohlížeče zavřeno, nic se neuložilo.")

    @app.get("/runs", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def runs_page(request: Request):
        return render(request, "runs.html", runs=state.pipeline.runs(),
                      ha_events=state.store.kv_get(HA_EVENTS_KEY) or [])

    @app.get("/cache", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def cache_page(request: Request, q: str = ""):
        sql = "SELECT * FROM match_cache"
        params: list[Any] = []
        if q:
            sql += " WHERE cache_key LIKE ?"
            params.append(f"%{q.lower()}%")
        sql += " ORDER BY manual DESC, created_at DESC LIMIT 1000"
        return render(request, "cache.html", rows=[dict(r) for r in state.store._query(sql, params)], q=q)

    @app.post("/cache/delete", dependencies=[Depends(ui_auth)])
    def cache_delete(cache_key: str = Form(...)):
        state.store._exec("DELETE FROM match_cache WHERE cache_key=?", (cache_key,))
        return back("/cache", "Záznam smazán, příště se název spáruje znovu.")

    # ------------------------------------------------------------ Trakt
    @app.get("/trakt", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def trakt_page(request: Request):
        return render(request, "trakt.html", trakt=state.pipeline.trakt_status(), auth=state.trakt_auth,
                      matched=len(state.store.events("matched")))

    @app.post("/trakt/login", dependencies=[Depends(ui_auth)])
    def trakt_login():
        trakt = state.pipeline.trakt()
        if trakt is None:
            return back("/trakt", "Nejdřív nastav TRAKT_CLIENT_ID a TRAKT_CLIENT_SECRET.")
        if state.trakt_auth.get("running"):
            return back("/trakt", "Přihlášení už probíhá.")
        state.trakt_auth = {"running": True, "messages": []}

        def run() -> None:
            try:
                trakt.device_auth(show=lambda m: state.trakt_auth["messages"].append(m))
                user = trakt.whoami()
                if user:
                    state.store.kv_set("trakt_username", user)
                state.trakt_auth["result"] = "ok"
            except Exception as exc:
                state.trakt_auth["result"] = f"chyba: {exc}"
            finally:
                state.trakt_auth["running"] = False
                trakt.close()

        threading.Thread(target=run, daemon=True).start()
        time.sleep(1.5)  # ať se kód stihne zobrazit hned po přesměrování
        return back("/trakt", "Přihlášení spuštěno.")

    @app.post("/trakt/check", dependencies=[Depends(ui_auth)])
    def trakt_check():
        trakt = state.pipeline.trakt()
        if trakt is None:
            return back("/trakt", "Chybí TRAKT_CLIENT_ID / TRAKT_CLIENT_SECRET.")
        try:
            user = trakt.whoami()
        except Exception as exc:
            return back("/trakt", f"Ověření selhalo: {exc}")
        finally:
            trakt.close()
        if user:
            state.store.kv_set("trakt_username", user)
            return back("/trakt", f"Spojení funguje, přihlášen jako {user}.")
        return back("/trakt", "Trakt odpověděl chybou, zkus se přihlásit znovu.")

    @app.post("/trakt/logout", dependencies=[Depends(ui_auth)])
    def trakt_logout():
        state.store._exec("DELETE FROM kv WHERE key IN (?, ?)", (TOKEN_KEY, "trakt_username"))
        return back("/trakt", "Token smazán.")

    # ------------------------------------------------------------ Floppy
    @app.get("/floppy", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def floppy_page(request: Request):
        rejected = state.store.events_where("floppy_status='rejected'", limit=50)
        return render(request, "floppy.html", floppy=state.pipeline.floppy_status(), rejected=rejected,
                      services=list(ADAPTERS) + ["ha"])

    @app.post("/floppy/check", dependencies=[Depends(ui_auth)])
    async def floppy_check():
        client = state.pipeline.floppy()
        if client is None:
            return back("/floppy", "Nejdřív nastav FLOPPY_URL a FLOPPY_TOKEN.")
        try:
            ok, msg = await asyncio.to_thread(client.check)
        finally:
            client.close()
        state.store.kv_set("floppy_check", {"ok": ok, "message": msg, "at": utcnow().isoformat()})
        return back("/floppy", ("Floppy: " if ok else "Ověření selhalo: ") + msg)

    @app.post("/floppy/push", dependencies=[Depends(ui_auth)])
    async def floppy_push():
        res = await asyncio.to_thread(state.pipeline.push_matched)
        return back("/floppy", push_message(res))

    @app.post("/floppy/backfill", dependencies=[Depends(ui_auth)])
    async def floppy_backfill(since_days: str = Form("")):
        days = int(since_days) if since_days.strip() else None
        res = await asyncio.to_thread(state.pipeline.floppy_backfill, days)
        if res.get("dry_run") is not None:
            return back("/floppy", f"Zkušební režim: {res['dry_run']} starších záznamů by se poslalo.")
        msg = f"Do Floppy doposláno {res['ok']}"
        if res.get("rejected"):
            msg += f", odmítnuto {res['rejected']}"
        if res.get("skipped"):
            msg += f", vynecháno {res['skipped']}"
        if res.get("error"):
            msg += f". Přerušeno: {res['error']}"
        return back("/floppy", msg + ".")

    @app.post("/floppy/settings", dependencies=[Depends(ui_auth)])
    async def floppy_settings(request: Request):
        form = await request.form()
        opts = dict(state.cfg.floppy)
        opts["enabled"] = "enabled" in form
        mode = str(form.get("mode", "play"))
        if mode not in ("play", "mark"):
            return back("/floppy", "Neznámý režim.")
        opts["mode"] = mode
        opts["skip_services"] = [n for n in list(ADAPTERS) + ["ha"] if f"skip_{n}" in form]
        opts["verify_ssl"] = "verify_ssl" in form
        url = str(form.get("url", "")).strip()
        if url:
            opts["url"] = url
        else:
            opts.pop("url", None)
        opts = {k: v for k, v in opts.items() if v is not None}
        assert state.cfg.config_path is not None
        save_config(state.cfg.config_path, {"floppy": opts})
        state.reload()
        return back("/floppy", "Nastavení Floppy uloženo.")

    # ------------------------------------------------------------ nastavení
    @app.get("/settings", response_class=HTMLResponse, dependencies=[Depends(ui_auth)])
    def settings_page(request: Request):
        services = {name: state.cfg.services.get(name, {}) for name in list(ADAPTERS) + ["ha"]}
        return render(request, "settings.html", env=env_status(), services=services,
                      app_map=yaml.safe_dump(state.cfg.ha_app_map, allow_unicode=True, sort_keys=False),
                      config_path=state.cfg.config_path)

    @app.post("/settings", dependencies=[Depends(ui_auth)])
    async def settings_save(request: Request):
        form = await request.form()
        try:
            updates: dict[str, Any] = {
                "watched_threshold": float(form.get("watched_threshold", 90)),
                "accept_unknown_progress": "accept_unknown_progress" in form,
                "language": str(form.get("language", "cs-CZ")).strip(),
                "region": str(form.get("region", "CZ")).strip(),
                "nightly_at": str(form.get("nightly_at", "03:30")).strip(),
                "timezone": str(form.get("timezone", "Europe/Prague")).strip(),
                "dry_run": "dry_run" in form,
                "import_since_days": int(form.get("import_since_days", 30)),
            }
            ZoneInfo(updates["timezone"])
            hh, mm = updates["nightly_at"].split(":")
            assert 0 <= int(hh) < 24 and 0 <= int(mm) < 60
            plex_url = str(form.get("plex_url", "")).strip()
            if plex_url:
                updates["plex_url"] = plex_url
            services: dict[str, dict[str, Any]] = {}
            for name in list(ADAPTERS) + ["ha"]:
                opts = dict(state.cfg.services.get(name, {}))
                opts["enabled"] = f"svc_{name}_enabled" in form
                if name != "ha":
                    opts["interval_minutes"] = int(form.get(f"svc_{name}_interval", 0) or 0)
                services[name] = opts
            updates["services"] = services
            app_map = yaml.safe_load(str(form.get("ha_app_map", "")) or "{}") or {}
            if not isinstance(app_map, dict):
                raise ValueError("Mapa aplikací musí být slovník „aplikace: služba“")
            updates["ha_app_map"] = app_map
        except Exception as exc:
            return back("/settings", f"Neuloženo, chybná hodnota: {exc}")
        assert state.cfg.config_path is not None
        save_config(state.cfg.config_path, updates)
        state.reload()
        return back("/settings", "Nastavení uloženo.")

    # ------------------------------------------------------------ API a webhooky
    @app.get("/api/status", dependencies=[Depends(ui_auth)])
    def api_status():
        return {
            "stats": state.store.stats(),
            "services": [{k: v for k, v in s.items() if k != "login"} | {"login": {
                k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in s["login"].items()}}
                for s in services_overview()],
            "trakt": state.pipeline.trakt_status(),
            "floppy": state.pipeline.floppy_status(),
            "targets": state.pipeline.targets(),
            "running": state.running(),
            "next_nightly": next_nightly(state.cfg).isoformat(),
            "dry_run": state.cfg.dry_run,
        }

    @app.get("/api/events", dependencies=[Depends(ui_auth)])
    def api_events(status: str = "", limit: int = 100):
        return state.store.events(status or None, limit=min(limit, 2000))

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/sync/{name}", dependencies=[Depends(hook_auth)])
    async def hook_sync(name: str):
        if name == "all":
            state.spawn(state.pipeline.sync_all("webhook"))
            return {"started": list(ADAPTERS)}
        if name not in ADAPTERS or adapter_class(name) is None:
            raise HTTPException(404, "Neznámá nebo neimplementovaná služba")
        if not state.pipeline.lock(name).locked():
            state.spawn(state.pipeline.sync_service(name, "webhook"))
        return {"started": name}

    @app.post("/ha/nowplaying", dependencies=[Depends(hook_auth)])
    async def ha_nowplaying(payload: dict[str, Any]):
        return JSONResponse(await handle_ha(state, payload))

    return app


def push_message(res: dict[str, Any]) -> str:
    """Zpráva do rozhraní po ručním zápisu čekajících zhlédnutí."""
    if res.get("dry_run"):
        return f"Zkušební režim: {res['dry_run']} záznamů by se zapsalo."
    parts = []
    if "trakt" in res:
        parts.append(f"Trakt {res['trakt']}")
    if "floppy" in res:
        parts.append(f"Floppy {res['floppy']}" + (f" (odmítnuto {res['floppy_rejected']})"
                                                  if res.get("floppy_rejected") else ""))
    msg = f"Zapsáno: {', '.join(parts)}." if parts else f"Zapsáno {res.get('synced', 0)}."
    if res.get("error"):
        msg += f" Chyba: {res['error']}"
    return msg


# ------------------------------------------------------------ Home Assistant
async def handle_ha(state: App, p: dict[str, Any]) -> dict[str, Any]:
    """Zpráva z HA o přehrávání na Apple TV.

    * aplikace pokrytá adaptérem (Netflix, HBO Max, …) -> po krátké pauze spustí sync té služby,
    * ostatní aplikace -> když je průběh >= prahu, zapíše zhlédnutí přímo z atributů media_player.

    Očekávané klíče: state, app_id, app_name, media_title, media_series_title, media_season,
    media_episode, media_position, media_duration, media_content_type, entity_id.
    """
    cfg = state.cfg
    events = state.store.kv_get(HA_EVENTS_KEY) or []
    events.insert(0, {"at": utcnow().isoformat(), **{k: p.get(k) for k in (
        "entity_id", "state", "app_id", "app_name", "media_title", "media_series_title",
        "media_season", "media_episode", "media_position", "media_duration")}})
    state.store.kv_set(HA_EVENTS_KEY, events[:50])
    if not cfg.service_enabled("ha"):
        return {"action": "ignored", "reason": "HA vypnuté v nastavení"}

    app_key = p.get("app_id") or ""
    service = cfg.ha_app_map.get(app_key) or cfg.ha_app_map.get(p.get("app_name") or "")
    if service and service in ADAPTERS and adapter_class(service) and cfg.service_enabled(service):
        delay = int(cfg.service_opt("ha", "sync_delay_seconds", 90))

        async def later() -> None:
            await asyncio.sleep(delay)
            await state.pipeline.sync_service(service, "HA")

        if not state.pipeline.lock(service).locked():
            state.spawn(later())
        return {"action": "sync", "service": service, "delay_s": delay}

    pos, dur = p.get("media_position"), p.get("media_duration")
    progress = None
    if isinstance(pos, (int, float)) and isinstance(dur, (int, float)) and dur > 0:
        progress = round(min(100.0, pos / dur * 100), 2)
    title = (p.get("media_title") or "").strip()
    if not title:
        return {"action": "ignored", "reason": "bez názvu"}
    series = (p.get("media_series_title") or "").strip() or None
    is_ep = bool(series) or p.get("media_content_type") in ("episode", "tvshow")
    app_name = p.get("app_name") or app_key or "?"
    item = WatchItem(
        service="ha",
        service_item_id=f"{app_name}|{series or ''}|{p.get('media_season') or ''}|{p.get('media_episode') or ''}|{title}",
        kind="episode" if is_ep else "unknown",
        title=title,
        show_title=series,
        season=_int(p.get("media_season")),
        episode=_int(p.get("media_episode")),
        watched_at=utcnow(),
        progress=progress,
        raw={"ha": p},
    )
    status = state.pipeline.classify(item) if progress is not None else "partial"
    _, changed = state.store.upsert_event(item, status)
    if changed and status == "pending":
        state.spawn(asyncio.to_thread(_match_and_push, state))
    return {"action": "stored", "status": status, "progress": progress}


def _match_and_push(state: App) -> None:
    state.pipeline.match_pending()
    state.pipeline.push_matched()


def _int(v: Any) -> Optional[int]:
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------ pomocné
def cookie_expiry(path: Path) -> Optional[datetime]:
    """Nejbližší vypršení dlouhodobých cookies v uloženém přihlášení (orientační)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    exps = [c["expires"] for c in data.get("cookies", []) if c.get("expires", -1) and c.get("expires", -1) > 0]
    if not exps:
        return None
    exps.sort()
    # medián, protože sledovací cookies často vyprší dřív, aniž by to vadilo přihlášení
    return datetime.fromtimestamp(exps[len(exps) // 2]).astimezone()


def format_dt(value: Any, fmt: str = "%d.%m.%Y %H:%M") -> str:
    if not value:
        return "–"
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value).astimezone()
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    try:
        value = value.astimezone(ZoneInfo("Europe/Prague"))
    except Exception:
        pass
    return value.strftime(fmt)


def format_ago(value: Any) -> str:
    if not value:
        return "nikdy"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    secs = (utcnow() - value).total_seconds()
    future = secs < 0
    secs = abs(secs)
    if secs < 90:
        txt = "chvilku"
    elif secs < 3600:
        txt = f"{int(secs // 60)} min"
    elif secs < 86400 * 2:
        txt = f"{int(secs // 3600)} h"
    else:
        txt = f"{int(secs // 86400)} dny" if secs < 86400 * 5 else f"{int(secs // 86400)} dní"
    return f"za {txt}" if future else f"před {txt}"
