# ✈️ Skaner tanich lotów

Co kilka godzin przeszukuje **11 źródeł** – polskie i zagraniczne czartery, tanie linie,
wyszukiwarki lotów łączonych i blogi z okazjami – i wysyła na Telegram tylko to, co mieści się
w Twoich limitach cen. Osobno **w jedną stronę**, osobno **w dwie strony**, a do tego
**podróże składane** z dwóch osobnych biletów (tam do Delhi, powrót z Bangkoku).

Wpisujesz kierunki i limity w jednym pliku ([watchlist.yaml](watchlist.yaml)), resztę robi skaner.

```text
💎 ➡️ W JEDNĄ STRONĘ · Tajlandia od 640 zł
Twój limit 1 000 zł

💎 640 zł · Warszawa (WAW) → Bangkok (BKK), Tajlandia
📅 niedz 24.01.2027 09:45
⏱ 18 h · 2 przesiadki · self-transfer
🛫 WAW → MXP → DEL → BKK
✈️ Wizz Air, IndiGo · Kiwi.com (wyszukiwarka)
🏷 36% poniżej Twojego limitu
🔗 Zobacz ofertę
```

Pierwsza linia mówi wszystko już w podglądzie powiadomienia: typ lotu, kierunek, cena.
Diament 💎 dostają oferty co najmniej 30% poniżej Twojego limitu.

## Szybki start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # wpisz TELEGRAM_TOKEN i CHAT_ID
```

```bash
python -m flight_scanner --dry-run        # pokaż, co by poszło – nic nie wysyła
python -m flight_scanner --test-telegram  # sprawdź połączenie z Telegramem
python -m flight_scanner                  # pełny przebieg z powiadomieniami
```

Przydatne przełączniki:

| Przełącznik | Co robi |
|---|---|
| `--dry-run` | Wypisuje wiadomości na ekran, nic nie wysyła i nie zapisuje pamięci. |
| `--sources kiwi,rainbow` | Uruchamia tylko wskazane źródła. |
| `--list-sources` | Lista dostępnych źródeł. |
| `--watchlist plik.yaml` | Inna watchlista niż domyślna. |
| `--workers 1` | Źródła po kolei zamiast równolegle (domyślnie 4 naraz). |
| `-v` | Szczegółowe logi. |

Pełny przebieg wszystkich źródeł trwa około 5 minut (wyszukiwarki lotów łączonych odpowiadają wolno).

## Watchlista – czego szukać

Wszystko ustawiasz w [watchlist.yaml](watchlist.yaml); plik ma komentarze przy każdej opcji.

```yaml
origins: [WAW, KRK, KTW, GDN, WRO, POZ]     # skąd latasz
nearby_origins: [BER, PRG, VIE, BUD]        # "po sąsiedzku" – musi być wyraźnie taniej

destinations:
  - name: Tajlandia
    airports: [BKK, HKT, KBV]
    one_way_max: 1300        # limit w jedną stronę (PLN za osobę)
    round_trip_max: 2400     # limit w dwie strony

search:
  days_from: 3               # okno dat wylotu
  days_to: 120
  round_trip_nights: [7, 28]
  max_stops: 3               # loty łączone mile widziane
  max_duration_hours: 48
```

- **Tylko w jedną stronę?** Usuń `round_trip_max` przy kierunku albo ustaw `search.round_trip: false`.
- **Kody miast** działają: `TYO`, `NYC`, `LON`; `WAW` obejmuje też Modlin, `BKK` – oba lotniska Bangkoku.
- **Lotniska „po sąsiedzku”**: oferta z Berlina czy Wiednia przejdzie tylko, jeśli jest
  o `search.nearby_discount_pln` (domyślnie 150 zł) tańsza od limitu – w końcu trzeba tam dojechać.
- **Kierunek może być workiem lotnisk**: wpis „Azja – inne” z dziesięcioma lotniskami
  i jednym limitem łapie cokolwiek taniego w regionie.
- **Radar** (`charter_radar`): łapie tanie loty na kierunki, których nie ma na liście.
  Na dalekie regiony każdy rodzaj lotu, na bliskie (`NEAR` – Egipt, Turcja, Kanary; `EUROPE`)
  **wyłącznie czartery**, bo zwykłe loty tam każdy znajdzie sam. Z `all_charters: true`
  skaner zbiera wszystkie czartery – widać je w zakładce Czartery na stronie.
- **Trasy z powrotem z innego miasta** (`trips`): np. przylot do Delhi, powrót z Katmandu,
  razem do 2000 zł. Lotniska trasy muszą być też na liście kierunków.
- **Podróże składane** (`search.combine_one_ways`): skaner szuka też lotów powrotnych
  i łączy lot tam z osobnym lotem z powrotem – także z innego miasta tego samego kierunku.
  Alert przychodzi, gdy oba bilety razem mieszczą się w `round_trip_max`. Przejazd między
  miastami organizujesz sam.

## Źródła

| Klucz | Co to jest | W jedną | W dwie | Uwagi |
|---|---|:-:|:-:|---|
| `rainbow` | Czartery Rainbow (r.pl) | ✅ | ✅ | pełny rozkład lotów na dalekie kierunki |
| `itaka` | Czartery Itaka | ✅ | ✅ | |
| `tui` | Czartery TUI Polska | – | ✅ | wyszukiwarka TUI podaje tylko loty w dwie strony |
| `tuifly` | TUI fly – Holandia, Belgia, Niemcy | ✅ | – | zagraniczne czartery, ceny w EUR |
| `corendon` | Corendon Airlines | ✅ | – | głównie Turcja i Egipt z Niemiec/Holandii |
| `airarabia` | Air Arabia | ✅ | – | Polska → Emiraty i dalej do Azji z jedną przesiadką |
| `wizzair` | Wizz Air | ✅ | – | najtańsze loty z polskich baz |
| `ryanair` | Ryanair | ✅ | ✅ | tylko kierunki w Europie i okolicach |
| `kiwi` | Kiwi.com | ✅ | ✅ | **loty łączone** różnych linii (self-transfer) |
| `skiplagged` | Skiplagged | ✅ | – | drugie spojrzenie na loty łączone |
| `deal_feeds` | 12 blogów z okazjami | – | – | Fly4free, Pepper, Mleczne Podróże, Wakacyjni Piraci, TravelFree, Travel-Dealz, Secret Flying, mydealz, czeskie Honzovy letenky i Cestujlevne |

Każde źródło włączasz i wyłączasz w sekcji `sources` watchlisty. Żadne nie wymaga klucza API.

Czego tu **nie ma** i dlaczego: Skyscanner, Kayak, eSky, Condor, Eurowings, Coral Travel i Enter Air
blokują automatyczne zapytania; stare API Kiwi (Tequila) jest dziś tylko na zaproszenie –
skaner korzysta z publicznego serwera MCP Kiwi.

## Jak działa

```text
źródła (11) ──► ocena okazji ──► usuwanie duplikatów ──► pamięć ──► Telegram
                 limity z watchlisty   ten sam lot z kilku     co już       w jedną / w dwie /
                 + radar dalekich      źródeł = jedna oferta   wysłano      blogi
```

1. **Źródła** (`flight_scanner/sources/`) pobierają dane równolegle; awaria jednego nie zatrzymuje reszty.
2. **Ocena** (`core/matcher.py`): cena w PLN (kursy NBP), limit kierunku, liczba przesiadek,
   czas podróży, długość pobytu. Limit to Twoja własna poprzeczka – nie „średnia rynkowa”.
3. **Pamięć** (`core/state.py`, plik `state/seen.json`): ten sam lot nie przychodzi drugi raz –
   chyba że stanieje o `alerts.price_drop_percent` %. Skaner pamięta też historię cen
   i dopisuje np. „najtaniej od 14 dni”.
4. **Telegram** (`notifiers/telegram_bot.py`): jedna wiadomość na kierunek i typ podróży,
   najtańsze oferty na górze, różne trasy przed kolejnymi terminami tej samej.
5. Gdy źródło nie odpowiada trzy przebiegi z rzędu, dostajesz o tym jedną wiadomość.

### Osobne kanały

Domyślnie wszystko idzie na jeden czat. W `.env` możesz rozdzielić powiadomienia na osobne
czaty (`TELEGRAM_CHAT_ID_ONE_WAY`, `..._ROUND_TRIP`, `..._POSTS`) albo wątki grupy-forum
(`TELEGRAM_THREAD_ID_...`).

## Automat – GitHub Actions

[.github/workflows/cron_scraper.yml](.github/workflows/cron_scraper.yml) uruchamia skaner co 3 godziny.
W ustawieniach repozytorium (*Settings → Secrets and variables → Actions*) dodaj sekrety
`TELEGRAM_TOKEN` i `CHAT_ID` (albo `TELEGRAM_BOT_TOKEN` i `TELEGRAM_CHAT_ID`).

Pamięć skanera jest przenoszona między przebiegami przez cache Actions. Z zakładki *Actions*
można też odpalić przebieg ręcznie, w tym w trybie podglądu.

## Strona z wynikami

Oprócz Telegrama skaner zapisuje stronę ze **wszystkimi** znalezionymi lotami – także tymi
powyżej limitów i spoza Twojej listy:

| Zakładka | Co pokazuje |
|---|---|
| Perełki | loty w Twoich limitach, najtańsze czartery z Polski, to, czemu najmniej brakuje do limitu |
| Czartery | wszystkie wolne miejsca w czarterach: z Polski i osobno z zagranicy |
| Moje kierunki | najtańszy lot w każdym kierunku na tle limitu |
| Wszystkie loty | wszystko, z filtrami: rodzaj lotu, skąd, dokąd, cena, przesiadki, szukanie |
| Poniżej typowej ceny | loty min. 15% tańsze od typowej ceny na dane lotnisko |
| Sklejki | podróże z dwóch osobnych biletów, także z powrotem z innego miasta |
| Blogi | świeże wpisy z serwisów z okazjami |

Lokalnie:

```bash
python -m flight_scanner --dry-run --site-dir site
```

i otwórz `site/index.html` w przeglądarce (plik jest samowystarczalny).

**W internecie (GitHub Pages, za darmo):** w repozytorium wejdź w *Settings → Pages* i jako
*Source* wybierz **GitHub Actions**. Od tej chwili każdy przebieg skanera (co 3 godziny)
odświeża stronę pod adresem `https://<login>.github.io/<repo>/`.

Trzeba wiedzieć:

- strona jest **publiczna** – widzi ją każdy, kto zna adres; są na niej tylko loty i ceny,
- dane pochodzą z ostatniego przebiegu, strona niczego nie wyszukuje na żywo,
- kierunki i limity zmieniasz w `watchlist.yaml` (da się to zrobić w przeglądarce na GitHubie).

## Testy

```bash
python -m pytest -q
```

Testy nie łączą się z siecią: źródła są sprawdzane na prawdziwych, przyciętych odpowiedziach
serwisów zapisanych w `tests/fixtures/`.

## Struktura

```text
watchlist.yaml              ← Twoje kierunki, limity, źródła
.env                        ← sekrety (token Telegrama)
flight_scanner/
├── main.py                 wiersz poleceń
├── config/                 ustawienia (.env) i watchlista (YAML)
├── core/
│   ├── engine.py           przebieg: źródła → okazje → powiadomienia
│   ├── matcher.py          czy oferta jest okazją
│   ├── state.py            pamięć: wysłane alerty, historia cen
│   ├── geo.py              lotniska, regiony, odmiana nazw
│   ├── currency.py         kursy NBP
│   └── fetcher.py          klient HTTP z ponowieniami i dławieniem
├── sources/                11 źródeł, każde w swoim pliku
├── notifiers/              Telegram
└── web/                    strona z wynikami (szablon + eksport danych)
tests/                      testy + nagrane odpowiedzi źródeł
```

### Dodanie nowego źródła

Nowy plik w `flight_scanner/sources/` z klasą dziedziczącą po `FlightSource`, która w `scan()`
zwraca `SourceResult` z listą `Offer`, i dopisanie jej do `SOURCE_CLASSES` w `sources/__init__.py`.
Reszta (ocena, duplikaty, powiadomienia) działa sama.

## Uwagi

- Źródła to nieoficjalne, publiczne interfejsy serwisów – mogą się zmienić bez zapowiedzi.
  Skaner odpytuje je oszczędnie (pauza między zapytaniami do tego samego serwisu).
- Ceny lotów łączonych (Kiwi, Skiplagged) to *self-transfer*: osobne bilety, bagaż odbierasz
  i nadajesz sam, a za spóźnioną przesiadkę nikt nie odpowiada. Zostaw sobie zapas czasu.
- Cena w powiadomieniu to cena z chwili skanu – przed zakupem sprawdź ją na stronie.
