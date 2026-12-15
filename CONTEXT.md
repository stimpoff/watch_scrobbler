# watch_scrobbler – kontext projektu

Cíl: vlastní scrobbler, který zapisuje do Traktu, co jsem viděl, bez ohledu na zařízení.
Princip: obsah se nerozpoznává, čte se historie / „Pokračovat ve sledování“ přímo z účtů služeb.

## Prostředí
- Unraid (Docker), Home Assistant ve VM, Apple TV jako hlavní přehrávač
- Jazyk: Python 3.12, Playwright (Chromium), FastAPI, httpx, SQLite
- Cíl zápisu: Trakt (`POST /sync/history`), párování přes TMDB

## Služby a přístup
| Služba | Zdroj dat | Stav |
|---|---|---|
| Netflix | interní API historie (`/api/aui/pathEvaluator`, callPath `["aui","viewingActivity",page,size]`) + metadata `/nq/website/memberapi/release/metadata?movieid=` (převzato z Universal Trakt Scrobbler) | adaptér hotový |
| HBO Max | platforma WBD (JSON:API), videa s dekorátorem `viewingHistory`; zachytávání odpovědí webu + `cms/routes/my-stuff` | adaptér hotový, neověřený |
| Plex | `/status/sessions/history/all` na vlastním serveru, TMDB z GUID | adaptér hotový |
| Oneplay | API `http.cms.jyxo.cz/api/v1.xx/`, odpovědi chodí přes websocket `wss://ws.cms.jyxo.cz`; řada rozkoukaných = CarouselBlock s template `myListPortraitContinueWatching` (z Kodi doplňku waladir/plugin.video.oneplay) | rozpracováno |
| Prima+ | JSON-RPC `gateway-api.prod.iprima.cz/json-rpc/`, položky `type: movie/episode`, `additionals.seasonNumber/episodeNumber` (z waladir/plugin.video.primaplus); endpoint rozkoukaných neznámý → discovery | rozpracováno |
| Apple TV+ | web tv.apple.com, interní API `/api/uts/v3/...`; řada Up Next se hledá obecně (shelf s `items`, id/název „up next“ / „pokračovat“), položky Movie/Episode/Show (`showTitle`, `seasonNumber`, `episodeNumber`, `showId`). Přihlášení je jen dialog, odhlášení se pozná podle chybějících cookies (`media-user-token`, `myacinfo`) | adaptér hotový, neověřený |
| Apple TV (ostatní aplikace) | webhook z HA (`media_player` atributy) | rozpracováno |

## Klíčová rozhodnutí
- Přihlášení: Playwright storage state v `data/state/<služba>.json`. Vzniká ve webu na stránce Služby, buď nahráním cookies z běžného prohlížeče (`cookies.py`: cookies.txt / JSON / storage state, filtr domén služby), nebo přes Chromium v kontejneru ovládané ze stránky `/login` (`remote_login.py`, zkušební). Případně `python -m scrobbler login <služba>` lokálně. Po každém běhu se stav znovu uloží.
- Služby bez historie: porovnání snímků „Pokračovat ve sledování“ (průběh ≥ 90 %, zmizení dlaždice s ≥ 60 %, objevení dalšího dílu).
- Skoro reálný čas: HA hlásí konec přehrávání na Apple TV → webhook spustí sync jen té služby. Noční kontrola všech služeb ve 03:30.
- Deduplikace: služba + id položky + den zhlédnutí. Nejisté párování jde do fronty `review`.
- `discover <služba>` uloží všechna zachycená JSON data pro ladění parseru.

## Hotové soubory
`scrobbler/models.py, config.py, store.py, tmdb.py, trakt.py, heuristics.py, browser.py,
adapters/base.py, netflix.py, hbomax.py, plex.py, continue_watching.py, appletv.py`

## Zbývá
1. `adapters/oneplay.py`, `adapters/primaplus.py` (na `ContinueWatchingAdapter`)
2. ~~`adapters/ha_nowplaying.py`~~ nahrazeno `server.handle_ha` (viz níže); případně zpřesnit průběh z HA
3. Testy parserů
4. Ověřit HBO Max a HA automatizaci na skutečných datech

## Hotovo 2026-12-13
- `pipeline.py`, `server.py` (webové rozhraní + `/ha/nowplaying`, `/sync/{služba}`, plánovač), `__main__.py` (CLI)
- HA bez vlastního adaptéru řeší `server.handle_ha` (mapované aplikace spustí sync služby, ostatní se zapíší z atributů)
- Dockerfile, docker-compose.yml, HA balíček v `homeassistant/`, README a `docs/`
