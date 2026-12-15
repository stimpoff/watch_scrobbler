# Webové rozhraní

Běží na `http://<server>:8765`. Když je nastavené `UI_PASSWORD`, prohlížeč se zeptá na heslo
(uživatelské jméno je libovolné). Během synchronizace se stránka každých 10 s sama obnoví.

## Přehled `/`

* **Dlaždice:** kolik zhlédnutí je v Traktu, kolik za posledních 7 dní, kolik čeká ke kontrole,
  kolik čeká na párování nebo zápis a kolik je rozkoukaných pod prahem.
* **Služby:** barevná tečka (zelená = poslední běh OK, červená = chyba, oranžová = ještě neběželo),
  stav přihlášení, kdy služba naposledy běžela a kolik z ní je v Traktu.
* **Trakt:** jestli je přihlášený, pod jakým uživatelem a do kdy platí token.
* **Plán:** kdy proběhne noční kontrola, práh dokoukání.
* **Klíče a tokeny:** které proměnné prostředí jsou nastavené (hodnoty se neukazují).
* **Poslední zhlédnutí a běhy.**
* Tlačítka **Synchronizovat vše** a **Spárovat čekající** (zkusí TMDB znovu pro stav „čeká na párování“).

## Zhlédnutí `/events`

Všechny záznamy s filtrem podle stavu, služby a názvu. Stavy:

| Stav | Význam |
|---|---|
| nedokoukáno | průběh pod prahem, při dalším běhu se může posunout |
| čeká na párování | dokoukáno, ještě nemá TMDB id |
| ke kontrole | párování nebylo jisté, čeká na ruční rozhodnutí |
| spárováno | má TMDB id, při dalším běhu se zapíše do Traktu |
| v Traktu | zapsáno |
| zahozeno | ručně vyřazeno, už se nikdy nezapíše |

Akce u řádku: **dokoukáno** (zapsat i nedokoukané), **znovu spárovat**, **poslat znovu** (u zapsaných),
**zahodit**. Klik na název otevře detail se surovými daty ze služby a poznámkou z párování.

## Ke kontrole `/review`

Zhlédnutí, kde si párování nebylo jisté (nízké skóre, dva stejně pojmenované tituly, chybějící číslo dílu).
U každého je seznam kandidátů z TMDB se skóre:

* u filmu stačí kliknout **tohle**,
* jinak zadat TMDB id ručně (číslo z adresy `themoviedb.org/movie/603` nebo `/tv/1399`), u dílu i řadu a díl.

Se zaškrtnutým **zapamatovat** se párování uloží a příště se stejný název spáruje sám.
**Zapsat vyřešené do Traktu** pošle spárované hned, nemusíš čekat na další běh.

## Služby `/services`

Pro každou službu poslední běh, chybu, počet záznamů, interval a stav přihlášení
(kdy bylo uloženo a orientačně kdy vyprší cookies). Tlačítka:

* **Synchronizovat** spustí kolo jen té služby,
* **Discovery** uloží všechna JSON data, která stránka služby načte, do `data/discovery/<služba>/`.
  Hodí se, když služba změní API a parser přestane nacházet data.
* **Nahrát cookies z prohlížeče** (Netflix, HBO Max, Apple TV+): soubor cookies.txt nebo JSON
  vyexportovaný z běžného prohlížeče se převede na uložené přihlášení. Postup je v README.
* **Přihlásit se v prohlížeči na serveru** otevře stránku `/login` s obrazovkou Chromia
  v kontejneru; klikání a psaní se posílá do něj, **Uložit přihlášení** zapíše stav a okno zavře.

U služeb na principu „Pokračovat ve sledování“ je rozbalovací seznam rozkoukaných podle posledního snímku
a tlačítko **Smazat snímek** (příští běh začne načisto a nic se falešně „nedokouká“).

## Trakt `/trakt`

Stav aplikace a přihlášení, platnost tokenu, počet čekajících zápisů. **Přihlásit do Traktu** zobrazí kód
pro trakt.tv/activate a stránka čeká, dokud ho nepotvrdíš. Dál **Ověřit spojení**, **Zapsat čekající**
a **Odhlásit** (smaže token).

## Floppy `/floppy`

Jen když chceš zapisovat i do [Floppy](https://github.com/dannyvfilms/Floppy). Stav (adresa, token,
poslední ověření, kolik posláno, čeká a odmítnuto), **Ověřit spojení**, **Zapsat čekající** a
**Doposlat do Floppy** pro zhlédnutí z doby před zapnutím. Vpravo nastavení: zapnout/vypnout, adresa,
režim `play`/`mark`, služby, které se do Floppy neposílají, a ověřování HTTPS. Dole seznam
odmítnutých záznamů s odpovědí Floppy a tlačítkem **znovu do Floppy**. Detail zhlédnutí ukazuje
zvlášť, kdy odešlo do Traktu a kdy do Floppy.

## Párování `/cache`

Cache „název ze služby → TMDB id“. Ruční párování jsou nahoře. Smazáním záznamu se název příště
spáruje znovu, což se hodí, když se automatika jednou spletla.

## Běhy `/runs`

Posledních 100 běhů: kdy, která služba, co ho spustilo (noční, interval, web, HA, webhook, CLI),
kolik položek služba vrátila, kolik bylo nových, spárovaných, ke kontrole a zapsaných, jak dlouho to trvalo
a případná chyba. Pod tím posledních 50 zpráv z Home Assistantu.

## Nastavení `/settings`

Ukládá se do `config.yaml` v datové složce a platí hned, bez restartu.

* práh dokoukání, chování při neznámém průběhu, kolik dní zpět importovat při prvním běhu,
* zkušební režim,
* čas noční kontroly, časové pásmo, jazyk a region pro TMDB, adresa Plexu,
* zapnutí služeb a interval (0 = jen noční běh a podnět z HA),
* mapování aplikací z HA (`app_id`/`app_name` → služba) jako YAML.

Tajné hodnoty (tokeny, hesla) se v rozhraní jen ukazují jako nastavené / chybí a mění se v proměnných prostředí.
Další volby služeb (`pages`, `account_id`, `sync_delay_seconds`, `extra_paths`) se píšou rovnou do
`config.yaml` a uložení z rozhraní je zachová.
