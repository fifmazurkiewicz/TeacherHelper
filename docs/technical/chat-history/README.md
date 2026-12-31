# Przyrostowa historia czatu (C5, C8)

Decyzja z 2026-12-31. [Przebieg tury](turn.html) · [źródło Archify](candidate.json)

## API

Parametry są opcjonalne. Bez nich odpowiedzi są takie jak wcześniej (pełne listy rosnąco dla wiadomości, malejąco po `updated_at` dla rozmów).

| Endpoint | Parametry |
| --- | --- |
| `GET /v1/conversations` | `limit` 1–200; kursor `before_updated_at` + `before_id` (oba albo żaden) |
| `GET /v1/conversations/{id}/messages` | `limit` 1–200 (najnowsze); `before=<id>` starsze; `after=<id>` przyrost. Obcy kursor: 400 |

`POST /v1/chat` nadal przyjmuje `history` od starszego frontendu (używane tylko przy wątku bez zapisanej historii), ale nie zapisuje go w zadaniu. Nowy frontend go nie wysyła.

## Zgodność przy wdrożeniu

Vercel i Render wdrażają się osobno. Starszy frontend nie podaje `limit`, więc dostaje całość. Nowy frontend ze starszym backendem dostaje całe listy, scala je po `id` i nie zapętla stronicowania.

## Kontekst modelu i baza

- Model dostaje zapisane podsumowanie i wiadomości od miejsca, do którego ono sięga. Treść objętych wiadomości nie jest pobierana. O długości wątku decydują `COUNT` i suma długości w SQL (bez dopisków o plikach, wcześniej wliczanych do progu `chat_context_max_chars`).
- Transakcja jest zamykana przed podsumowaniem i przed pierwszym wywołaniem orchestratora. Podsumowanie zostaje zapisane także wtedy, gdy tura się nie powiedzie (jest już opłacone).
- Wywołania modułów w pętli narzędzi nadal trzymają transakcję: commit w środku rozbiłby atomowy zapis plików i odpowiedzi.
- Separacja i import KIE kończą transakcję przed oczekiwaniem, a właściciela pliku, projektu i zadania sprawdzają ponownie przy zapisie.
- Wywołania tekstowe OpenRouter dzielą jednego klienta HTTP na proces, zamykanego przy wyłączeniu. Embeddingi (poza zakresem RAG) bez zmian.
- Indeksów nie dodano (D1 wymaga pomiaru).
