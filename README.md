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

Netflix, HBO Max a Apple TV+ nemají veřejné API, čtou se přes prohlížeč s uloženým přihlášením
(`data/state/<služba>.json`, cookies a localStorage). Na Macu kvůli tomu nemusíš nic instalovat:
přihlášení se nahraje ve webovém rozhraní na stránce **Služby**, a to dvěma způsoby.

**A) Nahrát cookies z běžného prohlížeče** (doporučené)

1. Nainstaluj si rozšíření na export cookies:
   * Chrome, Edge, Brave, Arc: **Get cookies.txt LOCALLY** (exportuje jen do souboru, nikam neposílá),
   * Firefox: **cookies.txt**,
   * Safari nic takového nemá, použij jeden z prohlížečů výše,
   * případně **Cookie-Editor** (Chrome i Firefox) → *Export* → *JSON*.
2. Přihlas se do služby a otevři její stránku:
   * Netflix: `https://www.netflix.com/browse`, vyber svůj profil,
   * HBO Max: `https://play.hbomax.com`, vyber svůj profil,
   * Apple TV+: `https://tv.apple.com`, vpravo nahoře **Přihlásit se** (Apple ID + 2FA).
3. Na té záložce klikni na rozšíření a dej **Export** (cookies.txt) nebo **Export → JSON**.
4. Ve scrobbleru otevři **Služby**, u služby rozbal **Nahrát cookies z prohlížeče**, vyber soubor
   (nebo vlož jeho obsah do pole) a dej **Nahrát**.
5. Ověř to tlačítkem **Synchronizovat** (výsledek je v **Bězích**).

Rozhraní si ze souboru vezme jen cookies domén dané služby (netflix.com; hbomax.com a max.com;
apple.com), prošlé vynechá a předchozí přihlášení nechá vedle jako `<služba>.json.bak`. Přijímá
cookies.txt (Netscape), JSON z Cookie-Editoru/EditThisCookie i Playwright storage state.
Soubor s cookies je stejně cenný jako heslo, po nahrání ho smaž.

**B) Přihlásit se v prohlížeči na serveru** (zkušební)

U služby rozbal **Přihlásit se v prohlížeči na serveru** a dej **Otevřít přihlašovací stránku**.
Chromium se spustí přímo v kontejneru a jeho obrazovka se ukáže v rozhraní: klikáš do obrázku, píšeš
na klávesnici (heslo jde i vložit), kolečkem se posouvá. Až uvidíš svůj profil nebo úvodní stránku,
dej **Uložit přihlášení**. Okno se po 15 minutách nečinnosti zavře samo. Služby někdy prohlížeč bez
okna poznají a přihlášení (nebo captchu) odmítnou, pak použij cookies.

**C) Z příkazové řádky** (jen když máš lokálně Python a Playwright):

```bash
python -m scrobbler login netflix   # otevře Chromium, přihlas se, vyber profil, Enter
```

a soubor `data/state/<služba>.json` zkopíruj do `/mnt/user/appdata/watch-scrobbler/state/`.

Po každém běhu se stav znovu uloží, takže se tokeny průběžně obnovují. Když přihlášení vyprší,
ukáže to rozhraní červeně („vypršelo“) a stačí cookies nahrát znovu.

Apple TV+ nemá ani historii sledování. Adaptér čte jen řadu „Pokračovat ve sledování“
(Up Next) na tv.apple.com a dokoukané odvozuje ze změn mezi běhy (průběh nad prahem, dlaždice zmizela,
objevil se další díl). Zachytí tedy jen to, co sleduješ od zapnutí adaptéru, starší historii ne.
Země v adrese se nastaví volbou `storefront` (výchozí `cz`).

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

Obraz vychází z oficiálního obrazu Playwrightu (Chromium je uvnitř). Staví ho
[GitHub Actions](.github/workflows/docker.yml) při každém pushi na `master` a nahrávají ho do
GitHub Container Registry jako `ghcr.io/<účet>/watch-scrobbler` se dvěma tagy:

- `latest`: vždy poslední `master`, ten používá Unraid,
- `sha-xxxxxxx`: konkrétní commit, kdyby bylo potřeba vrátit se ke starší verzi.

Build trvá pár minut, průběh je v záložce **Actions** na GitHubu. Jde spustit i ručně
(**Actions → Docker obraz → Run workflow**).

**Docker Compose** (kdekoli, sestaví obraz lokálně):

```bash
docker compose up -d --build
```

[docker-compose.yml](docker-compose.yml) mapuje port 8765 a složku `./data` do `/data`.

### GitHub (jednou)

1. Na GitHubu vytvoř prázdný repozitář `watch_scrobbler` (bez README a .gitignore). Může být soukromý.
2. Na Macu:

   ```bash
   cd ~/GIT/watch_scrobbler
   git remote add origin https://github.com/<účet>/watch_scrobbler.git
   git push -u origin master
   ```

3. Počkej, až v **Actions** doběhne „Docker obraz“ (zelená fajfka).
4. Obraz je zatím soukromý. Na GitHubu otevři svůj profil → **Packages → watch-scrobbler →
   Package settings → Change visibility → Public**. V obrazu nejsou žádná tajemství (tokeny jsou
   jen v šabloně na Unraidu a v appdata), takže veřejný obraz je nejjednodušší.

   Pokud chceš obraz nechat soukromý, vytvoř na GitHubu *Personal access token (classic)* s právem
   `read:packages` a na Unraidu se jednou přihlas: `docker login ghcr.io -u <účet>` (heslo = token).

### Unraid

V repu je šablona [unraid/watch-scrobbler.xml](unraid/watch-scrobbler.xml). Před prvním pushem
v ní nahraď `tvuj-ucet` svým GitHub účtem (malými písmeny).

1. **Šablona** (na Unraidu, přes `ssh root@tower` nebo terminál v GUI). U veřejného repa:

   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-watch-scrobbler.xml \
     https://raw.githubusercontent.com/<účet>/watch_scrobbler/master/unraid/watch-scrobbler.xml
   mkdir -p /mnt/user/appdata/watch-scrobbler/state
   ```

   U soukromého repa ji zkopíruj z Macu:
   `scp unraid/watch-scrobbler.xml root@tower:/boot/config/plugins/dockerMan/templates-user/my-watch-scrobbler.xml`.

2. **Config** (z Macu, jen pokud už máš `data/` z lokálního běhu):

   ```bash
   scp data/config.yaml  root@tower:/mnt/user/appdata/watch-scrobbler/
   ```

   Bez `config.yaml` aplikace běží s výchozím nastavením. Přihlášení ke službám se nahrává
   ve webovém rozhraní, viz [Přihlášení ke službám](#3-přihlášení-ke-službám).

3. **Kontejner**: v GUI **Docker → Add Container → Template** vyber `watch-scrobbler`, vyplň tokeny
   (tajné hodnoty jsou maskované) a dej **Apply**. Šablona už nastavuje port 8765, složku
   `/mnt/user/appdata/watch-scrobbler` → `/data` a `--shm-size=1g` (Chromium potřebuje víc sdílené paměti).

   Kontejner, který už běží z lokálně sestaveného obrazu, stačí přepnout: **Edit** → pole
   **Repository** na `ghcr.io/<účet>/watch-scrobbler:latest` → **Apply**. Data v appdata zůstanou.

4. Otevři `http://tower:8765`, na stránce **Služby** nahraj cookies služeb, přihlas se do Traktu
   (**Trakt → Přihlásit do Traktu**) a začni ve
   zkušebním režimu (viz [Zkušební běh](#5-zkušební-běh)).

**Aktualizace**: na Macu `git push`, počkej na zelenou fajfku v **Actions** a na Unraidu
**Docker → Check for Updates** → u kontejneru **Update** (nebo **Update All**). Data v appdata zůstanou.
Automaticky to umí plugin *CA Auto Update Applications*.

**Návrat ke starší verzi**: v **Edit** dej do Repository místo `:latest` tag `:sha-xxxxxxx`
ze stránky balíčku na GitHubu (profil → Packages → watch-scrobbler), po opravě zase `:latest`.

**Bez GitHubu**: [unraid/build.sh](unraid/build.sh) sestaví obraz přímo na Unraidu ze zdrojáku
(zkopírovaného třeba přes `rsync`) pod stejným jménem a nainstaluje šablonu.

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
python -m scrobbler login <služba>                          přihlášení přes viditelný prohlížeč (jde i ve webu)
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
  cookies.py           import cookies z běžného prohlížeče (cookies.txt, JSON)
  remote_login.py      přihlášení přes prohlížeč na serveru ovládaný z webu
  adapters/            netflix, hbomax, plex, appletv, continue_watching (základ pro Apple TV+, Oneplay a Prima+)
  web/                 šablony a styl rozhraní
docs/                  dokumentace rozhraní a architektury
tests/                 testy (pytest tests/)
homeassistant/         balíček pro HA
unraid/                šablona pro Unraid a záložní skript na sestavení obrazu
.github/workflows/     build obrazu do ghcr.io při pushi na master
```

## Co zbývá

* adaptéry `oneplay.py` a `primaplus.py` (na `ContinueWatchingAdapter`, viz CONTEXT.md),
* testy parserů na uložených odpovědích z `discover`,
* ověřit HBO Max, Apple TV+ a HA automatizaci na skutečných datech (u Apple TV+ hlavně tvar odpovědí
  `/api/uts/...` a název řady Up Next, viz `discover appletv`),
* ověřit zápis do Floppy proti skutečné instanci (zatím testováno proti falešnému serveru podle jeho API).
