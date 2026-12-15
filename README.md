# watch_scrobbler

Vlastní scrobbler, který zapisuje do [Traktu](https://trakt.tv), co jsem viděl, bez ohledu na zařízení.
Obsah se nerozpoznává: čte se historie nebo řada „Pokračovat ve sledování“ přímo z účtů služeb,
názvy se spárují na [TMDB](https://www.themoviedb.org) a dokoukané položky se zapíšou do historie Traktu,
do self-hosted trackeru [Floppy](https://github.com/dannyvfilms/Floppy), nebo do obou.

Součástí je webové rozhraní s přehledem, frontou ke kontrole, stavem služeb a nastavením.

| Služba | Zdroj dat | Stav |
|---|---|---|
| Netflix | interní API historie sledování | hotovo |
| HBO Max | odpovědi webu + `my-stuff` s `viewingHistory` | hotovo, neověřeno |
| Plex | `/status/sessions/history/all` vlastního serveru | hotovo |
| Oneplay | „Pokračovat ve sledování“ | adaptér chybí |
| Prima+ | „Pokračovat ve sledování“ | adaptér chybí |
| Apple TV+ | „Pokračovat ve sledování“ (Up Next) z tv.apple.com | hotovo, neověřeno |
| Apple TV (ostatní aplikace) | webhook z Home Assistantu | základ hotový |

Podrobnější technický kontext je v [CONTEXT.md](CONTEXT.md), popis rozhraní v [docs/web-ui.md](docs/web-ui.md)
a jak to celé funguje uvnitř v [docs/architektura.md](docs/architektura.md).

---

## Rychlý start

### 1. Klíče

| Proměnná | Kde ji vzít |
|---|---|
| `TMDB_TOKEN` | [themoviedb.org → Nastavení → API](https://www.themoviedb.org/settings/api), „API Read Access Token“ |
| `TRAKT_CLIENT_ID`, `TRAKT_CLIENT_SECRET` | [trakt.tv/oauth/applications](https://trakt.tv/oauth/applications) → New application, Redirect URI `urn:ietf:wg:oauth:2.0:oob` |
| `FLOPPY_URL`, `FLOPPY_TOKEN` | nepovinné: adresa Floppy a token z **Settings → Integrations → App tokens** (viz [Floppy](#floppy)) |
| `PLEX_URL`, `PLEX_TOKEN` | adresa serveru a [X-Plex-Token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) |
| `WEBHOOK_SECRET` | vymysli dlouhý řetězec, stejný dáš do Home Assistantu |
| `UI_PASSWORD` | volitelné heslo k webovému rozhraní (uživatelské jméno je libovolné) |
| `SCROBBLER_DATA` | datová složka, výchozí `/data` |

Vzor je v [.env.example](.env.example).

### 2. Lokálně na Macu

```bash
cd ~/GIT/watch_scrobbler
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

cp .env.example .env            # vyplnit
mkdir -p data && cp config.example.yaml data/config.yaml
set -a; source .env; set +a
export SCROBBLER_DATA=$PWD/data

python -m scrobbler serve       # http://localhost:8765
```

### 3. Přihlášení ke službám

Netflix, HBO Max a Apple TV+ se čtou přes prohlížeč s uloženým přihlášením. Přihlásit se jde jen na počítači
s obrazovkou, takže to uděláš jednou na Macu:

```bash
python -m scrobbler login netflix   # otevře Chromium, přihlas se, vyber profil, Enter
python -m scrobbler login hbomax
python -m scrobbler login appletv   # tv.apple.com: vpravo nahoře Přihlásit se, Apple ID (+ 2FA), Enter
```

Apple TV+ nemá veřejné API ani historii sledování. Adaptér čte jen řadu „Pokračovat ve sledování“
(Up Next) na tv.apple.com a dokoukané odvozuje ze změn mezi běhy (průběh nad prahem, dlaždice zmizela,
objevil se další díl). Zachytí tedy jen to, co sleduješ od zapnutí adaptéru, starší historii ne.
Země v adrese se nastaví volbou `storefront` (výchozí `cz`).

Uloží se `data/state/<služba>.json` (cookies a localStorage). Zkopíruj je do datové složky na serveru,
na Unraidu do `/mnt/user/appdata/watch-scrobbler/state/`. Po každém běhu se stav znovu uloží, takže se
tokeny průběžně obnovují. Když přihlášení vyprší, ukáže to rozhraní červeně („vypršelo“) a stačí
příkaz zopakovat.

### 4. Přihlášení do Traktu

Ve webovém rozhraní otevři **Trakt → Přihlásit do Traktu**, zobrazí se kód, ten zadáš na
[trakt.tv/activate](https://trakt.tv/activate). Totéž z příkazové řádky: `python -m scrobbler trakt-auth`.
Token se uloží do databáze a den před vypršením se sám obnoví.

Když chceš zapisovat jen do Floppy, Trakt vynech: `TRAKT_CLIENT_ID` nenastavuj a stačí
`FLOPPY_URL` a `FLOPPY_TOKEN`.

### 5. Zkušební běh

Doporučuju začít se zapnutým **zkušebním režimem** (Nastavení → Zkušební režim, nebo `DRY_RUN=1`).
Synchronizace pak všechno stáhne a spáruje, ale nic nezapíše do Traktu ani do Floppy. V **Zhlédnutích** a **Ke kontrole**
zkontroluješ výsledek a až to sedí, režim vypneš.

---

## Docker a Unraid

Obraz vychází z oficiálního obrazu Playwrightu (Chromium je uvnitř). Nikde se nepublikuje, staví se
lokálně tam, kde poběží.

**Docker Compose** (kdekoli):

```bash
docker compose up -d --build
```

[docker-compose.yml](docker-compose.yml) mapuje port 8765 a složku `./data` do `/data`.

### Unraid

V repu je šablona [unraid/watch-scrobbler.xml](unraid/watch-scrobbler.xml) a skript
[unraid/build.sh](unraid/build.sh), který obraz sestaví a šablonu nainstaluje.

1. **Zdroják na Unraid** (z Macu; `tower` nahraď adresou serveru):

   ```bash
   rsync -av --delete --exclude .git --exclude .venv --exclude data --exclude .env \
     ~/GIT/watch_scrobbler/ root@tower:/mnt/user/appdata/watch-scrobbler-src/
   ```

2. **Přihlášení ke službám a config** (z Macu, pokud už máš `data/` z lokálního běhu):

   ```bash
   ssh root@tower mkdir -p /mnt/user/appdata/watch-scrobbler/state
   scp data/state/*.json root@tower:/mnt/user/appdata/watch-scrobbler/state/
   scp data/config.yaml  root@tower:/mnt/user/appdata/watch-scrobbler/
   ```

3. **Sestavení obrazu a šablona** (na Unraidu, přes `ssh root@tower` nebo terminál v GUI):

   ```bash
   cd /mnt/user/appdata/watch-scrobbler-src
   bash unraid/build.sh
   ```

   Skript spustí `docker build -t watch-scrobbler:latest .`, zkopíruje šablonu do
   `/boot/config/plugins/dockerMan/templates-user/my-watch-scrobbler.xml` a když v
   `/mnt/user/appdata/watch-scrobbler/` chybí `config.yaml`, dá tam `config.example.yaml`.
   První sestavení trvá pár minut (obraz Playwrightu má zhruba 2 GB).

4. **Kontejner**: v GUI **Docker → Add Container → Template** vyber `watch-scrobbler`, vyplň tokeny
   (tajné hodnoty jsou maskované) a dej **Apply**. Šablona už nastavuje port 8765, složku
   `/mnt/user/appdata/watch-scrobbler` → `/data` a `--shm-size=1g` (Chromium potřebuje víc sdílené paměti).

5. Otevři `http://tower:8765`, přihlas se do Traktu (**Trakt → Přihlásit do Traktu**) a začni ve
   zkušebním režimu (viz [Zkušební běh](#5-zkušební-běh)).

**Aktualizace**: zopakuj krok 1 a 3 a v Dockeru u kontejneru dej **Force update** nebo ho přes
**Edit → Apply** vytvoř znovu. Data v appdata zůstanou. U lokálně sestaveného obrazu Unraid ukazuje
stav aktualizace „not available“, to je v pořádku.

Tokeny se nastavují v šabloně (Edit u kontejneru), ne ve webovém rozhraní. Rozhraní v **Nastavení**
ukazuje, které jsou vyplněné.

---

## Home Assistant

Úkol HA je dát vědět, že na Apple TV skončilo přehrávání, aby se scrobbler podíval do služby hned a ne až v noci.

1. Zkopíruj [homeassistant/watch_scrobbler.yaml](homeassistant/watch_scrobbler.yaml) do `config/packages/`.
2. Do `secrets.yaml` doplň adresy a `scrobbler_secret` (stejný jako `WEBHOOK_SECRET`).
3. Přepiš `media_player.apple_tv_obyvak` na svou entitu a restartuj HA.

Co se pak děje:

* **Aplikace, pro kterou máme adaptér** (Netflix, HBO Max, Plex, aplikace TV pro Apple TV+): podle `ha_app_map` se pozná služba a po
  `sync_delay_seconds` (výchozí 90 s, aby služba stihla zapsat historii) se spustí synchronizace jen té služby.
* **Ostatní aplikace**: zhlédnutí se zapíše přímo z atributů `media_player` (název, seriál, řada, díl,
  pozice / délka). Když je průběh nad prahem, spáruje se a pošle do Traktu.

Poslední zprávy z HA vidíš v rozhraní v **Bězích**, takže hned poznáš, jaké `app_id` Apple TV posílá
a co doplnit do mapování.

> Odhad k ověření: `media_position` v HA se aktualizuje jen občas, takže průběh z HA je přibližný.
> Atributy se berou ze stavu *před* koncem přehrávání (`trigger.from_state`), protože po vypnutí už v entitě nejsou.

Ručně z HA jde spustit i celé kolo: `rest_command.scrobbler_sync_all`.

---

## Floppy

[Floppy](https://github.com/dannyvfilms/Floppy) je self-hosted tracker (fork Yamtracku, běží i jako
aplikace v Unraidu). Scrobbler do něj zapisuje vedle Traktu, nebo místo něj.

1. Ve Floppy otevři **Settings → Integrations → App tokens**, vytvoř token pojmenovaný třeba
   `watch_scrobbler`. Výchozí sada oprávnění pro sledování stačí, důležité je `scrobble:write`.
2. Nastav `FLOPPY_URL` (adresa, na které Floppy běží, např. `http://192.168.1.10:8000`) a `FLOPPY_TOKEN`
   a restartuj kontejner. Na stránce **Floppy** klikni na **Ověřit spojení** (nebo `python -m scrobbler floppy-check`).
3. Od té chvíle se každé spárované zhlédnutí pošle do Floppy přes `POST /api/v1/scrobble/` (akce `stop`,
   TMDB id filmu nebo seriálu, číslo řady a dílu, původní čas zhlédnutí). Stav `zapsáno` dostane zhlédnutí,
   až ho mají všechny zapnuté cíle; když jeden selže, druhý nic nedostane dvakrát.

Volby (stránka **Floppy** nebo sekce `floppy:` v `config.yaml`):

* **Jak zapisovat**: `play` (výchozí) zapíše každé zhlédnutí jako přehrání, opakované zhlédnutí je ve Floppy
  další přehrání. `mark` jen označí titul jako viděný a už viděné nechá být.
* **Neposílat ze služeb**: typicky Plex, když má Floppy zapnutou vlastní integraci Plexu, aby tam nebylo nic dvakrát.
* **Doposlat starší zhlédnutí**: pošle do Floppy i to, co se dřív zapsalo jen do Traktu.
  Když jsi do Floppy už importoval historii z Traktu, nedělej to.

Každý požadavek nese `client_event_id` odvozený z obsahu, takže opakované poslání téhož (po výpadku sítě,
14 dní zpětně) Floppy nezapíše podruhé. Co Floppy odmítne (neznámé id, nejasné číslování dílů), je na stránce
Floppy v seznamu **Odmítnuté** s odpovědí serveru a tlačítkem **znovu do Floppy**.

---

## Příkazová řádka

```
python -m scrobbler serve [--host 0.0.0.0] [--port 8765]   web, plánovač, webhooky
python -m scrobbler login <služba>                          přihlášení přes viditelný prohlížeč
python -m scrobbler sync [<služba>|all]                     jedno kolo synchronizace
python -m scrobbler discover <služba>                       uloží JSON odpovědi webu do data/discovery/
python -m scrobbler trakt-auth                              přihlášení do Traktu kódem
python -m scrobbler floppy-check                            ověří FLOPPY_URL a FLOPPY_TOKEN
python -m scrobbler floppy-backfill [--days N]              pošle do Floppy starší zhlédnutí z Traktu
python -m scrobbler review                                  vypíše frontu ke kontrole
python -m scrobbler status                                  souhrnný stav jako JSON
```

Všechny příkazy berou `--config cesta/config.yaml` a `-v` pro podrobný log.

---

## HTTP API

| Metoda a cesta | Ochrana | Co dělá |
|---|---|---|
| `POST /ha/nowplaying` | `WEBHOOK_SECRET` | zpráva z HA o přehrávání (JSON s atributy media_player) |
| `POST /sync/{služba}` | `WEBHOOK_SECRET` | spustí synchronizaci služby, `all` = všech |
| `GET /api/status` | `UI_PASSWORD` | stav služeb, Traktu a Floppy, počty záznamů |
| `GET /api/events?status=review&limit=100` | `UI_PASSWORD` | zhlédnutí jako JSON |
| `GET /healthz` | – | kontrola, že server běží |

Secret se posílá v hlavičce `X-Webhook-Secret` (nebo jako `?secret=`). Když `WEBHOOK_SECRET` není
nastavený, webhooky nejsou chráněné, což je v pořádku jen v domácí síti.

---

## Struktura

```
scrobbler/
  __main__.py          příkazová řádka
  server.py            FastAPI: web, webhooky, plánovač
  pipeline.py          služba -> úložiště -> TMDB -> Trakt / Floppy
  config.py            config.yaml + proměnné prostředí
  store.py             SQLite (zhlédnutí, snímky, cache párování, tokeny)
  models.py            WatchItem
  tmdb.py, trakt.py    klienti API
  floppy.py            klient Floppy (scrobble API)
  heuristics.py        průběh, čísla dílů, rozdíl snímků „Pokračovat ve sledování“
  browser.py           Playwright: uložené přihlášení, zachytávání odpovědí
  adapters/            netflix, hbomax, plex, appletv, continue_watching (základ pro Apple TV+, Oneplay a Prima+)
  web/                 šablony a styl rozhraní
docs/                  dokumentace rozhraní a architektury
tests/                 testy (pytest tests/)
homeassistant/         balíček pro HA
unraid/                šablona pro Unraid a skript na sestavení obrazu
```

## Co zbývá

* adaptéry `oneplay.py` a `primaplus.py` (na `ContinueWatchingAdapter`, viz CONTEXT.md),
* testy parserů na uložených odpovědích z `discover`,
* ověřit HBO Max, Apple TV+ a HA automatizaci na skutečných datech (u Apple TV+ hlavně tvar odpovědí
  `/api/uts/...` a název řady Up Next, viz `discover appletv`),
* ověřit zápis do Floppy proti skutečné instanci (zatím testováno proti falešnému serveru podle jeho API).
