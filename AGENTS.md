# Prep świata Foundry

Pracujesz w katalogu tego narzędzia. Dostajesz listę rzeczy do przygotowania (NPC, przedmioty, handouty). Robisz je po jednej, w kolejności z listy.

## Na start każdej sesji pracy

1. `uv run prep doctor`. Jeśli nie `ok`, zatrzymaj się i zgłoś komunikat. Nie próbuj uruchamiać Foundry ani świata.
2. Przeczytaj `content/PROGRESS.md`, żeby nie robić drugi raz tego, co już jest. Jeśli pliku nie ma, załóż go przy pierwszej pozycji.

## Dla każdej pozycji z listy

1. `uv run prep list <Actor|Item|JournalEntry|Scene>` i sprawdź, czy taka rzecz już nie istnieje pod podobną nazwą. Jeśli istnieje, a nie ma jej pliku w `content/`, zapytaj, zamiast tworzyć drugą.
2. Jeśli nie znasz pól typu: `uv run prep schema Actor npc` (albo `Item weapon`, `JournalEntryPage text`, `Scene base`). Używaj tylko kluczy, które tam są. Nazwy umiejętności to klucze z `system.skills`, np. `alertness`, `firearms`, `heavy_machiner`.
3. Napisz plik: aktorzy w `content/actors/`, przedmioty świata w `content/items/`, handouty w `content/journal/`, sceny w `content/scenes/`. Nazwa pliku: krótka, małe litery, myślniki, np. `marek-wilk.json`. Format jak w `examples/`.
4. `uv run prep check <plik>`. Popraw błędy, aż będzie `ok`. `check` nie zmienia pliku. Brakujące `_id` (`missingIds`) są w porządku, dopisze je `apply`.
5. `uv run prep apply <plik>`. Patrz na `status`:
   - `ok`: dalej.
   - `partial`: puść `apply` tego samego pliku jeszcze raz. Jeśli znowu `partial`, zatrzymaj się i zgłoś.
   - `incomplete`: przeczytaj `reason` i `mismatches`. Literówkę w nazwie pola popraw w pliku i puść `apply` jeszcze raz. `missingSystemItem` albo `duplicateSystemItem`: zatrzymaj się i zgłoś, nie poprawiaj ręcznie.
   - `error`: popraw plik według komunikatu.
6. `uv run prep get <plik>` i sprawdź, że w świecie jest to, co miało być.
7. Dopisz linię do `content/PROGRESS.md`: data, plik, nazwa, UUID, status.

## Zasady

- Jeden plik to jeden dokument. Poprawki robisz w tym samym pliku i puszczasz `apply` jeszcze raz.
- Zapis działa w trybie merge. Pole, którego nie ma w pliku, zostaje w świecie bez zmian. Usunięcie pola z pliku niczego nie kasuje. Żeby wyczyścić pole, wpisz pustą wartość (`""`, `0`, `false`). Usunięcie przedmiotu z `items` nie usuwa go z aktora.
- Nie zmieniaj ani nie usuwaj `_id` w plikach. Dopisuje je `apply`.
- Niczego nie kasujesz w świecie. Narzędzie nie ma takiej komendy i tak ma zostać.
- Pliki obrazów wysyła `apply` przez upload Foundry. Nie edytujesz katalogu danych świata ręcznie i nigdy nie edytujesz plików `.ldb`, `.log`, `MANIFEST`.
- Jeśli `apply` zgłasza zalogowanych graczy, przerywasz. W trakcie sesji nie pracujesz. Jeśli zgłasza zalogowanego innego GM, pytasz, czy możesz użyć `--allow-gm`.
- Nie wpisujesz do `items` przedmiotów, które dodaje system: „Unarmed Attack” u agenta, „Vehicle Frame” u pojazdu. Pojawią się same.
- Nie podawaj `img` dla przedmiotów świata, system dobierze ikonę. Obrazy portretów i handoutów kładziesz w `content/assets/`, w danych ścieżka `prep/...`.
- Pola `notes`, `description`, `handlerNotes` i treść stron dziennika to HTML (`<p>…</p>`).
- Statystyki Delta Green: wartości 3–18. Umiejętności: 0–99. Pochodne (`health.max`, `wp.max`, `sanity.max`) liczy system, nie wpisuj ich.
- Handout to `JournalEntry` ze stronami `text` albo `image`. Typów stron Monk's Enhanced Journal nie używasz, dopóki nie zostaną dodane do tej instrukcji.
- Scenę (`Scene`) robisz tylko wtedy, gdy lista wprost nazywa pozycję sceną („scena”, „Scene”). Obraz bez takiego słowa, także mapa czy zdjęcie miejsca, to handout `JournalEntry` ze stroną `image`. Gdy nie wiesz, czy to scena, czy handout, pytasz.
- Scena w pliku to tło i ustawienia sceny, format jak w `examples/scene.json`: `name`, opcjonalnie `navName`, `navigation`, `padding`, i dokładnie jeden poziom w `levels` z `background.src` (`prep/...`, obraz w `content/assets/`). Ściany, światła, tokeny, notatki, kafelki, regiony, dźwięki i rysunki GM robi ręcznie w Foundry: nie wpisujesz ich, `check` je odrzuci. `width` i `height` pomiń, dopisze je `apply` z wymiarów obrazu. `thumb` też pomiń.
- Każda scena dostaje, jak we wzorze, `grid.type: 0`, `tokenVision: false`, `fog.mode: 0` i `ownership.default: 2`. Domyślne wartości Foundry są pod mapę do walki: siatka na obrazie, wizja tokenów i mgła zasłaniają tło, a gracze nie widzą sceny w nawigacji. Inne wartości wpisujesz tylko wtedy, gdy lista mówi, że to mapa do walki.
- Gdy coś jest niejasne w liście (statystyki, kto jest kim), pytasz, zamiast zgadywać.
