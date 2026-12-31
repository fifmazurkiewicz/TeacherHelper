# ADR: zadania w tle w procesie web service

**Data:** 2026-08-28  
**Status:** zaakceptowany

## Kontekst

Ciężkie narzędzia czatu (grafika, muzyka, PPTX) mogą przekraczać timeout HTTP. Render Background Worker kosztuje od $7/mc.

## Decyzja

- Tabela `generation_jobs` w Postgresie.
- `POST /v1/chat` → **202** `{ job_id }`; wykonanie jako zadanie w tle w **tym samym procesie** uvicorn.
- `GET /v1/jobs/{id}` — status i wynik; frontend odpytuje do `done`.
- Jedno aktywne zadanie czatu na rozmowę: `SELECT … FOR UPDATE` na wierszu rozmowy + unikalny indeks częściowy `uq_generation_jobs_one_active_chat` (migracja `014`). Równoległy drugi `POST /v1/chat` → 409.

## Uzasadnienie

- Brak płatnego workera na Render Free.
- Odpytywanie statusu utrzymuje instancję wybudzoną (cold start).
- Użytkownik może zamknąć kartę i wrócić po wynik (W4).

## Konsekwencje

- Przy wielu równoległych zadaniach 512 MB RAM może być wąskim gardłem — strumieniowanie do Storage, bez buforowania całych plików.
- Osobny worker pozostaje opcją skalowania w przyszłości.

## Delta 2026-09-06 — CAS + reaper + jedna aktywna job

**ADDED**

- `claim_job_running`: `UPDATE … WHERE id = ? AND status = 'pending'` (CAS). Runner kończy pracę, jeśli claim się nie uda (już `running`/`done`/`error`).
- `conversation_has_active_chat_job`: `POST /v1/chat` zwraca **409** z istniejącym `job_id`, gdy rozmowa ma job `pending`/`running`.
- Wyścig dwóch równoległych POST: `SELECT conversations … FOR UPDATE` przed check+create + indeks `uq_generation_jobs_one_active_chat` (Alembic `014`); `IntegrityError` → 409.
- `reap_stale_running_jobs(max_age_minutes=15)`: `running` ze starym `updated_at` → `error` (polski komunikat). Wywołanie przy starcie aplikacji (lifespan) oraz przed utworzeniem nowej job.

**WHY**

- Podwójny runner albo odświeżenie karty mogło odpalić KIE/Lyria drugi raz.
- Job zostawiona w `running` po crashu procesu blokowała rozmowę bez limitu czasu.

## 2026-12-31 — odzyskiwanie rozmów po przerwaniu zadania (B1)

- Proces sprawdza zadania również co minutę, nawet gdy użytkownik tylko odpytuje o wynik. Po ponad 5 minutach w stanie `pending` lub ponad 15 minutach bez aktywności w stanie `running` zadanie przechodzi do `error`. Proces nie wznawia płatnej pracy.
- Po przejęciu zadania runner odświeża `updated_at` co minutę w osobnej transakcji, dopóki trwa wykonanie i status to `running`. Próg mierzy brak sygnału życia procesu. Nie ogranicza czasu pracy dostawcy.
- Odpowiedź i zmiany w rozmowie są zatwierdzane razem z przejściem `running → done`. Jeśli wygaszenie wygra wyścig, runner wycofuje transakcję. Koszty wywołań czatu zapisuje niezależnie w `llm_usage_log`. Obie krótkie operacje (sygnał życia i rozliczenie) wymagają wolnego połączenia z bazą.
