# Bezpieczne przetwarzanie plików (B3, B4, C4)

Decyzja z 2026-12-31.

## Limity wejścia

- Upload biblioteki: 50 MiB, audio do transkrypcji: 15 MiB. Żądanie jest odrzucane (413) po `Content-Length` albo w trakcie czytania strumienia, przed zapisaniem całości przez parser multipart. Narzut formularza: 64 KiB.
- Pliki DOCX i PPTX: najwyżej 2048 wpisów i 128 MiB po rozpakowaniu, 8 MiB na część XML i 32 MiB XML łącznie (rozpoznawane po treści, rozmiary liczone przy faktycznej dekompresji), tylko `stored` i `deflate`. Przekroczenie daje 413.
- PDF: strumień po dekompresji (Flate, LZW, RunLength, ASCII85) do 8 MiB, łącznie 64 MiB na dokument (413). To obejście braku limitów w pypdf 5; po aktualizacji pypdf sprawdź, czy testy dekoderów nadal przechodzą.
- Audio z KIE: strumień z limitem, bez kompresji transportowej.

## Zapis i usuwanie obiektów

1. Przed zapisem osobna transakcja dodaje wpis do `file_cleanup` (termin za 5 minut).
2. Transakcja żądania blokuje ten wpis, a dopiero potem zapisuje obiekt. Blokada trwa do commit albo rollback.
3. Usunięcie pliku, projektu lub wszystkich materiałów usuwa rekord i dopisuje zamiar w tej samej transakcji. Obiekt znika później (zwykle w ciągu 30 s).
4. Pętla w procesie API co 30 s bierze do 50 należnych wpisów (`FOR UPDATE SKIP LOCKED`). Obiekt kasuje tylko wtedy, gdy żaden rekord `file_assets` go nie używa. Błąd magazynu odkłada wpis o minutę. Kasowanie brakującego obiektu jest sukcesem.

Błąd commit nie jest traktowany jako dowód rollbacku: o losie obiektu decyduje stan bazy widoczny po zwolnieniu blokady.

Usunięcie konta pozostaje synchroniczne i fail-closed: błąd magazynu przerywa operację przed usunięciem logowania i profilu.

Zaległości: `SELECT storage_key, due_at FROM file_cleanup ORDER BY due_at;`

## Pula robocza

Parsowanie, konwersje i składanie dokumentów działają w wątkach z limitem 2 równoczesnych zadań na proces. Do wątków nie trafia sesja ORM.

## Wdrożenie

Migracja 020 tylko dodaje tabelę. Przy wycofaniu aplikacji zachowaj tabelę i plik migracji `020_file_cleanup.py` (cofnij sam kod): starszy obraz bez tego pliku nie przejdzie `alembic upgrade head` przy starcie. Bez pętli sprzątającej zaległe usunięcia czekają.

[Przepływ sprzątania](cleanup.html) · [Źródło Archify](candidate.json)
