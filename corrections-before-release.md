macOS
Nie widzę blokerów. Ścieżki są zbudowane na pathlib, w danych zawsze z / (as_posix()). Pliki są czytane i zapisywane jawnie jako UTF-8. Terminal działa w UTF-8. Testy jednostkowe przechodzą: 78 z 79. Jedyny nieudany test padł, bo w moim sandboxie nie było Chromium, to nie jest błąd kodu.

Dwie pułapki na macOS dotyczą sytuacji, gdy serwer Foundry stoi na Linuksie, czyli Forge albo VPS:

Wielkość liter. System plików na macOS (i na Windows) nie rozróżnia wielkości liter. check przepuści więc "src": "prep/Mapa.JPG", kiedy plik nazywa się mapa.jpg. Upload wyśle mapa.jpg, a na Linuksie obrazek się nie załaduje.
Polskie znaki w nazwach plików. macOS potrafi zapisać ściana.jpg w innej postaci Unicode (NFD) niż ta, którą zwykle ma tekst w JSON-ie (NFC). Lokalnie is_file() to przepuści, a na serwerze ścieżki nie będą się zgadzać. Dodatkowo indeks uploadu będzie wtedy wysyłał plik przy każdym apply.
Windows: od najpoważniejszego
Kodowanie stdout i stderr. Tu może być awaria. Gdy wyjście idzie przez potok, Python 3.12 na Windows koduje je stroną kodową systemu, a nie UTF-8. Potok to sytuacja, w której wynik przechwytuje asystent AI, przekierowanie do pliku, a często też Git Bash (mintty). Sprawdziłem to:

Na Windows z angielską stroną kodową (cp1252) sam tekst „Nie udało się” wywala UnicodeEncodeError. Komunikaty CLI są po polsku, więc program pada na pierwszym log() albo emit().
Na polskim Windows (cp1250) komunikaty przejdą. Program padnie jednak, gdy get albo list wypisze nazwę lub HTML z cyrylicą albo innymi znakami spoza cp1250. Asystent dostaje wtedy bajty cp1250 i odczytuje je jako krzaczki.
Poprawka: na początku main() wywołać sys.stdout.reconfigure(encoding="utf-8") i to samo dla stderr. Alternatywa to ustawienie PYTHONUTF8=1. Python 3.15 ma mieć tryb UTF-8 domyślnie, ale projekt dopuszcza 3.12, więc nie można na tym polegać.

Wzorce plików (*.json) poza Git Bash. README słusznie wymaga Git Bash. Asystenci na Windows, także Cursor, domyślnie używają PowerShella, a ten nie rozwija content/items/*.json. Narzędzie dostaje wtedy dosłowną ścieżkę z gwiazdką i zgłasza „Niepoprawny JSON”. Poprawka: rozwijać takie wzorce w Pythonie modułem glob, gdy ścieżka nie istnieje.

BOM w plikach JSON. PowerShell 5 (Set-Content -Encoding UTF8, Out-File) i część edytorów dopisuje znacznik BOM na początku pliku. json.loads odrzuca wtedy plik z błędem „Unexpected UTF-8 BOM”. Komunikat jest przynajmniej czytelny. Poprawka: czytać kodowaniem utf-8-sig. .env z BOM jest w porządku, python-dotenv sobie z nim radzi, sprawdziłem.

Końce linii. Większość jest obsłużona:

Path.write_text bez newline="\n" zapisuje na Windows CRLF, więc każdy apply zmienia końce linii w plikach z content/. Nic to nie psuje, ale robi szum w diffach.
Git for Windows z core.autocrlf=true zamieni końce linii w foundry_page.js na CRLF. Parser sekcji to wytrzyma (\s*$ w regexie i uniwersalne końce linii w read_text).
Brakuje .gitattributes, który przypiąłby LF i oznaczył *.png jako binarne.
Backslashe w ścieżkach prep\.... Asystent na Windows może wpisać do JSON-a prep\handouts\list.jpg. iter_prep_refs szuka tylko prefiksu prep/, więc taka ścieżka w ogóle nie jest sprawdzana. Trafi do Foundry i obrazek się nie załaduje. Warto, żeby check odrzucał backslash w ścieżce obrazu. Sama logika ścieżek po stronie Pythona jest bezpieczna: resolve_prep_ref blokuje .. i C:/..., sprawdziłem na PureWindowsPath.

os.replace na Windows. Antywirus, OneDrive albo indeksowanie potrafią na chwilę zablokować plik i wtedy zapis kończy się PermissionError. W prepare_apply_paths ten błąd jest złapany. W save_upload_index nie jest, więc w środku uploadu poleci traceback. Ponowne uruchomienie to naprawia.

Polecenie icacls w README. Zapis "$env:USERNAME:(R,W)" to w PowerShellu najpewniej błąd składni: dwukropek po nazwie zmiennej jest interpretowany jako jej część. Powinno być "${env:USERNAME}:(R,W)". Nie uruchamiałem tego na Windows.

To, co działa poprawnie na obu systemach: Playwright z Chromium headless (pętla zdarzeń Proactor na Windows obsługuje podprocesy), nazwy artefaktów bez dwukropków, ścieżki wysyłane do Foundry zawsze z /, .env z CRLF i z BOM.

Do poprawy przed testem na Windows
Najważniejsze są dwie poprawki: UTF-8 na stdout i stderr oraz rozwijanie wzorców *.json w Pythonie. Bez nich narzędzie na Windows często po prostu nie zadziała. Pozostałe poprawki są tanie i pojedynczo mało ryzykowne:

czytanie JSON-a kodowaniem utf-8-sig, zapis z newline="\n";
odrzucanie w check ścieżek z \ oraz takich, które różnią się od pliku tylko wielkością liter albo postacią Unicode;
dodanie .gitattributes;
poprawka icacls w README.
Na koniec warto raz uruchomić smoke na prawdziwym Windows, z wyjściem przekierowanym do pliku, i dodać test na podkatalog w content/assets/. Mogę wprowadzić te poprawki razem z testami jednostkowymi.

Trzy zdania wyżej są za mocne:

Indeks uploadu nie wysyła pliku przy każdym apply tylko dlatego, że JSON ma NFC, a dysk NFD. Klucz indeksu bierze się z przejścia po katalogu, nie ze stringa w JSON-ie. Ponowne wysyłanie jest wtedy, gdy serwer odda inną postać nazwy niż ta z dysku. Rozjazd JSON-a z plikiem i tak zostawia obrazek nierozwiązany na Linuksie.
„Każdy apply” nie przepisuje końców linii. Zapis jest tylko przy dopisywaniu _id albo wymiarów sceny. content/ i artifacts/ są w .gitignore, więc diff tego repozytorium milczy. newline="\n" zostaje, dla ludzi, którzy wersjonują własne pliki prepu.
Ponowna próba w write_json_atomic (os.replace, PermissionError) należy do tanich poprawek. Wypadła z listy na końcu. Plik na serwerze już jest, kolejne apply tylko dopisuje indeks.

Do implementacji, obok listy:

Porównanie wielkości liter i NFC/NFD ma iść po nazwie z listy katalogu. Path.resolve() zostawia pisownię z JSON-a, więc porównanie rozwiązanej ścieżki ze stringiem różnicy nie pokaże.
Po reconfigure trzy testy subprocess (--help, generate, doctor) potrzebują encoding="utf-8". Mają text=True. Na Windowsie rodzic odczyta polski stderr stroną ANSI i asercja na „Plik już istnieje” nie zobaczy zdania.
Test podkatalogu assetów już jest: handouty/list.png sprawdza prep/handouty/list.png. Nowy test jest potrzebny dla wielkości liter, NFC/NFD i odrzucenia backslasha.
normalize_remote_path może zamieniać \ na /. Dokumentacja FilePickera pokazuje slash także dla hosta Windows. To tanie utwardzenie cache, nie bloker. Nie potwierdziłem, że Foundry w ogóle oddaje backslash.

Język przy udostępnieniu poza PL

Jedna angielska wersja komunikatów, po poprawce UTF-8. Drugi język w czasie działania, i język klawiatury jako przełącznik, zostają poza tym wydaniem.

UTF-8 i tak jest obowiązkowe. list i get drukują JSON z ensure_ascii=False, więc „Łukasz” wychodzi na stdout niezależnie od języka zdań. Angielskie komunikaty zdejmują awarię tylko z własnych tekstów narzędzia na cp1252. Nazwy, HTML i ścieżki plików zostają.

Układ klawiatury nie jest językiem użytkownika. Polski układ przy angielskim Windowsie (cp1252) włączyłby polskie zdania dokładnie tam, gdzie ł i ę wywalają program. Asystent nie ma klawiatury. Treść świata bywa po polsku przy angielskim systemie.

Statusy, na których stoi asystent, już są językowe neutralnie: ok, partial, incomplete, missingSystemItem. Drugi katalog zdań oznacza każdy nowy błąd w dwóch kopiach i testy, które dziś porównują konkretne polskie zdania. Gdyby polski wrócił później, to jawny PREP_LANG albo --lang, domyślnie angielski. Język interfejsu systemu też jest zły sygnał, bo Cursor na polskim Windowsie mówiłby po polsku do kogoś, kto czyta README po angielsku.