# Jak to funguje uvnitř

## Tok dat

```
adaptér služby ──fetch()──▶ WatchItem[] ──ingest──▶ events (SQLite)
                                                     │ partial / pending
                                         match_pending (TMDB)
                                                     │ matched / review
                                         push_matched ─┬─ Trakt  POST /sync/history
                                                     │         └─ Floppy POST /api/v1/scrobble/
                                                     ▼ synced (až když ho mají všechny zapnuté cíle)
```

1. **Adaptér** (`scrobbler/adapters/`) vrátí zhlédnutí, která služba aktuálně ukazuje, včetně dřív zpracovaných.
2. **Ingest** (`pipeline.py`) je uloží. Deduplikace je *služba + id položky + den*, takže opakovaný běh nic nezdvojí.
   Průběh pod prahem = `partial`; když se při dalším běhu zvedne nad práh, změní se na `pending`.
   Při úplně prvním běhu služby se přeskočí zhlédnutí starší než `import_since_days`.
3. **Párování** hledá TMDB id: nejdřív id od služby (Plex), pak IMDb id, pak cache `match_cache`,
   nakonec vyhledávání na TMDB (česky, a když nic jistého, i anglicky). U dílů se hledá seriál,
   a když služba nedá čísla, díl podle názvu. Nejisté výsledky jdou do `review` i s kandidáty.
4. **Zápis** posílá spárované po dávkách 100 na Trakt `POST /sync/history` s původním časem zhlédnutí.
   Když je nastavené Floppy, pošle se každé zhlédnutí zvlášť i tam (`floppy.py`). Každý cíl má vlastní
   značku (`trakt_synced_at`, `floppy_status`), takže chyba jednoho neznamená dvojí zápis do druhého.
   Floppy: dočasná chyba (síť, 5xx, token) = zkusí se příště; odmítnutí (400/404/409) = `floppy_status='rejected'`
   s odpovědí v `floppy_note`, zhlédnutí jinak pokračuje. Služby v `floppy.skip_services` dostanou `skipped`.
   Ve zkušebním režimu se tento krok přeskočí.

Chyba jedné služby neshodí ostatní; výsledek každého běhu se uloží do `kv['runs']` a stav služby do
`kv['service:<služba>']`, odkud je čte webové rozhraní.

## Služby bez historie

Apple TV+, Oneplay a Prima+ ukazují jen řadu „Pokračovat ve sledování“. `ContinueWatchingAdapter` si při každém běhu
uloží snímek té řady (tabulka `snapshots`) a z rozdílu proti minulému odvodí dokoukané:

* průběh dlaždice ≥ práh,
* dlaždice zmizela a minule měla ≥ 60 % (`disappear_threshold`),
* u seriálu se objevil vyšší díl stejného seriálu, takže předchozí je dokoukaný.

## Kdy se co spouští

| Spouštěč | Co |
|---|---|
| noční kontrola (`nightly_at`) | všechny zapnuté a implementované služby |
| `interval_minutes` > 0 | jen ta služba, pravidelně (typicky Plex) |
| HA webhook | služba podle aplikace na Apple TV, po `sync_delay_seconds` |
| web / `POST /sync/...` / CLI | ručně |

Každá služba má zámek, takže dva běhy téže služby se nepotkají.

## Úložiště

Vše je v `data/`:

```
data/
  config.yaml           nastavení (mění se i z webu)
  scrobbler.sqlite3     events, snapshots, match_cache, kv (Trakt token, stav běhů, zprávy z HA)
  state/<služba>.json   uložené přihlášení Playwrightu
  discovery/<služba>/   výstupy discover pro ladění parserů
```

## Přidání nové služby

1. Nový soubor v `scrobbler/adapters/`, třída dědí z `Adapter` (má historii) nebo
   `ContinueWatchingAdapter` (jen rozkoukané, stačí `home_url` a `extract_tiles`).
2. Zapsat ji do `ADAPTERS` v `pipeline.py` (pro `oneplay` a `primaplus` už tam jsou, stačí vytvořit soubor
   s třídou `OneplayAdapter` / `PrimaPlusAdapter`).
3. Výchozí volby do `DEFAULT_SERVICES` a mapování aplikace do `DEFAULT_HA_APP_MAP` v `config.py`.

Rozhraní si novou službu najde samo.
