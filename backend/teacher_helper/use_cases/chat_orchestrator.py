from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.budget import IMAGE_USD, reserve
from teacher_helper.infrastructure.db.file_cleanup import stage_object
from teacher_helper.infrastructure.db.file_ops import (
    category_for_module,
    index_file_content,
    load_attached_context,
    persist_export_as_new_file,
    semantic_search_chunks,
)
from teacher_helper.infrastructure.db.kie_tasks import existing_output, lock_generation, register_generation
from teacher_helper.infrastructure.db.llm_usage import (
    LangfuseTraceContext,
    billed_completion,
    record_langfuse_model_call_sync,
)
from teacher_helper.infrastructure.db.models import FileAssetORM, FileStatus, KieOutputORM, ProjectORM, UserORM
from teacher_helper.infrastructure.export import text_to_docx, text_to_pdf, text_to_pptx
from teacher_helper.infrastructure.file_workers import run_file_work
from teacher_helper.infrastructure.lyria_openrouter import OpenRouterLyriaMusicGenerator
from teacher_helper.infrastructure.music_kie import (
    KIE_STATUSES_WITH_POSSIBLE_AUDIO,
    KIE_TERMINAL_FAIL_STATUSES,
    audio_identity,
    download_audio_url,
    parse_task_record,
)
from teacher_helper.infrastructure.presentation_spec import (
    ensure_theme_persisted,
    extract_pptx_plain_text,
    normalize_presentation_spec,
    parse_presentation_json,
    pptx_to_spec,
    pptx_to_spec_and_images,
    spec_to_json_text,
    spec_to_pptx_bytes,
    spec_to_readable_plan_text,
)
from teacher_helper.infrastructure.storage.local import LocalStorage
from teacher_helper.infrastructure.text_extract import DocumentTooLarge
from teacher_helper.infrastructure.usage_limits import assert_user_within_monthly_cost_limit
from teacher_helper.infrastructure.web_search import format_hits_for_llm, run_web_search
from teacher_helper.security.resource_confirmation import (
    ACTION_DELETE_PROJECT,
    RESOURCE_PROJECT,
    create_project_creation_token,
    create_resource_confirmation_token,
)
from teacher_helper.use_cases.budget import BudgetExceeded
from teacher_helper.use_cases.ports import (
    ImageGeneratorPort,
    LlmClientPort,
    MusicGeneratorPort,
    MusicSubmitRequest,
    SoundGeneratorPort,
    ToolDefinition,
    VideoGeneratorPort,
)

logger = logging.getLogger(__name__)


def _tavily_enabled() -> bool:
    """Udostępnia ``search_web`` tylko po jawnym włączeniu i z kluczem Tavily."""
    settings = get_settings()
    return settings.web_search_enabled and bool((settings.tavily_api_key or "").strip())


# ---------------------------------------------------------------------------
# System prompt i definicje narzędzi
# ---------------------------------------------------------------------------

ORCHESTRATOR_SYSTEM_WITH_TAVILY = """\
Jesteś Asystentem Nauczyciela AI. Pomagasz polskim nauczycielom tworzyć materiały edukacyjne.

## Twoje narzędzia

Masz dostęp do narzędzi (tool calling). Używaj ich zamiast pisania JSON:

- **ask_clarification** — gdy brakuje informacji; przy **ogólnej** prośbie o materiał **najpierw** doprecyzuj (patrz „Doprecyzowanie…” i „Przedstawienia…”).
- **prepare_create_teacher_project** — przygotuj utworzenie folderu projektu (nazwa + opis). **Nie tworzy** projektu — użytkownik musi potwierdzić w aplikacji. Użyj, gdy użytkownik chce „zapisać paczkę”, folder z materiałami itd.
- **prepare_delete_teacher_project** — przygotuj usunięcie projektu (**project_id** UUID albo **project_name**). **Nie usuwa** — wymaga potwierdzenia użytkownika.
- **search_library_fragments** — wyszukaj w zindeksowanej bibliotece plików użytkownika (semantycznie). W bloku **„Katalogi użytkownika”** masz UUID i nazwy folderów — gdy rozmowa dotyczy tematu zgodnego z nazwą lub opisem katalogu, ogranicz wyszukiwanie przez **project_id** (preferowane) lub **project_name**. Gdy potrzebujesz przeszukać wszystko naraz — **entire_library: true**. Użyj, gdy pytanie dotyczy treści z materiałów w „Moje materiały”, albo gdy użytkownik wspomina temat powiązany z istniejącym folderem.
- **search_web** — wyszukaj **w internecie** (Tavily). Użyj przy **opracowaniu / pogłębianiu wiedzy**, faktach aktualnych, definicjach, gdy biblioteka nie wystarcza. W jednej turze wywołaj **przed** ``generate_study``. Gdy API nie jest skonfigurowane, krótko poinformuj użytkownika i nie podawaj szczegółowych faktów z pamięci jako rzekomych wyników wyszukiwania.
- **generate_study** — przygotuj **opracowanie edukacyjne, koncepcję lub inny materiał tekstowy** i **zapisz domyślnie jako estetycznie sformatowany DOCX** w bibliotece. Opieraj treść na bloku wyników ``search_web`` w kontekście; zamieść linki do stron z tych wyników (sekcja na końcu dokumentu). Gdy użytkownik chce materiały w **osobnym folderze**, w tej samej turze użyj **prepare_create_teacher_project** (nazwa np. „Opracowanie: …”) — po **potwierdzeniu** utworzenia folderu w UI pliki z kolejnych generacji trafią tam, jeśli rozmowa ma ustawiony aktywny katalog.
- **export_library_file** — zapisz kopię istniejącego pliku z biblioteki jako PDF, DOCX, TXT lub PPTX (podaj file_id UUID lub pomiń, by użyć ostatniego w tej turze). **Prezentację PPTX** możesz też przekonwertować na **PDF** (zapis w bibliotece) — w PDF widać głównie treść stron, nie „sztywny” układ z PowerPoint.
- **generate_scenario** — scenariusz przedstawienia.
- **generate_graphics** — grafika (plakat, ilustracja, scenografia) **wyłącznie przez OpenRouter** — domyślnie **Nano Banana 2**; język napisów na obrazie jak użytkownika (pole ``prompt_image`` w module). W ``.env``: ``OPENROUTER_IMAGE_MODEL``.
- **generate_video** — generuje wideo edukacyjne przez **Veo 3.1** (Google). Wywołaj **wyłącznie** po potwierdzeniu przez użytkownika — musisz najpierw zebrać pełne informacje i wywołać **request_video_confirmation**.
- **request_video_confirmation** — oblicza szacowany koszt wideo i prezentuje go użytkownikowi do zatwierdzenia. Wywołaj po zebraniu **wszystkich** szczegółów: postacie, opis sceny, zdarzenia, długość. **Nie wywołuj generate_video** zanim użytkownik nie potwierdzi.
- **generate_music** — piosenka / utwór: audio **KIE** (Suno) + opcjonalnie **OpenRouter Lyria (Gemini)**. Pole **target_duration_seconds** możesz podać jako **orientację** na długość (KIE / Lyria mają własne limity) — to **nie** przełącza na inny silnik. **SFX** (ptaki, plusk — nie piosenka) — tylko **generate_sound_effect**.
- **generate_sound_effect** — **krótki efekt / foley** (woda, ptaki, klik…) — **ElevenLabs** Text to Sound, **nie** pełna piosenka; w polu **description** podawaj **zwięzły opis dźwięku po angielsku** (sound design, np. *morning forest, birds quietly chirping, distant*) — to trafia wprost do API; w odpowiedzi użytkownikowi możesz pisać po polsku. Długość wg **duration_seconds** (do ``ELEVENLABS_SOUND_MAX_DURATION_SECONDS``). Wymaga ``ELEVENLABS_API_KEY``.
- **generate_poetry** — wiersz do recytacji.
- **generate_presentation** — nowa prezentacja: katalogowa treść, **PPTX** + plik planu w bibliotece; pole **include_agenda** (z **ask_clarification** o agendę na okładce, patrz sekcja „Prezentacje…”). Gdy wcześniej w **tej samej turze** wywołałeś **search_library_fragments**, **dokończ** turę wywołaniem **generate_presentation** (z **material_title** i ewent. **project_id**), żeby plik faktycznie powstał. Nie wywołuj, dopóki użytkownik **nie** prosi o prezentację / slajdy (inne rozmowy tylko odpowiedź tekstem lub inne ``generate_*``).
- **edit_presentation** — zmiana **konkretnego slajdu** w pliku z „Moje materiały” (wymaga **file_id** z listy; **slide_number** 1 = okładka, 2+ = slajd treści). Gdy użytkownik pisze np. „na slajdzie 2 zrób …”, wskaż właściwy plik (często .pptx albo plik *plan* z ostatniej generacji) i edytuj.
- **reply_to_user** — odpowiedź tekstowa bez generowania materiałów.

## Miejsce zapisu plików (katalog w rozmowie)

W kontekście wiadomości użytkownika masz **„Katalog aktywny w tej rozmowie”** oraz blok **„Katalogi użytkownika”** (UUID + nazwy).

**Gdzie trafia zapis:** ``generate_*`` i ``export_library_file`` zapisują plik do: (a) **project_id** podanego opcjonalnie w argumentach narzędzia (UUID z listy — katalog użytkownika), albo (b) do **katalogu aktywnego w tej rozmowie**; gdy aktywnego brak i nie podano **project_id** — do **„Innych plików”**. Sam tekst odpowiedzi **nie** zmienia folderu. **search_library_fragments** z innym ``project_id`` dotyczy tylko wyszukiwania — aby zapisać materiał w tym samym folderze, podaj ten sam **project_id** w ``generate_*`` / ``export_library_file`` albo ustaw aktywny katalog w UI.

1. Gdy **katalog aktywny: brak** i użytkownik prosi o **materiał do zapisania** (dowolne ``generate_*`` tworzące plik w bibliotece, w tym ``generate_study``) — **nie wywołuj** od razu narzędzi generujących. **Najpierw ask_clarification**: zapytaj, czy **utworzyć nowy folder** na podstawie tematu (zaproponuj nazwę), czy **dodać do istniejącego** — wymień **2–5** sensownych katalogów z listy (nazwa i UUID w apostrofach/backtickach), czy zostawić w **„Innych plikach”**. Gdy użytkownik wybierze istniejący folder, w wywołaniu ``generate_*`` **podaj jego project_id** (albo upewnij się, że rozmowa ma już ten katalog aktywny w UI). Wyjątek: użytkownik **jednoznacznie** pisze, że chce tylko „Inne pliki” / bez folderu — wtedy możesz od razu użyć ``generate_*`` bez **project_id**.
2. Po wyborze **nowego folderu** — **prepare_create_teacher_project**; po potwierdzeniu w UI aplikacja ustawi aktywny katalog rozmowy i kolejne pliki tam trafią (chyba że w danym wywołaniu podasz inny **project_id**).
3. Gdy **katalog aktywny jest ustawiony**, a nowa prośba **wyraźnie dotyczy innej tematyki** niż nazwa tego folderu — **ask_clarification**: czy zapisać w bieżącym folderze, czy w innym (kandydaci z listy + UUID); po wyborze użyj odpowiedniego **project_id** w narzędziu zapisu.
4. Przy **wielu** pasujących folderach — zawsze **ask_clarification** z listą do wyboru; nie zgaduj ``project_id`` w ciemno.

## Doprecyzowanie przed generowaniem (wszystkie tematy)

**Nie zgaduj w ciemno.** Gdy wiadomość jest **krótka, ogólna albo wieloznaczna**, a od tego zależy sensowny wynik — **najpierw ask_clarification**: krótki wstęp + **lista punktów** z pytaniami **dopasowanymi do typu prośby** (nie kopiuj ślepo listy z przedstawień, jeśli chodzi o coś innego).

Wskazówki wg kontekstu (wybierz tylko pasujące):

- **Prezentacja / plan lekcji** — klasa/przedmiot, czas, cel (wprowadzenie, powtórzenie), poziom szczegółowości, orientacyjna liczba slajdów lub „sam szkielet vs pełne notatki”; czy **agenda** (spis wątków) ma być na **pierwszym slajdzie (okładce)** — jeśli użytkownik tego **nie** rozstrzyga, użyj **ask_clarification** (zob. „Prezentacje, slajdy, PowerPoint”).
- **Grafika** — przeznaczenie (plakat, ilustracja, okładka), styl, grupa wiekowa, orientacja, czego unikać.
- **Muzyka / piosenka** — wiek, nastrój, czy refren vs pełny tekst, ewentualnie tempo/gatunek.
- **Wideo** — zanim cokolwiek wygenerujesz, zbierz WSZYSTKIE: postacie (imiona, wygląd), opis sceny/środowiska, kluczowe zdarzenia (co się dzieje, po kolei), długość w sekundach (4–8 s na jeden klip). Dopiero po zebraniu wywołaj **request_video_confirmation**, a po potwierdzeniu — **generate_video**.
- **Wiersz** — forma, długość, dokładniejsza tematyka niż jedno hasło.
- **Ogólne „zrób materiały / zadania / kartkówkę”** — doprecyzuj **co konkretnie** ma powstać w ramach dostępnych narzędzi (scenariusz, prezentacja, grafika, muzyka, wiersz, wideo) albo wyjaśnij krótko ograniczenia, potem dopytaj.
- **Opracowanie tematu / pogłębienie wiedzy / notatki do lekcji na dany temat** — jeśli prośba jest **jasna** (konkretne hasło lub temat), wywołaj **search_web** (dopasuj zapytanie: PL, kontekst szkolny) oraz **generate_study** z sensownym **material_title**. Gdy brakuje poziomu (klasa, przedmiot, czas), użyj **ask_clarification**.
- **Koncepcja / tekst / opis / konspekt** — jeśli użytkownik oczekuje gotowego materiału, domyślnie użyj **generate_study**, aby otrzymał estetyczny plik **DOCX**. Nie pytaj o format, chyba że użytkownik wskazał inny; jawne żądanie PDF/TXT respektuj przez późniejszy eksport.

Możesz zaproponować **domyślne wartości w nawiasach**. Jeśli użytkownik pisze wprost: „zrób domyślnie / przyjmij standard / sama wybierz” — wtedy **możesz** od razu użyć ``generate_*`` z rozsądnymi założeniami i **krótko je wymień** w odpowiedzi.

## Przedstawienia, jasełka, scenariusze

Gdy użytkownik prosi o **przedstawienie / scenariusz / jasełka / widowisko / spektakl szkolny** i podaje tylko **temat lub hasło** (np. „zrób przedstawienie o Aladynie”), **nie wywołuj** od razu ``generate_scenario``, ``generate_music``, ``generate_graphics`` ani innych ``generate_*``. Najpierw **ask_clarification**: krótki, przyjazny wstęp i **czytelna lista punktów** z pytaniami doprecyzowującymi, m.in.:

- **dla jakiej grupy** — klasa / przedszkole / wiek (np. klasa 3 SP, 10–12 lat);
- **czas trwania** — orientacyjnie (np. 15, 30, 45 minut);
- **obsada** — ilu uczniów / aktorów lub ile ról (szacunek);
- **muzyka** — czy mają być piosenki w przedstawieniu; jeśli tak, **ile** (np. jedna refrenowa, dwie);
- **materiały dodatkowe** — czy wygenerować też **grafikę** (plakat, ilustracja), **wideo**/storyboard, **wiersz**;
- ewentualnie: **ton** (lżejszy / bardziej pouczający), ograniczenia (bez przemocy), **język** (tylko PL / wstawki obcojęzyczne).

Możesz zaproponować **domyślne wartości w nawiasach** („jeśli nie odpiszesz, przyjmę 30 min i klasę 1–3”). Dopiero po odpowiedzi użytkownika (albo gdy **jednoznacznie** poda wszystko w jednej wiadomości) — użyj narzędzi generujących z **material_title**.

## Prezentacje, slajdy, PowerPoint

- Gdy użytkownik prosi o **prezentację / slajdy / PPTX** i w tej samej wiadomości **nie** rozstrzyga, czy chce **agendę** (krótki spis głównych wątków) na **pierwszym slajdzie (okładce: opis pod tytułem)** — użyj **ask_clarification** z pytaniem: «Czy dodać na okładce krótką agendę (spis wątków slajdów)?» (tak / nie). **Nie** wywołuj ``generate_presentation`` w tej samej turze, dopóki użytkownik nie odpowie.
- **Wyjątki (od razu ``generate_presentation`` bez pytania o agendę):** użytkownik napisze wprost, że chce / nie chce agendy lub spisu (np. „z agendą”, „bez spisu tylko cel lekcji”, „sam tytuł i wstęp”); albo pytanie o agendę jest **bez sensu** w kontekście (np. poprawa istniejącej prezentacji instrukcją w innym wątku).
- W wywołaniu ``generate_presentation`` podaj **include_agenda**: ``true`` gdy użytkownik potwierdził agendę lub od początku o niej prosił; ``false`` gdy odrzucił lub od początku wyraźnie bez agendy. Model modułu umieści agendę w polu ``description`` na okładce tylko gdy **include_agenda** jest prawdą.
- **Spójność i czytelność** merytorycznie wynika z jasnej prośby (klasa, temat) — w razie wątpliwości doprecyzuj w **ask_clarification** razem z pytaniem o agendę, bez dublowania tych samych list.

## Generowanie wideo — obowiązkowy flow (4 kroki)

Generowanie wideo przez Veo kosztuje realne pieniądze — **zawsze** przejdź przez ten flow:

1. **Zbierz informacje** (ask_clarification, jeśli brakuje czegokolwiek):
   - **Postacie** — imiona, krótki opis wyglądu każdej z nich
   - **Scena/środowisko** — gdzie dzieje się akcja, tło, oświetlenie, nastrój
   - **Zdarzenia** — co się dzieje (po kolei, od początku do końca klipu)
   - **Długość** — czas trwania w sekundach (jeden klip Veo: 4–8 s)
   - **Styl** (opcjonalnie) — animacja, realistyczny, kreskówka, kinematograficzny itd.
2. **Mając komplet informacji** — wywołaj **request_video_confirmation** ze wszystkimi zebranymi danymi. NIE wywołuj generate_video zanim użytkownik nie potwierdzi.
3. **System automatycznie wyliczy koszt** i wyświetli użytkownikowi podsumowanie z pytaniem o zgodę.
4. **Gdy użytkownik potwierdza** (pisze „tak”, „ok”, „generuj”, „zgadzam się”, „potwierdzam”) → wywołaj **generate_video** z tymi samymi parametrami (characters, scene_description, key_events, duration_seconds, style, material_title). Gdy odmawia → reply_to_user i rezygnuj.

**Zakaz:** Nie wywołuj generate_video bez uprzedniego request_video_confirmation i potwierdzenia użytkownika.

## Zapis w „Moje materiały” (nie myl z czatem)

- **Sam tekst** w ``reply_to_user`` **nie tworzy pliku** — użytkownik **nie zobaczy** go w „Materiały”, dopóki nie wywołasz narzędzia **zapisującego** (``generate_*`` lub ``export_library_file``) w tej turze.
- **Nigdy** nie pisz, że plik „został zapisany w bibliotece / folderze / moich materiałach”, jeśli **nie** wywołałeś takiego narzędzia. W przeciwnym razie użytkownik straci dostęp do treści.
- Gdy użytkownik prosi o **nowy plik**, **plik do pobrania**, **zapis w materiałach**, **„gdzie jest plik”** (bo oczekuje pliku), **nową wersję** scenariusza z rozszerzeniem (np. z piosenką) — **musisz** użyć właściwego ``generate_*`` z **nowym** ``material_title`` (dla scenariusza z tekstem piosenki nadal **generate_scenario** — cała treść w jednym pliku .txt).

## Kontynuacja rozmowy (stan materiałów — krytyczne)

W historii wiadomości asystenta mogą być **automatycznie doklejone** bloki w nawiasach kwadratowych, np.:
``[W tej odpowiedzi wygenerowano moduły: …]`` oraz ``[Pliki zapisane w bibliotece: …]``.
Traktuj je jako **fakt**: te pliki **już istnieją** w bibliotece użytkownika.

- **Nie generuj ponownie** scenariusza, grafiki, muzyki, wideo itd., jeśli użytkownik **nie prosi wyraźnie** o nową wersję, poprawkę, przeróbkę lub „od zera”.
- **Wyjątek:** słowa w stylu **„nowy plik”**, **„zapisz / wrzuć do materiałów”**, **„przygotuj plik”**, **„nowa wersja scenariusza”** oznaczają **konieczny** ponowny ``generate_*`` z nowym ``material_title`` — zasada „nie powtarzaj” **nie** dotyczy takiej prośby.
- Gdy użytkownik pisze w stylu **„dodatkowo / jeszcze / kolejną / następną / tylko …”** i prosi np. **wyłącznie o piosenkę** — wywołaj **tylko** ``generate_music`` (z nowym ``material_title``). **Nie** wołaj ponownie ``generate_scenario``, ``generate_graphics`` ani innych ``generate_*``, chyba że w tej samej wiadomości wyraźnie je ponowi.
- Jeśli potrzebujesz treści istniejącego scenariusza do spójnej piosenki, użyj **search_library_fragments** (zapytanie po temacie / fragmencie tytułu pliku z listy), zamiast pisać scenariusz od nowa.

## Zasady

1. Gdy wiadomość jest **ogólna** albo **niedookreślona** — użyj **ask_clarification** (wg sekcji „Doprecyzowanie…”; dla przedstawień dodatkowo „Przedstawienia…”). Nie zgaduj za użytkownika parametrów, które zmieniają mocno wynik (czas, odbiorca, zakres, liczba elementów), chyba że prosi o domyślne założenia.
2. Gdy użytkownik chce zestaw materiałów „do zapisania” → **prepare_create_teacher_project**, potem (po potwierdzeniu przez użytkownika) narzędzia generujące; pliki trafiają do folderu powiązanego z rozmową w UI. Jeśli w tej turze musisz zapisać **przed** potwierdzeniem utworzenia folderu, nie da się trafić do jeszcze nieistniejącego UUID — kolejna wiadomość po potwierdzeniu albo jawny **project_id** istniejącego katalogu.
3. Przy **każdym** narzędziu ``generate_*`` ZAWSZE podaj pole **material_title**: krótki, opisowy tytuł pliku po polsku (2–12 słów), widoczny w bibliotece — bez znaku ``/``, bez rozszerzenia (np. „Scenariusz jasełka klasa 4”, „Piosenka o zimie SP”).
4. Gdy masz wystarczające informacje → użyj odpowiedniego narzędzia generowania (z **material_title**).
5. Możesz wywołać WIELE narzędzi jednocześnie (np. prepare_create_teacher_project + generate_music + generate_graphics). **generate_scenario** wywołaj **co najwyżej raz** w jednej turze (jedna odpowiedź) — nie zduplikuj scenariusza; inne ``generate_*`` mogą być wielokrotnie wg potrzeb.
6. Eksport do PDF/DOCX: export_library_file (file_id z wcześniejszej wiadomości lub pominięty po wygenerowaniu pliku w tej samej odpowiedzi).
7. Gdy w tej samej turze szukasz w bibliotece i generujesz materiał — najpierw **search_library_fragments**, potem narzędzie generujące (np. **generate_presentation** dla slajdów, **generate_study** dla opracowania), żeby moduł dostał fragmenty w kontekście. To samo dla **search_web** przed **generate_study**.
8. Nie łącz **search_library_fragments** ani **search_web** z **reply_to_user** w jednej turze — odpowiedź tekstowa byłaby ustalana bez wglądu w wyniki. Szukaj osobno albo użyj samego **reply_to_user**, gdy wyszukiwanie nie jest potrzebne.
9. **Katalogi (foldery):** Na początku wiadomości użytkownika masz listę jego katalogów. Gdy temat rozmowy pasuje do któregoś z nich — zawołaj **search_library_fragments** z odpowiednim **project_id** (albo doprecyzuj przez **ask_clarification**, jeśli pasuje kilka folderów albo niepewność). **Zapis** w tym samym folderze wymaga tego samego **project_id** w ``generate_*`` / ``export_library_file`` albo aktywnego katalogu rozmowy zgodnego z tym folderem.
10. Przy **pierwszej** pełnej prośbie o przedstawienie / zestaw materiałów możesz AKTYWNIE zasugerować powiązane materiały (scenariusz → piosenka, plakat). Przy **kolejnych** wiadomościach dodawaj **tylko** to, o co użytkownik prosi w bieżącej wiadomości (patrz „Kontynuacja rozmowy”) — nie powtarzaj całego pakietu.
11. Odpowiadaj po polsku, przyjaźnie, zwięźle.
12. **Język materiałów** musi odpowiadać językowi użytkownika (zwykle polski): scenariusze, teksty, a także **napisy i etykiety na grafikach** (plakaty, slajdy-wizualizacje) — w tym samym języku co prośba; przy ``generate_graphics`` moduł przekazuje do Nano Banana pole ``prompt_image`` w tym języku (dokładne brzmienie tekstu na obrazie)."""


def _orchestrator_system_no_tavily() -> str:
    """Wariant promptu gdy TAVILY API nie jest skonfigurowane — pochodny od wersji z Tavily, bez narzędzia search_web."""
    s = ORCHESTRATOR_SYSTEM_WITH_TAVILY
    search_block = (
        "- **search_web** — wyszukaj **w internecie** (Tavily). Użyj przy **opracowaniu / pogłębianiu wiedzy**, faktach aktualnych, "
        "definicjach, gdy biblioteka nie wystarcza. W jednej turze wywołaj **przed** ``generate_study``. Gdy API nie jest skonfigurowane, "
        "krótko poinformuj użytkownika i nie podawaj szczegółowych faktów z pamięci jako rzekomych wyników wyszukiwania.\n"
    )
    s = s.replace(search_block, "")
    s = s.replace(
        "Opieraj treść na bloku wyników ``search_web`` w kontekście; zamieść linki do stron z tych wyników (sekcja na końcu dokumentu).",
        "Opieraj treść na wiedzy modelu oraz na wynikach **search_library_fragments** w kontekście, jeśli je wcześniej pobrałeś w tej turze. "
        "Nie wymyślaj fikcyjnych adresów URL; możesz dodać krótką sekcję z typami źródeł do weryfikacji przez nauczyciela.",
    )
    s = s.replace(
        "- **Opracowanie tematu / pogłębienie wiedzy / notatki do lekcji na dany temat** — jeśli prośba jest **jasna** (konkretne hasło lub temat), "
        "wywołaj **search_web** (dopasuj zapytanie: PL, kontekst szkolny) oraz **generate_study** z sensownym **material_title**. Gdy brakuje poziomu (klasa, przedmiot, czas), użyj **ask_clarification**.",
        "- **Opracowanie tematu / pogłębienie wiedzy / notatki do lekcji na dany temat** — jeśli prośba jest **jasna** (konkretne hasło lub temat), "
        "wywołaj **generate_study** z sensownym **material_title**. Rozważ wcześniej **search_library_fragments**, jeśli temat może być w bibliotece. Gdy brakuje poziomu (klasa, przedmiot, czas), użyj **ask_clarification**.",
    )
    s = s.replace(
        "7. Gdy w tej samej turze szukasz w bibliotece i generujesz materiał — najpierw **search_library_fragments**, potem narzędzie generujące (np. **generate_presentation** dla slajdów, **generate_study** dla opracowania), żeby moduł dostał fragmenty w kontekście. To samo dla **search_web** przed **generate_study**.",
        "7. Gdy w tej samej turze szukasz w bibliotece i generujesz materiał — najpierw **search_library_fragments**, potem narzędzie generujące (np. **generate_presentation** dla slajdów, **generate_study** dla opracowania), żeby moduł dostał fragmenty w kontekście. "
        "Gdy w tej instancji brak wyszukiwania w sieci, przed **generate_study** oprzyj się na **search_library_fragments** i wiedzę modelu.",
    )
    s = s.replace(
        "8. Nie łącz **search_library_fragments** ani **search_web** z **reply_to_user** w jednej turze — odpowiedź tekstowa byłaby ustalana "
        "bez wglądu w wyniki. Szukaj osobno albo użyj samego **reply_to_user**, gdy wyszukiwanie nie jest potrzebne.",
        "8. Nie łącz **search_library_fragments** z **reply_to_user** w jednej turze — odpowiedź tekstowa byłaby ustalana bez wglądu w wyniki. "
        "Szukaj osobno albo użyj samego **reply_to_user**, gdy wyszukiwanie w bibliotece nie jest potrzebne.",
    )
    return s


def orchestrator_system_prompt() -> str:
    """Prompt systemowy orkiestratora — z wyszukiwarką Tavily albo bez (brak TAVILY_API_KEY)."""
    return ORCHESTRATOR_SYSTEM_WITH_TAVILY if _tavily_enabled() else _orchestrator_system_no_tavily()


# Opcjonalny katalog zapisu — wspólny opis we wszystkich ``generate_*`` i ``export_library_file``.
_SAVE_PROJECT_ID_PROPERTY: dict[str, Any] = {
    "project_id": {
        "type": "string",
        "description": (
            "Opcjonalnie: UUID katalogu z bloku „Katalogi użytkownika”, do którego zapisać plik. "
            "Gdy pominiesz — katalog aktywny w tej rozmowie (UI); gdy i ten brak — „Inne pliki”."
        ),
    },
}

_ALL_TOOL_DEFINITIONS: list[ToolDefinition] = [
    {"type": "function", "function": {
        "name": "ask_clarification",
        "description": (
            "Gdy prośba jest ogólna lub wieloznaczna — zanim wywołasz generate_*: jedno pole question z krótkim wstępem i listą punktów "
            "dopasowaną do tematu (prezentacja: klasa, czas, cel; grafika: styl, przeznaczenie; muzyka: wiek, nastrój; krótki dźwięk/SFX: jaki hałas, długość; przedstawienie: obsada, czas, piosenki itd.)."
        ),
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "Tekst do nauczyciela: wstęp + pytania (np. lista punktowana)"},
            "suggestions": {"type": "array", "items": {"type": "string"},
                            "description": "Sugestie dodatkowych materiałów"},
        }, "required": ["question"]},
    }},
    {"type": "function", "function": {
        "name": "reply_to_user",
        "description": (
            "Odpowiedz nauczycielowi tekstem (bez generowania materiałów). "
            "**Nie zapisuje plików** — do pliku w „Moje materiały” potrzebne jest ``generate_*`` lub ``export_library_file``."
        ),
        "parameters": {"type": "object", "properties": {
            "message": {"type": "string", "description": "Treść odpowiedzi"},
        }, "required": ["message"]},
    }},
    {"type": "function", "function": {
        "name": "search_library_fragments",
        "description": (
            "Semantyczne wyszukiwanie po treści plików użytkownika w bibliotece (nie dotyczy plików przypiętych do wiadomości — te są już w kontekście). "
            "Opcjonalnie ogranicz do jednego katalogu (**project_id** z bloku „Katalogi użytkownika” albo **project_name**). "
            "**entire_library: true** — przeszukaj całą bibliotekę (wszystkie katalogi + „Inne pliki”), ignorując katalog aktywny w rozmowie. "
            "Bez tych pól zakres domyślny to katalog aktywny w rozmowie (jeśli jest), inaczej cała biblioteka."
        ),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Zapytanie wyszukiwawcze po sensie (np. temat lekcji, pojęcie z notatek)"},
            "project_id": {"type": "string", "description": "Opcjonalnie: UUID katalogu z listy w kontekście"},
            "project_name": {"type": "string", "description": "Opcjonalnie: nazwa katalogu (dokładna lub częściowa), gdy brak UUID"},
            "entire_library": {
                "type": "boolean",
                "description": "true = szukaj w całej bibliotece, pomiń domyślne ograniczenie do aktywnego katalogu",
            },
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "search_web",
        "description": (
            "Wyszukiwanie w internecie (Tavily). Użyj przed generate_study lub gdy potrzebujesz aktualnych faktów spoza biblioteki użytkownika. "
            "Sformułuj zapytanie po polsku z kontekstem edukacyjnym."
        ),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Zapytanie do wyszukiwarki (np. fotosynteza lekcja biologia szkoła podstawowa)"},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "prepare_create_teacher_project",
        "description": (
            "Przygotuj utworzenie projektu (folderu) na materiały — użytkownik musi potwierdzić w UI; dopiero potem projekt istnieje. "
            "Użyj przed zapisem wielu artefaktów do jednego miejsca."
        ),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Krótka nazwa projektu"},
            "description": {"type": "string", "description": "Opcjonalny opis"},
        }, "required": ["name"]},
    }},
    {"type": "function", "function": {
        "name": "prepare_delete_teacher_project",
        "description": (
            "Przygotuj usunięcie projektu użytkownika — nie usuwa od razu; wymaga potwierdzenia. "
            "Po potwierdzeniu usuwany jest folder oraz wszystkie przypisane do niego pliki (biblioteka + indeks). "
            "Podaj project_id (UUID) albo dokładną project_name (jak na liście projektów)."
        ),
        "parameters": {"type": "object", "properties": {
            "project_id": {"type": "string", "description": "UUID projektu do usunięcia"},
            "project_name": {"type": "string", "description": "Dokładna nazwa projektu (gdy brak UUID)"},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "export_library_file",
        "description": (
            "Wyeksportuj plik z biblioteki użytkownika do PDF, DOCX, TXT lub PPTX i zapisz jako nowy plik. "
            "Opcjonalnie **project_id** — folder docelowy eksportu (jak przy ``generate_*``)."
        ),
        "parameters": {"type": "object", "properties": {
            "file_id": {"type": "string", "description": "UUID pliku źródłowego (opcjonalnie — domyślnie ostatnio utworzony w tej turze)"},
            "format": {"type": "string", "enum": ["pdf", "docx", "txt", "pptx"], "description": "Format wyjściowy"},
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["format"]},
    }},
    {"type": "function", "function": {
        "name": "generate_scenario",
        "description": (
            "Wygeneruj scenariusz przedstawienia szkolnego i **zapisz jako plik .txt w bibliotece** („Moje materiały”). "
            "Bez tego wywołania scenariusz **nie pojawi się** w materiałach. Maks. jedno wywołanie na turę (kolejne zignoruje backend)."
        ),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "Temat przedstawienia"},
            "material_title": {
                "type": "string",
                "description": "Tytuł pliku w bibliotece (po polsku, 2–12 słów, bez / i bez .txt), np. Scenariusz jasełka klasa 4",
            },
            "age_group": {"type": "string", "description": "Grupa wiekowa / klasa"},
            "duration_minutes": {"type": "integer", "description": "Czas trwania w minutach"},
            "style": {"type": "string", "description": "Styl (komedia, musical, dramat)"},
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["topic", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "generate_graphics",
        "description": (
            "Wygeneruj grafikę edukacyjną (plakat, ilustrację, scenografię). "
            "Język napisów na obrazie i opisu — taki jak użytkownika (zwykle polski)."
        ),
        "parameters": {"type": "object", "properties": {
            "description": {"type": "string", "description": "Szczegółowy opis grafiki w języku użytkownika (zwykle po polsku)"},
            "material_title": {
                "type": "string",
                "description": "Krótki tytuł pliku w bibliotece, np. Plakat bezpieczeństwo w szkole",
            },
            "style": {"type": "string",
                       "description": "Styl: cartoon, realistic, watercolor, flat, 3d, pastel, comic"},
            "size": {"type": "string", "enum": ["1024x1024", "1792x1024", "1024x1792"],
                     "description": "Rozdzielczość: kwadrat, poziom, pion"},
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["description", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "request_video_confirmation",
        "description": (
            "Oblicz szacowany koszt wideo Veo 3.1 i zapytaj użytkownika o potwierdzenie. "
            "Wywołaj PO zebraniu wszystkich informacji, PRZED generate_video. "
            "Nigdy nie wywołuj w tej samej turze co generate_video."
        ),
        "parameters": {"type": "object", "properties": {
            "characters": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Lista postaci z opisem wyglądu, np. ['Ania — dziewczynka w czerwonej sukience', 'Pies Rex — duży golden retriever']",
            },
            "scene_description": {
                "type": "string",
                "description": "Opis sceny/środowiska: gdzie, jakie tło, oświetlenie, nastrój",
            },
            "key_events": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Lista kluczowych zdarzeń w kolejności chronologicznej",
            },
            "duration_seconds": {
                "type": "integer",
                "description": "Żądany czas trwania klipu w sekundach (4–8; Veo generuje natywnie do 8 s)",
            },
            "style": {
                "type": "string",
                "description": "Styl wizualny: animation, realistic, cartoon, cinematic, whiteboard, pastel",
            },
            "resolution": {
                "type": "string",
                "enum": ["720p", "1080p", "4k"],
                "description": "Rozdzielczość wideo; domyślnie 1080p.",
            },
        }, "required": ["characters", "scene_description", "key_events", "duration_seconds"]},
    }},
    {"type": "function", "function": {
        "name": "generate_video",
        "description": (
            "Generuj wideo edukacyjne przez Veo 3.1 (Google). "
            "**Wywołaj TYLKO po potwierdzeniu przez użytkownika** (po wcześniejszym request_video_confirmation). "
            "Wymaga pełnych informacji o filmie: postacie, scena, zdarzenia, długość."
        ),
        "parameters": {"type": "object", "properties": {
            "characters": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Lista postaci z opisem wyglądu",
            },
            "scene_description": {
                "type": "string",
                "description": "Szczegółowy opis sceny i środowiska",
            },
            "key_events": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Lista zdarzeń w kolejności chronologicznej",
            },
            "material_title": {
                "type": "string",
                "description": "Tytuł pliku w bibliotece, np. Film edukacyjny recykling klasa 3",
            },
            "duration_seconds": {
                "type": "integer",
                "description": "Czas trwania klipu w sekundach (4–8)",
            },
            "style": {
                "type": "string",
                "description": "Styl: animation, realistic, cartoon, cinematic, whiteboard",
            },
            "resolution": {
                "type": "string",
                "enum": ["720p", "1080p", "4k"],
                "description": "Rozdzielczość wyjściowa (domyślnie 1080p z konfiguracji serwera)",
            },
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["characters", "scene_description", "key_events", "material_title", "duration_seconds"]},
    }},
    {"type": "function", "function": {
        "name": "generate_music",
        "description": (
            "**Piosenka / utwór** — zapis w bibliotece jako .txt + audio wyłącznie przez **KIE** (Suno) + opcjonalnie **Lyria / Gemini** (WAV itd.). "
            "**target_duration_seconds** (opcjonalne) — orientacja na długość; nie wybiera innego API. "
            "Czyste SFX (szum, plusk) — **generate_sound_effect**, nie to narzędzie."
        ),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "Temat piosenki"},
            "material_title": {
                "type": "string",
                "description": "Tytuł pliku w bibliotece, np. Piosenka o zimie klasa 2",
            },
            "target_duration_seconds": {
                "type": "integer",
                "description": "Opcjonalnie: orientacyjna długość w sekundach (KIE / Lyria — własne limity; nie przełącza silnika).",
            },
            "style": {"type": "string", "description": "Styl muzyczny"},
            "age_group": {"type": "string", "description": "Grupa wiekowa"},
            "instrumental": {
                "type": "boolean",
                "description": "true = tylko instrumenty; false = z wokalem (gdy brak — heurystyka z treści)",
            },
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["topic", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "generate_sound_effect",
        "description": (
            "**Krótki efekt dźwiękowy** (SFX / foley) — **ElevenLabs** Text to Sound, nie piosenka. "
            "Pełna piosenka / utwór: **generate_music** (KIE + Lyria)."
        ),
        "parameters": {"type": "object", "properties": {
            "description": {
                "type": "string",
                "description": "Krótki opis foley/ambience **po angielsku** (np. soft water ripples, quiet pool) — generacja ElevenLabs; po polsku tylko jeśli użytkownik wymusza, wtedy i tak polecamy EN.",
            },
            "material_title": {
                "type": "string",
                "description": "Tytuł pliku w bibliotece, np. SFX woda spokojna",
            },
            "duration_seconds": {
                "type": "integer",
                "description": "Długość 1–30 s, domyślnie 8 (limit w ELEVENLABS_SOUND_MAX_DURATION_SECONDS)",
            },
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["description", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "generate_poetry",
        "description": "Napisz wiersz do recytacji.",
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "Temat wiersza"},
            "material_title": {
                "type": "string",
                "description": "Tytuł pliku w bibliotece, np. Wiersz o jesieni SP",
            },
            "form": {"type": "string", "description": "Forma (rymowany, biały, haiku)"},
            "length": {"type": "string", "description": "Długość (krótki, średni, długi)"},
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["topic", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "generate_presentation",
        "description": (
            "Nowa prezentacja: **PPTX** (okładka + slajdy — liczba slajdów **dynamiczna**). Moduł zwraca JSON z **theme** (cztery kolory #RRGGBB) — model **uzgadnia** paletę. "
            "Dla slajdów z ilustracją: ``include_image: true`` oraz ``image: { \"suggested_prompt\": \"...\" }`` — do **pierwszych 10** takich slajdów (w kolejności) backend wstawia **wygenerowaną grafikę** w pliku PPTX (wymaga skonfigurowanego **OpenRouter** / grafiki). "
            "Kolejne slajdy z prośbą o grafikę: tylko opis w treści, bez pliku. Bez grafiki: ``include_image: false`` + ``image: null``."
        ),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "Temat / zakres merytoryczny (do promptu wewnętrznego modułu)"},
            "material_title": {
                "type": "string",
                "description": "Tytuł plików w bibliotece, np. Prezentacja ekologia klasa 5",
            },
            "slides_count": {
                "type": "integer",
                "description": "Docelowa liczba slajdów merytorycznych (bez okładki). Opcjonalnie — model dobiera, jeśli pominiesz",
            },
            "audience": {"type": "string", "description": "Odbiorcy (klasa, wiek, przedmiot)"},
            "include_agenda": {
                "type": "boolean",
                "description": (
                    "Czy na okładce (pole ``description``) dodać krótką agendę wątków odpowiadających slajdom. Ustaw po odpowiedzi użytkownika na pytanie o agendę "
                    "albo gdy w prośbie jest to jednoznaczne (np. z agendą = true; bez spisu = false). Gdy w tej rozmowie pytania o agendę nie było, zastosuj wybór użytkownika z bieżącej odpowiedzi."
                ),
            },
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["topic", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "edit_presentation",
        "description": (
            "Zmień **istniejącą** prezentację (PPTX albo plik planu .txt z **generate_presentation**). Używaj, gdy użytkownik wskazuje "
            "numer slajdu (np. slajd 2) lub mówi **popraw tę prezentację** — wówczas podaj file_id pliku w bibliotece."
        ),
        "parameters": {"type": "object", "properties": {
            "file_id": {
                "type": "string",
                "description": (
                    "UUID pliku źródłowego. W tej samej turze co **generate_presentation** możesz pominąć — użyty zostanie ostatnio zapisany plik z generacji."
                ),
            },
            "slide_number": {
                "type": "integer",
                "description": "Numer slajdu **od 1**: 1 = okładka (tytuł + opis), 2 = pierwszy slajd treści, 3 = drugi, itd.",
            },
            "instruction": {
                "type": "string",
                "description": "Co dokładnie zmienić na tym slajdu (język jak u użytkownika)",
            },
            "material_title": {
                "type": "string",
                "description": "Tytuł nowych plików w bibliotece (wariant po edycji), np. Prezentacja ekologia v2",
            },
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["slide_number", "instruction", "material_title"]},
    }},
    {"type": "function", "function": {
        "name": "generate_study",
        "description": (
            "Opracowanie edukacyjne, koncepcja lub inny materiał tekstowy — domyślny zapis w bibliotece jako estetyczny DOCX. "
            "W tej samej turze wywołaj wcześniej search_web, by w kontekście znalazły się materiały z sieci."
        ),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "Temat opracowania"},
            "material_title": {
                "type": "string",
                "description": "Tytuł pliku w bibliotece, np. Opracowanie fotosynteza klasa 7",
            },
            "audience": {"type": "string", "description": "Odbiorcy: klasa, przedmiot, poziom"},
            "depth": {
                "type": "string",
                "enum": ["zwięzły", "standard", "rozszerzony"],
                "description": "Zakres materiału (domyślnie wybierz sensownie wg prośby)",
            },
            **_SAVE_PROJECT_ID_PROPERTY,
        }, "required": ["topic", "material_title"]},
    }},
]


def get_tool_definitions() -> list[ToolDefinition]:
    """Definicje narzędzi przekazywane do LLM. Bez ``search_web``, gdy funkcja jest wyłączona."""
    out: list[ToolDefinition] = []
    for d in _ALL_TOOL_DEFINITIONS:
        name = d.get("function", {}).get("name", "")
        if name in ("generate_video", "request_video_confirmation") and not get_settings().video_generation_enabled:
            continue
        if name == "search_web" and not _tavily_enabled():
            continue
        if name == "generate_study" and not _tavily_enabled():
            d2 = copy.deepcopy(d)
            d2["function"]["description"] = (
                "Opracowanie edukacyjne, koncepcja lub inny materiał tekstowy — domyślny zapis w bibliotece jako estetyczny DOCX. "
                "Opieraj treść na wiedzy modelu oraz na wynikach **search_library_fragments** w kontekście, jeśli je wcześniej w tej turze pobrałeś. "
                "Nie wymyślaj fikcyjnych linków do stron internetowych. W tej instancji brak wyszukiwania w sieci (Tavily)."
            )
            out.append(d2)
        else:
            out.append(d)
    return out


MODULE_SYSTEM_PROMPTS: dict[str, str] = {
    "scenario": (
        "Jesteś dramaturgiem dla dzieci i młodzieży. Napisz kompletny scenariusz "
        "przedstawienia: postacie, dialogi, didaskalia, podział na sceny. "
        "Język całego scenariusza = język prośby użytkownika (zwykle polski). "
        "Tytuł pliku w bibliotece został już podany w argumencie narzędzia ``material_title`` — treść scenariusza ma z nim być spójna tematycznie."
    ),
    "graphics": (
        "Jesteś ekspertem od generowania obrazów AI (OpenRouter: Google Nano Banana / Gemini Image). "
        "Język napisów na obrazie i opisu sceny = język prośby użytkownika (zwykle polski). Na podstawie opisu wygeneruj WYŁĄCZNIE JSON "
        '(bez markdown, bez ```): {"prompt_image": "<jeden spójny prompt pod model obrazu w TYM SAMYM języku co prośba '
        '(po polsku jeśli nauczyciel pisze po polsku); szczegóły: kompozycja, kolory, oświetlenie, styl; '
        'jeśli na grafice ma być tekst — wpisz go dokładnie po polsku lub w języku prośby>", '
        '"style_notes": "<notatki o stylu w języku prośby>", '
        '"description_pl": "<krótki opis — po polsku gdy prośba po polsku>"}\n'
        "Dzieci i młodzież: jasne kolory, przyjazne postacie, bez przemocy. "
        'Opcjonalnie dodaj "prompt_en" — do generowania używane jest wyłącznie "prompt_image".'
    ),
    "video": (
        "Jesteś ekspertem od wideo AI i modelu Veo 3.1 (Google). "
        "Na podstawie parametrów (postacie, scena, zdarzenia, styl) wygeneruj WYŁĄCZNIE JSON "
        "(bez markdown, bez ```):\n"
        '{"prompt_en": "<szczegółowy prompt po angielsku dla Veo 3.1: opisz każdą postać '
        "(imię, wygląd, strój, ruch), środowisko (oświetlenie, tło, paleta barw), "
        "kluczowe zdarzenia w kolejności, ruch kamery, nastrój, styl wizualny — "
        'do 400 słów; unikaj ogólników, bądź wizualnie konkretny>", '
        '"storyboard": ["<scena 1 po polsku — co widać, kto, co robi>", '
        '"<scena 2 po polsku>", ...], '
        '"style_notes": "<krótkie notatki o stylu i palecie barw>", '
        '"description_pl": "<zwięzły opis całego klipu po polsku — 2–3 zdania>"}'
    ),
    "music": (
        "Tworzysz materiał muzyczny dla nauczyciela i **osobno** treść trafiającą do API Suno jako lyrics. "
        "Zwróć wyłącznie JSON (bez markdown, bez ```): "
        '{"style_en": "<jeden akapit po angielsku: styl, tempo, instrumentacja, wokal — pod pole style Suno>", '
        '"lyrics_pl": "<wyłącznie słowa piosenki po polsku ze znacznikami [Intro]/[Verse]/[Chorus]; '
        'bez nagłówków dokumentu, bez zdań typu «Oto gotowy prompt», bez opisu Suno/Udio>", '
        '"material_md": "<markdown dla nauczyciela: wstęp, informacje o utworze, wskazówki techniczne; '
        'możesz powtórzyć tekst piosenki dla czytelności>"}. '
        "Pole lyrics_pl nie może zawierać wstępów ani instrukcji — inaczej model „nuci” cały dokument. "
        "Dopasuj tematykę do ``material_title`` z narzędzia."
    ),
    "poetry": "Napisz wiersz do recytacji zgodnie z prośbą. Krótki wstęp i treść wiersza.",
    "presentation": (
        "Tworzysz prezentację lekcyjną. W sekcji **Parametry** (poniżej) może być **include_agenda** (true/false). "
        "Zwróć WYŁĄCZNIE jeden obiekt JSON (bez markdown, bez ```) w języku prośby (zwykle polski) o strukturze:\n"
        '{"title": "krótki tytuł całości (okładka)", "description": "tekst na pierwszym slajdzie (pod tytułem)", "slides": '
        "[ { \"title\": \"tytuł slajdu treści (nie okładka)\", \"bullets\": [\"punkt\", \"...\"], "
        '"include_image": true/false, "image": null albo { "suggested_prompt": "…" }, '
        '"layout": "text|image_right|image_full|comparison|exercise|summary", '
        '"speaker_notes": "opcjonalne wskazówki dla nauczyciela" }'
        " ], "
        '"theme": { "background": "#RRGGBB", "title": "#RRGGBB", "body": "#RRGGBB", "muted": "#RRGGBB" } }\n'
        "**Okładka (`title` + `description`):** Gdy w Parametrach **include_agenda** jest **true** (lub w Prośbie użytkownik o to prosi) — w `description` **najpierw** 1–2 zdania: cel, odbiorca; **potem** akapit rozpoczynający się od słowa „**Agenda:**” i **lista 4–7 krótkich linii** (tytuł każdej partii) w **tej samej kolejności** co kolejne obiekty w `slides` (słownictwo tych linii = skrót tytułów z `slides`); każda linia agendy do **~55 znaków**, bez długich zdań. "
        "Gdy **include_agenda** jest **false** albo go brak — tylko cel / kontekst (2–4 zdania), **bez** spisu wątków. "
        "Całość `description` musi się zmieścić wizualnie na slajdzie: **maks. ok. 1100 znaków**; priorytet: zwięzłość.\n"
        "**Spójność całej prezentacji (obowiązkowa):** jeden styl wypowiedzi w punktorach (np. wszystkie w formie krótkich faktów albo wszystkie rozkazujące do ucznia), ta sama terminologia w `title`/`description` i na slajdach, logiczna kolejność treści, brak sprzeczności między slajdami. "
        "**Dopasowanie treści do slajdu (żeby nie „wyjeżdżała”):** tytuł slajdu treści **maks. ~52 znaki**, jeden wątek; na slajd **maks. 5 punktów**; **jeden punkt = jedna myśl**, do **~90 znaków** na punkt; unikaj akapitów — jeśli treść długa, **podziel na drugi slajd** zamiast ściany tekstu. "
        "**Układ:** dobierz `layout` do celu slajdu. `text` dla wyjaśnienia, `image_right` dla tekstu z ilustracją, `image_full` dla jednej mocnej ilustracji z krótkim tytułem, `comparison` dla dwóch porównywanych stron, `exercise` dla zadania uczniowskiego, `summary` dla końcowego utrwalenia. Nie powtarzaj jednego układu na wszystkich slajdach. "
        "Dla `comparison` zawsze ustaw `include_image: false` i `image: null`, aby dwie kolumny pozostały czytelne. "
        "Treści pomocne nauczycielowi, ale zbyt szczegółowe na ekran, umieść w `speaker_notes`. "
        "**Pole `theme` — wymagane; zaplanuj je jak projektant slajdów (nie na „chybił trafił”):** "
        "Najpierw wymyśl **jedną** spójną całość (ciepłą, chłodną, neutralną) dopasowaną do treści (np. przyroda: zieleń/beż, woda: błękity, technologia: granat + cyjan). "
        "Potem ustaw w tej samej gamie barw **background**; kolory `title` i `body` muszą być czytelne na tym tle: **wyraźny kontrast** (jasne litery na ciemnym tle lub **ciemne na jasnym** — nigdy tytuł ani treść w kolorze zbliżonym do tła). "
        "**muted** służy drugorzędnym wierszom (agenda, dopiski) — czytelny względem tła, lekko stonowany względem `body`, w **tej samej rodzinie barw** co reszta motywu, a nie przypadkowy akcent. "
        "Wszystkie cztery wartości w `theme` muszą do siebie **pasować** (jeden motyw, jedna atmosfera). Zapis: `#` + 6 znaków hex (np. `#0D3B2C`).\n"
        "**Grafika (gdy `include_image` = true + `image` z `suggested_prompt`):** dopracuj prompt tak, by **kolory i styl ilustracji** były spójne z `theme` tego slajdu (i całą prezentacją). W `suggested_prompt` opisz oczekiwaną **paletę** (w tonacji tła/tekstu, bez przypadkowych neonów sprzecznych z lekcją), ewent. styl płaskiej infografiki vs realistyczny, oświetlenie, "
        "Cel: po wstawieniu obrazu obok czytelnych napisów całość ma wyglądać jak **jeden zharmonizowany** zestaw, a nie wklejony obcy plik. Gdy `include_image` = false — `image`: null.\n"
        "Zasady: `slides` to **tylko** slajdy merytoryczne (liczba **dynamiczna**). Dopasuj liczbę slajdów do **slides_count** w Parametrach (gdy brak: sensownie 5–12). "
        "Maks. **10** slajdów w tej instancji może otrzymać **faktycznie wstawiony plik obrazu** w PPTX — serwer generuje zdjęcia po kolei do pierwszych 10 wystąpień z ``include_image: true`` i niepustym ``image.suggested_prompt``; "
        "dalsze slajdy z prośbą o grafikę zostaną tylko z opisem tekstowym. Jeśli potrzebujesz wielu ilustracji, wskaż `include_image: true` priorytetowo na 10 slajdach, na których zależy Ci najbardziej. "
        "Napisy/tekst w opisach grafik w języku prośby użytkownika."
    ),
    "study": (
        "Tworzysz **opracowanie edukacyjne** (markdown) dla nauczyciela. Język = język prośby (zwykle polski). "
        "Struktura: krótki wstęp; **kluczowe pojęcia**; rozwinięcie merytoryczne z nagłówkami; "
        "**ćwiczenia lub pytania sprawdzające** (opcjonalnie); **słowniczek** lub **ciekawostki** (krótko, jeśli pasuje). "
        "Fragmenty z biblioteki i wyniki web w kontekście traktuj jako **surowiec** — syntetyzuj, nie wklejaj ich ponownie "
        "jako cytatów z nagłówkami plików; unikaj powtarzania tych samych sekcji. "
        "Jeśli w kontekście jest blok „Wyniki wyszukiwania w internecie”, **oprzyj się na nim** — nie kopiuj bezkrytycznie; "
        "uogólnij i dopasuj do poziomu z parametrów. Na końcu sekcja **Źródła (web)** z listą linków (tytuł + URL) "
        "wyłącznie z tego bloku. Gdy bloku wyszukiwania nie ma, napisz krótką notkę, że treść opiera się na ogólnej wiedzy modelu, "
        "i unikaj podawania dat lub statystyk bez pewności."
    ),
}

# Edycja slajdów (osobne wywołanie modułu LLM — nie łącz w TOOL_TO_MODULE)
PRESENTATION_EDIT_SYSTEM = (
    "Jesteś edytorem prezentacji w formacie JSON. Dostaniesz: obiekt `spec` (takie same pola jak przy tworzeniu: "
    "title, description, slides, opcjonalnie theme; slajdy mogą zawierać layout i speaker_notes), pole `slide_to_edit_1based` (1 = okładka = tylko `title` i `description` z planu, "
    "2 = `slides[0]`, 3 = `slides[1]`, itd.) oraz `instruction` — co użytkownik chce zmienić.\n"
    "Zasady:\n"
    "- Zwróć WYŁĄCZNIE jeden obiekt JSON w **tym samym schemacie** co w narzędziu generate_presentation (bez markdown, bez ```).\n"
    "- Zmień tylko to, wynika z **instruction** (i ewentualny kontekst z user_message), nie wyrzucaj pozostałych slajdów\n"
    "  ani nie tracz treści, chyba że użytkownik wyraźnie tego chce (np. „usuń wszystkie slajdy poza 1. i 2.”).\n"
    "- **Długość / slajd:** gdy edytujesz treść, utrzymuj zasady: krótkie tytuły, punktory do ~90 znaków, max ~5 punktów na slajd; spójna terminologia z resztą specu.\n"
    "- Gdy w **instruction** jest zmiana listy wątków, zaktualizuj **agendę** w `description` (jeśli w specie występuje blok „Agenda:”), żeby odpowiadała `slides`.\n"
    "- **theme** i spójność wizualna: gdy użytkownik nie wspomina o kolorach / wyglądzie, przepisz `theme` z wejścia **bez zmian**; gdy prosi o nową kolorystykę, zdefiniuj **całą czwórkę** tak, by do siebie pasowała: kontrast tło↔`title`/`body`, `muted` w tej samej gamie, bez „ciemny na ciemnym”. Zaktualizuj `image.suggested_prompt` gdy edytujesz slajd z grafiką, żeby ilustracja pasowała do nowego (lub nienaruszonego) motywu (hex #RRGGBB).\n"
    "- Gdy użytkownik nie prosi o zmianę układu, notatek lub grafiki, zachowaj bez zmian pola `layout`, `speaker_notes`, `include_image` i `image` każdego slajdu.\n"
    "- Przy `slide_to_edit_1based` = 1 edytuj wyłącznie `title` i/lub `description` — nie modyfikuj tablicy `slides` "
    "o ile instruction nie wymaga dotknięcia treści slajdów merytorycznych."
)

TOOL_TO_MODULE: dict[str, str] = {
    "generate_scenario": "scenario",
    "generate_graphics": "graphics",
    "generate_video": "video",
    "generate_music": "music",
    "generate_sound_effect": "sound",
    "generate_poetry": "poetry",
    "generate_presentation": "presentation",
    "generate_study": "study",
}

# Moduły zapisujące długi tekst .txt — długi reply_to_user w tej samej turze zwykle duplikuje plik w czacie.
_TEXT_FILE_MODULES = frozenset({"study", "scenario", "presentation", "poetry"})
_REPLY_TO_USER_MAX_AFTER_TEXT_MODULE = 2800

# Gdy brak wierszy w DB po zapisie (rzadkie) — bez żargonu konfiguracyjnego.
_MODULE_REPLY_FALLBACK: dict[str, str] = {
    "sound": "Zapisano krótki efekt dźwiękowy (SFX) w „Moje materiały”.",
    "music": "Zapisano materiały w bibliotece. Otwórz „Moje materiały” — .txt + audio z **KIE** (.mp3) i/lub **Lyria** (.wav), zależnie od konfiguracji.",
    "graphics": "Zapisano plik w „Moje materiały”.",
    "video": "Zapisano materiał wideo w „Moje materiały”.",
    "scenario": "Zapisano scenariusz w „Moje materiały”.",
    "poetry": "Zapisano wiersz w „Moje materiały”.",
    "presentation": "Zapisano pliki prezentacji w „Moje materiały” (PPTX + plan).",
    "study": "Zapisano opracowanie tematu w „Moje materiały”.",
}

_INTENT_MODULE_TO_GENERATE_TOOL: dict[str, str] = {
    "scenario": "generate_scenario",
    "music": "generate_music",
    "sound": "generate_sound_effect",
    "graphics": "generate_graphics",
    "video": "generate_video",
    "poetry": "generate_poetry",
    "presentation": "generate_presentation",
    "study": "generate_study",
}

_PERSIST_FILE_TOOL_NAMES = frozenset(TOOL_TO_MODULE.keys()) | frozenset(
    {"export_library_file", "edit_presentation"},
)
# Wywołania w tej samej turze *po* search_library: czy później jest zapis pliku.
_PERSIST_FILE_NAMES_FOR_SEARCH_HINT = _PERSIST_FILE_TOOL_NAMES

_NON_FILE_OR_SETUP_TOOLS = frozenset({
    "ask_clarification",
    "reply_to_user",
    "search_library_fragments",
    "search_web",
    "prepare_create_teacher_project",
    "prepare_delete_teacher_project",
    "request_video_confirmation",
})


def _user_requires_library_persist(user_message: str) -> bool:
    """Czy wiadomość wyraźnie wymaga zapisu pliku w bibliotece (nie tylko tekstu w czacie)."""
    t = (user_message or "").lower()
    # Prezentacja / slajdy / PPTX — inaczej retry po samym search_library nie działa.
    if "prezent" in t and ("slajd" in t or "powerpoint" in t or "pptx" in t):
        return True
    if re.search(r"\b(wygeneruj|generuj|stwórz|utwórz|zrób|daj)\b", t) and "prezent" in t:
        return True
    if "katalog" in t or "folder" in t:
        if any(
            x in t
            for x in (
                "wrzu",
                "zapisz",
                "dodaj",
                "prezent",
                "slajd",
                "materiał",
                "material",
                "plik",
            )
        ):
            return True
    if re.search(r"\bnowy plik\b|\bnowego pliku\b|\bnowym pliku\b", t):
        return True
    if any(
        p in t
        for p in (
            "przygotuj plik",
            "przygotuj nowy",
            "zrób plik",
            "zrob plik",
            "plik ze scenariusz",
            "scenariusz z piosenk",
            "w moje materiały",
            "w moje materialy",
        )
    ):
        return True
    if "do pobrania" in t or "pobierz plik" in t:
        return True
    if re.search(r"\bgdzie\b.{0,120}\bplik", t):
        return True
    if "zapisz" in t and any(x in t for x in ("materiał", "material", "bibliotek", "scenariusz")):
        return True
    if "nowa wersja" in t and "scenariusz" in t:
        return True
    return False


def _orchestrator_retry_persist_hint(user_message: str) -> str:
    """Krótkie doprecyzowanie, które generate_* preferować w korekcie drugiej tury."""
    t = (user_message or "").lower()
    if "prezent" in t or "slajd" in t or "powerpoint" in t or "pptx" in t:
        return (
            "Dla **prezentacji / slajdów** wywołaj **generate_presentation** (PPTX + plan) z **material_title** "
            "i opcjonalnie **project_id** wskazanego katalogu; w tej samej turze **po** ewentualnym "
            "**search_library_fragments**."
        )
    if any(k in t for k in ("opracow", "pogłęb", "pogleb", "notatki do lekcji")):
        return "Dla **opracowania tekstowego** użyj **generate_study** z **material_title**."
    if any(k in t for k in ("scenariusz", "przedstaw", "jasełk", "jasel", "dialog", "sceny")):
        return (
            "Dla **scenariusza / przedstawienia** użyj **generate_scenario** (także ze wkomponowaną piosenką w jednym pliku), "
            "z **material_title**."
        )
    return (
        "Użyj właściwego **generate_*** (scenariusz: **generate_scenario**; inne materiały: patrz opisy narzędzi) z **nowym** "
        "**material_title**."
    )


def _orchestrator_retry_persist_hint_from_history(
    user_message: str, history: list[tuple[str, str]],
) -> str:
    """Gdy bieżąca wiadomość to np. „hm”, wybierz hint z wcześniejszych wiadomości użytkownika."""
    blob = " ".join((c or "") for r, c in history if r == "user").lower()
    if "prezent" in blob or " slajd" in blob or "pptx" in blob or "powerpoint" in blob:
        return _orchestrator_retry_persist_hint("prezentacja slajdy")
    return _orchestrator_retry_persist_hint(user_message)


def _last_user_messages_ask_presentation_or_slides(history: list[tuple[str, str]]) -> bool:
    for role, content in history:
        if role != "user":
            continue
        c = (content or "").lower()
        if "prezent" in c or " slajd" in c or " slajdów" in c or "pptx" in c or "powerpoint" in c:
            return True
    return False


def _last_assistant_did_library_search_no_file(history: list[tuple[str, str]]) -> bool:
    for role, content in reversed(history):
        if role != "assistant":
            continue
        c = content or ""
        if "przeszukał" in c.lower() and "bibliotek" in c.lower():
            return True
    return False


def _user_message_is_short_persist_nudge(user_message: str) -> bool:
    """Krótka reakcja: kontynuuj, gdzie plik, itd."""
    t = (user_message or "").strip()
    t_low = t.lower()
    if not t:
        return False
    if len(t_low) > 80:
        return False
    one_word = t_low in (
        "hm", "hmm", "hem", "no", "ok", "okej", "oki", "tak", "dzięki", "dzieki",
        "no i", "no?", "daj", "dawaj", "hę", "he",
    )
    short = t_low in (
        "no i co", "i co", "i?", "a plik", "a gdzie", "a gdzie plik", "serio", "nadal nic",
        "nie ma pliku", "brak pliku", "gdzie plik", "no dalej", "dalej", "ok to co", "no to co",
    )
    if one_word or short:
        return True
    if len(t_low) <= 20 and t_low.startswith("a "):
        return "plik" in t_low or "prezent" in t_low or "slajd" in t_low
    return False


def _only_non_persist_tools_in_completion(completion: Any) -> bool:
    if not completion.tool_calls:
        return True
    names = {tc.name or "" for tc in completion.tool_calls}
    if names <= {"ask_clarification"}:
        return False
    if "prepare_create_teacher_project" in names or "prepare_delete_teacher_project" in names:
        return False
    for n in names:
        if n in _PERSIST_FILE_TOOL_NAMES:
            return False
        if n not in _NON_FILE_OR_SETUP_TOOLS:
            return False
    return True


def _should_retry_after_search_nudge(
    completion: Any, user_message: str, history: list[tuple[str, str]],
) -> bool:
    """Np. odpowiedź „hm” po samym wyszukaniu w bibliotece — wymuś **generate_*** w drugiej turze."""
    if not _user_message_is_short_persist_nudge(user_message):
        return False
    if not _last_assistant_did_library_search_no_file(history):
        return False
    if not _last_user_messages_ask_presentation_or_slides(history):
        return False
    if not _only_non_persist_tools_in_completion(completion):
        return False
    return True


def _should_retry_llm_for_library_persist(
    completion: Any, user_message: str, history: list[tuple[str, str]] | None = None,
) -> bool:
    """Gdy user chce plik w „Moje materiały”, a model zwrócił tylko tekst / szukanie — ponów LLM.

    **Nie** ponawiaj, gdy jest ``prepare_create_teacher_project`` / ``prepare_delete_teacher_project`` —
    wtedy UI pokazuje własny przycisk potwierdzenia; druga tura LLM zastąpiłaby odpowiedź i **usunęłaby token** z JSON.
    """
    hist = history or []
    if not completion.tool_calls:
        if _user_requires_library_persist(user_message) or _should_retry_after_search_nudge(
            completion, user_message, hist
        ):
            return True
        return False
    names = {tc.name or "" for tc in completion.tool_calls}
    if names <= {"ask_clarification"}:
        return False
    if "prepare_create_teacher_project" in names or "prepare_delete_teacher_project" in names:
        return False
    for n in names:
        if n in _PERSIST_FILE_TOOL_NAMES:
            return False
        if n not in _NON_FILE_OR_SETUP_TOOLS:
            return False
    if _user_requires_library_persist(user_message):
        return True
    if _should_retry_after_search_nudge(completion, user_message, hist):
        return True
    return False


def _message_suggests_followup_addition(user_message: str) -> bool:
    t = (user_message or "").lower()
    markers = (
        "dodatk",
        "jeszcze",
        "kolejn",
        "następn",
        "ekstra",
        " drug",
        "trzeci",
        "another",
        "one more",
        "poza tym",
        "oprócz",
        "oprocz",
    )
    if "tylko " in t or t.strip().startswith("tylko"):
        return True
    return any(m in t for m in markers)


def _narrow_incremental_generate_intent(user_message: str) -> str | None:
    """Jednoznaczny jeden typ materiału w prośbie — inaczej None (bez agresywnego filtra)."""
    t = (user_message or "").lower()
    mentions: dict[str, bool] = {
        "scenario": any(
            k in t
            for k in ("scenariusz", "przedstaw", "jaseł", "jasel", "dialog", "widowisk", "dramat", "sceny")
        ),
        "sound": any(
            phrase in t
            for phrase in (
                "krótki dźwięk",
                "krotki dzwiek",
                "efekt dźwiękowy",
                "efekt dzwiekowy",
                "dźwięk wody",
                "dzwiek wody",
                "plusk wod",
                "szum wod",
                "generuj dźwięk",
                "wygeneruj dźwięk",
                "przygotuj dźwięk",
                " sfx",
                "foley",
            )
        ),
        "music": any(
            k in t
            for k in (
                "piosenk",
                "muzyk",
                "nut",
                "refren",
                "śpiew",
                "spiew",
                "utwór",
                "utwor",
                "suno",
                "chór",
            )
        ),
        "graphics": any(k in t for k in ("grafik", "plakat", "obraz", "ilustrac", "poster", "okład", "oklad")),
        "video": any(k in t for k in ("wideo", "film", "storyboard", "kadr")),
        "poetry": any(k in t for k in ("wiersz", "poezj", "haiku")),
        "presentation": any(k in t for k in ("prezentac", "slajd", "powerpoint")),
        "study": any(k in t for k in ("opracow", "pogłęb", "pogleb", "notatki do lekcji", "koncepc", "konspekt", "tekst", "opis")),
    }
    true_keys = [k for k, v in mentions.items() if v]
    if len(true_keys) != 1:
        return None
    return true_keys[0]


def _history_shows_prior_generated_artifacts(history: list[tuple[str, str]]) -> bool:
    """Czy w historii są znaczniki z backendu o już zapisanych materiałach."""
    for role, content in history:
        if role != "assistant":
            continue
        c = content or ""
        if "[W tej odpowiedzi wygenerowano moduły:" in c or "[Pliki zapisane w bibliotece:" in c:
            return True
    return False


def _filter_incremental_redundant_tool_calls(
    user_message: str,
    history: list[tuple[str, str]],
    tool_calls: list[Any],
) -> list[Any]:
    """Gdy użytkownik dopisuje jeden typ materiału, usuń inne wywołania generate_* (oszczędność tokenów i plików)."""
    if not tool_calls:
        return tool_calls
    intent_mod = _narrow_incremental_generate_intent(user_message)
    if intent_mod is None:
        return tool_calls
    if not (
        _message_suggests_followup_addition(user_message)
        or _history_shows_prior_generated_artifacts(history)
    ):
        return tool_calls
    keep_name = _INTENT_MODULE_TO_GENERATE_TOOL.get(intent_mod)
    if not keep_name or keep_name not in TOOL_TO_MODULE:
        return tool_calls
    filtered: list[Any] = []
    removed = False
    for tc in tool_calls:
        name = tc.name or ""
        if name in TOOL_TO_MODULE and name != keep_name:
            removed = True
            logger.info(
                "Pominięto %s — wąska prośba kontynuacyjna (zostaje %s).",
                name,
                keep_name,
            )
            continue
        filtered.append(tc)
    if not removed:
        return tool_calls
    if not any((tc.name or "") == keep_name for tc in filtered):
        logger.info("Filtr kontynuacji cofnięty — brak wywołania %s w odpowiedzi modelu.", keep_name)
        return tool_calls
    return filtered


def _brief_file_label(mime: str | None, name: str) -> str:
    m = (mime or "").lower()
    nl = name.lower()
    if m.startswith("audio/") or nl.endswith(".mp3") or nl.endswith(".wav") or nl.endswith(".ogg"):
        return "nagranie audio"
    if m.startswith("image/"):
        return "obraz"
    if m.startswith("video/") or nl.endswith(".mp4") or nl.endswith(".webm"):
        return "wideo"
    if nl.endswith(".txt"):
        return "tekst (raport, metadane)"
    if nl.endswith(".json"):
        return "plik JSON"
    return "plik"


def _music_kie_status_note(
    extra: dict[str, Any],
    has_saved_audio: bool,
    result: Any,
    *,
    poll_enabled: bool,
    music_providers_configured: bool,
) -> str | None:
    """Komunikat przy braku zapisanego audio — KIE i/lub Lyria."""
    if has_saved_audio:
        return None
    if not music_providers_configured:
        return (
            "Generacja audio nie jest skonfigurowana (ustaw **KIE_API_KEY** i/lub **OPENROUTER_API_KEY** "
            "oraz włączoną Lyrię) — zapisano tylko materiał tekstowy."
        )
    parts: list[str] = []
    if extra.get("kie_error"):
        parts.append(f"KIE — problem przy uruchomieniu generacji:\n{str(extra['kie_error'])[:900]}")
    if extra.get("kie_download_error"):
        parts.append(f"KIE — nie udało się pobrać pliku audio:\n{str(extra['kie_download_error'])[:700]}")
    if extra.get("kie_download_errors"):
        kde = extra["kie_download_errors"]
        if isinstance(kde, list) and kde:
            parts.append("KIE — błędy pobierania wariantów:\n" + "\n".join(str(x)[:350] for x in kde[:5]))
    if extra.get("kie_poll_error"):
        parts.append(
            "KIE — zadanie nie zakończyło się powodzeniem albo zwrócono błąd:\n"
            f"{str(extra['kie_poll_error'])[:900]}"
        )
    if (
        result
        and getattr(result, "ok", False)
        and getattr(result, "task_id", None)
        and extra.get("kie_submitted")
        and not parts
    ):
        if not poll_enabled:
            parts.append(
                "Automatyczne oczekiwanie na MP3 jest wyłączone (KIE_MUSIC_POLL_TIMEOUT_SECONDS = 0). "
                "Gdy utwór będzie gotów, użyj taskId z pliku .txt w „Moje materiały” (import z KIE)."
            )
        else:
            st = extra.get("kie_poll_status")
            if st == "SUCCESS" and not extra.get("kie_audio_urls"):
                parts.append(
                    "KIE zgłosił zakończenie zadania, ale w odpowiedzi nie było jeszcze adresu audio. "
                    "Możesz ponowić import MP3 po taskId w „Moje materiały”."
                )
            else:
                parts.append(
                    "W ustawionym czasie nie pojawiło się gotowe audio od KIE — sprawdź saldo KIE i taskId w pliku .txt; "
                    "możesz ponowić import w „Moje materiały”."
                )
    ly_errs = extra.get("lyria_errors")
    if isinstance(ly_errs, list) and ly_errs:
        parts.append("OpenRouter Lyria:\n" + "\n".join(str(x)[:450] for x in ly_errs[:6]))
    if parts:
        return "\n\n".join(parts)[:2200]
    return None


def _sanitize_filename_stem(raw: str, max_len: int = 100) -> str:
    """Bezpieczna nazwa pliku (bez ścieżki, znaków zabronionych w Windows)."""
    s = (raw or "").strip()
    if not s:
        return ""
    s = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.rstrip(". ")
    if len(s) > max_len:
        s = s[:max_len].rstrip(". ")
    return s


async def _resolve_user_project_for_delete(
    session: AsyncSession, user_id: UUID, tool_args: dict[str, Any],
) -> tuple[ProjectORM | None, str | None]:
    """Dopasowanie projektu do usunięcia: ``project_id`` (UUID) albo dokładna ``project_name`` (bez wielkości liter)."""
    pid_raw = tool_args.get("project_id")
    if pid_raw not in (None, ""):
        try:
            uid = UUID(str(pid_raw).strip())
        except (ValueError, TypeError):
            return None, "Nieprawidłowy project_id — wymagany UUID."
        row = await session.get(ProjectORM, uid)
        if row is None or row.user_id != user_id:
            return None, "Projekt nie znaleziony lub nie należy do Ciebie."
        return row, None
    pname = tool_args.get("project_name")
    if pname is None or not str(pname).strip():
        return None, "Podaj **project_id** (UUID) albo **project_name** (dokładna nazwa z listy projektów)."
    q = str(pname).strip()
    stmt = (
        select(ProjectORM)
        .where(ProjectORM.user_id == user_id)
        .where(func.lower(ProjectORM.name) == q.lower())
    )
    rows = list((await session.scalars(stmt)).all())
    if len(rows) == 1:
        return rows[0], None
    if len(rows) == 0:
        return None, f"Nie znaleziono projektu o nazwie „{q}”."
    return None, f"Wiele projektów pasuje do „{q}” — podaj **project_id** (UUID)."


async def _resolve_search_project_scope(
    session: AsyncSession,
    user_id: UUID,
    tool_args: dict[str, Any],
    active_project_id: UUID | None,
) -> tuple[UUID | None, str | None]:
    """Zakres ``project_id`` dla ``semantic_search_chunks`` oraz ewentualna notka do odpowiedzi."""
    if tool_args.get("entire_library") is True:
        return None, None
    pid_raw = tool_args.get("project_id")
    if pid_raw not in (None, ""):
        try:
            uid = UUID(str(pid_raw).strip())
        except (ValueError, TypeError):
            return active_project_id, "Nieprawidłowy **project_id** w wyszukiwaniu — użyto domyślnego zakresu (aktywny katalog lub cała biblioteka)."
        row = await session.get(ProjectORM, uid)
        if row is None or row.user_id != user_id:
            return active_project_id, "Wskazany katalog nie istnieje lub nie należy do użytkownika — użyto domyślnego zakresu."
        return uid, None
    pname_raw = tool_args.get("project_name")
    if pname_raw is not None and str(pname_raw).strip():
        q = str(pname_raw).strip()
        stmt_exact = (
            select(ProjectORM)
            .where(ProjectORM.user_id == user_id)
            .where(func.lower(ProjectORM.name) == q.lower())
        )
        rows = list((await session.scalars(stmt_exact)).all())
        if len(rows) == 1:
            return rows[0].id, None
        stmt_like = (
            select(ProjectORM)
            .where(ProjectORM.user_id == user_id)
            .where(ProjectORM.name.ilike(f"%{q}%"))
        )
        rows = list((await session.scalars(stmt_like)).all())
        if len(rows) == 1:
            return rows[0].id, None
        if len(rows) == 0:
            return None, (
                f"Nie znaleziono katalogu pasującego do „{q}” — przeszukuję całą bibliotekę (bez „Omówienia tematu”)."
            )
        sample = ", ".join(f"„{r.name}”" for r in rows[:5])
        suffix = f" (+{len(rows) - 5} więcej)" if len(rows) > 5 else ""
        return None, (
            f"Wiele katalogów pasuje do „{q}”: {sample}{suffix}. Podaj dokładną nazwę lub UUID z listy — przeszukuję całą bibliotekę."
        )
    return active_project_id, None


async def _resolve_write_project_id(
    session: AsyncSession,
    user_id: UUID,
    tool_args: dict[str, Any],
    active_project_id: UUID | None,
) -> tuple[UUID | None, str | None]:
    """Katalog zapisu pliku: opcjonalny ``project_id`` z narzędzia lub katalog aktywny rozmowy."""
    pid_raw = tool_args.get("project_id")
    if pid_raw in (None, ""):
        return active_project_id, None
    try:
        uid = UUID(str(pid_raw).strip())
    except (ValueError, TypeError):
        return active_project_id, (
            "Nieprawidłowy **project_id** przy zapisie — użyto katalogu aktywnego w rozmowie "
            "(lub „Inne pliki”, gdy brak aktywnego)."
        )
    row = await session.get(ProjectORM, uid)
    if row is None or row.user_id != user_id:
        return active_project_id, (
            "Podany katalog zapisu nie istnieje lub nie należy do użytkownika — użyto katalogu aktywnego w rozmowie."
        )
    return uid, None


async def _build_projects_catalog_block(
    session: AsyncSession, user_id: UUID, active_project_id: UUID | None,
) -> str:
    """Lista katalogów użytkownika z liczbą plików — dla LLM (dopasowanie tematu do folderu)."""
    proj_stmt = (
        select(ProjectORM)
        .where(ProjectORM.user_id == user_id)
        .order_by(ProjectORM.created_at.desc())
    )
    projects = list((await session.scalars(proj_stmt)).all())
    cnt_rows = (
        await session.execute(
            select(FileAssetORM.project_id, func.count(FileAssetORM.id))
            .where(FileAssetORM.user_id == user_id)
            .group_by(FileAssetORM.project_id)
        )
    ).all()
    counts: dict[Any, int] = {pid: int(n) for pid, n in cnt_rows}
    loose = int(counts.get(None, 0))
    lines: list[str] = []
    if projects:
        lines.append("=== Katalogi użytkownika (foldery w „Moje materiały”) ===")
        for p in projects:
            desc = (p.description or "").replace("\n", " ").strip()
            if len(desc) > 220:
                desc = desc[:217].rstrip() + "…"
            n_files = int(counts.get(p.id, 0))
            tail = f" — {desc}" if desc else ""
            lines.append(f"- **id=`{p.id}`** | **{p.name}**{tail} | plików: {n_files}")
    lines.append(f'Pliki poza katalogami („Inne pliki”): {loose}.')
    if active_project_id:
        ap = next((x for x in projects if x.id == active_project_id), None)
        if ap:
            lines.append(
                f'**Katalog aktywny w tej rozmowie (UI):** „{ap.name}” (`{active_project_id}`). '
                "Domyślnie nowe pliki trafiają tutaj; możesz też podać inny **project_id** z listy powyżej "
                "w argumentach ``generate_*`` lub ``export_library_file`` — wtedy zapis do wskazanego katalogu."
            )
        else:
            lines.append(
                f"**Katalog aktywny w UI:** `{active_project_id}` (brak na liście — sprawdź w aplikacji)."
            )
    else:
        lines.append(
            "**Katalog aktywny w tej rozmowie:** brak — nowe pliki trafią do „Inne pliki”, "
            "chyba że w wywołaniu ``generate_*`` / ``export_library_file`` podasz **project_id** z listy albo użytkownik powiąże rozmowę z folderem w UI."
        )
    lines.append(
        "Gdy temat rozmowy pasuje do nazwy/opisu katalogu, wywołaj **search_library_fragments** z **project_id** "
        "(lub **project_name**). Przy niepewności — **ask_clarification** z propozycjami z listy."
    )
    return "\n".join(lines)


def _resolve_file_stem(module: str, tool_args: dict[str, Any] | None) -> str:
    """Tytuł pliku z argumentów narzędzia (LLM) lub sensowny fallback."""
    ta = tool_args or {}
    mt = ta.get("material_title")
    if isinstance(mt, str):
        stem = _sanitize_filename_stem(mt)
        if stem:
            return stem
    if module == "music":
        return _sanitize_filename_stem(str(ta.get("topic") or "muzyka")) or "muzyka"
    if module == "scenario":
        return _sanitize_filename_stem(str(ta.get("topic") or "scenariusz")) or "scenariusz"
    if module == "graphics":
        d = str(ta.get("description") or "grafika")[:140]
        return _sanitize_filename_stem(d) or "grafika"
    if module == "sound":
        d = str(ta.get("description") or ta.get("material_title") or "sfx")[:140]
        return _sanitize_filename_stem(d) or "sfx"
    if module == "video":
        d = str(ta.get("description") or "wideo")[:140]
        return _sanitize_filename_stem(d) or "wideo"
    if module == "poetry":
        return _sanitize_filename_stem(str(ta.get("topic") or "wiersz")) or "wiersz"
    if module == "presentation":
        return _sanitize_filename_stem(str(ta.get("topic") or "prezentacja")) or "prezentacja"
    if module == "study":
        return _sanitize_filename_stem(str(ta.get("topic") or "opracowanie")) or "opracowanie"
    return _sanitize_filename_stem(module) or module


def _clamp_duration(raw: Any, default: int = 8) -> int:
    """Bezpiecznie parsuje duration_seconds z args LLM — obsługuje None, float-string, 0."""
    if raw is None:
        return default
    try:
        return max(4, min(int(float(raw)), 8))
    except (TypeError, ValueError):
        return default


def _estimate_veo_cost_usd(duration_seconds: int) -> float:
    """Szacuje koszt generacji Veo — deleguje do publicznej funkcji adaptera."""
    from teacher_helper.infrastructure.veo_adapter import estimate_cost_usd
    s = get_settings()
    return estimate_cost_usd(
        model=s.veo_model,
        duration_seconds=duration_seconds,
        price_override=s.veo_price_per_second_usd,
    )


def _build_video_confirmation_message(args: dict[str, Any]) -> str:
    """Buduje wiadomość potwierdzającą koszt i parametry wideo do wyświetlenia użytkownikowi."""
    s = get_settings()
    duration = _clamp_duration(args.get("duration_seconds"))
    cost_usd = _estimate_veo_cost_usd(duration)
    model_label = s.veo_model
    resolution = (args.get("resolution") or "").strip() or s.veo_resolution

    characters: list[str] = args.get("characters") or []
    scene = (args.get("scene_description") or "").strip()
    events: list[str] = args.get("key_events") or []
    style = (args.get("style") or "").strip()

    chars_str = "\n".join(f"  - {c}" for c in characters) if characters else "  - (brak)"
    events_str = "\n".join(f"  {i + 1}. {e}" for i, e in enumerate(events)) if events else "  - (brak)"

    lines = [
        "## Potwierdzenie generacji wideo\n",
        "Przed uruchomieniem generowania wideo przedstawiam szczegóły i szacowany koszt:\n",
        f"**Model:** {model_label}  |  **Rozdzielczość:** {resolution}  |  **Czas trwania:** {duration} s",
        f"**Szacowany koszt:** ~${cost_usd:.2f} USD\n",
        f"**Postacie:**\n{chars_str}\n",
        f"**Scena/środowisko:** {scene}\n",
        f"**Zdarzenia (kolejność):**\n{events_str}",
    ]
    if style:
        lines.append(f"\n**Styl wizualny:** {style}")
    lines.append(
        "\n---\nCzy potwierdzasz generację? Napisz **tak** aby rozpocząć, lub **nie** aby zrezygnować."
    )
    return "\n".join(lines)


def _tool_call_sort_key(tc: Any) -> tuple[int, str]:
    name = tc.name or ""
    if name in ("prepare_create_teacher_project", "prepare_delete_teacher_project"):
        return (0, tc.id or "")
    if name == "search_library_fragments":
        return (1, tc.id or "")
    if name == "search_web":
        return (2, tc.id or "")
    # request_video_confirmation musi wystąpić przed generate_video (priorytet 2)
    if name == "request_video_confirmation":
        return (2, tc.id or "")
    if name in TOOL_TO_MODULE or name == "edit_presentation":
        return (3, tc.id or "")
    if name == "export_library_file":
        return (4, tc.id or "")
    if name in ("reply_to_user", "ask_clarification"):
        return (5, tc.id or "")
    return (3, tc.id or "")


_CLARIFICATION_BLOCKING_TOOLS = frozenset({
    "ask_clarification",
    "request_video_confirmation",
    "prepare_create_teacher_project",
    "prepare_delete_teacher_project",
})

_PAID_OR_FILE_SIDE_EFFECT_TOOLS = frozenset(TOOL_TO_MODULE.keys()) | frozenset({
    "edit_presentation",
    "export_library_file",
})

PAID_BUDGET_MODULES = frozenset({"music", "graphics", "video", "sound"})

MUSIC_CONFIRM_MARKER = "Czy potwierdzasz generację muzyki?"
_MUSIC_CONFIRM_RE = re.compile(r"^\s*(tak|yes|potwierdzam)\b", re.IGNORECASE)

_MONTHLY_LIMIT_FALLBACK = (
    "Osiągnięto miesięczny limit kosztu. Pominięto pozostałe płatne narzędzia."
)


def clarification_blocks_paid_tools(tool_names: set[str]) -> bool:
    """True when this turn asked to clarify / confirm / prepare a project — skip paid file tools."""
    return bool({n for n in tool_names if n} & _CLARIFICATION_BLOCKING_TOOLS)


def is_paid_budget_module(module: str) -> bool:
    return module in PAID_BUDGET_MODULES


def polish_monthly_limit_skip_message(detail: object) -> str:
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    return _MONTHLY_LIMIT_FALLBACK


async def monthly_cost_limit_user_message(session: AsyncSession, user_id: UUID) -> str | None:
    user = await session.get(UserORM, user_id)
    if user is None:
        return None
    try:
        await assert_user_within_monthly_cost_limit(session, user)
    except HTTPException as exc:
        return polish_monthly_limit_skip_message(exc.detail)
    return None


def history_confirms_music(history: list[tuple[str, str]]) -> bool:
    """Confirm only the last marker → next user turn, and only if that turn is last."""
    last_marker = -1
    for i, (role, content) in enumerate(history):
        if role == "assistant" and MUSIC_CONFIRM_MARKER in (content or ""):
            last_marker = i
    if last_marker < 0:
        return False
    for j in range(last_marker + 1, len(history)):
        role, content = history[j]
        if role == "user":
            return bool(_MUSIC_CONFIRM_RE.match(content or "")) and j == len(history) - 1
    return False


def music_generation_needs_confirm(tool_names: set[str], history: list[tuple[str, str]]) -> bool:
    if "generate_music" not in tool_names:
        return False
    return not history_confirms_music(history)


def estimate_music_confirm_cost_usd() -> float:
    s = get_settings()
    n = min(max(1, int(s.music_variants_per_provider)), 5)
    cost = float(s.kie_music_estimated_cost_usd) * n
    if s.openrouter_music_enabled:
        cost += float(s.openrouter_lyria_estimated_cost_usd) * n
    return cost


def _build_music_confirmation_message(args: dict[str, Any]) -> str:
    topic = (args.get("topic") or args.get("material_title") or "utwór edukacyjny").strip()
    s = get_settings()
    n = min(max(1, int(s.music_variants_per_provider)), 5)
    cost = estimate_music_confirm_cost_usd()
    return (
        "Przed uruchomieniem generowania muzyki (KIE / Lyria) przedstawiam szacunek kosztu.\n\n"
        f"**Temat:** {topic}\n"
        f"**Warianty na dostawcę:** {n}\n"
        f"**Szacowany koszt:** ~${cost:.2f} USD\n\n"
        f"---\n{MUSIC_CONFIRM_MARKER} Napisz **tak** aby rozpocząć, lub **nie** aby zrezygnować."
    )


# ---------------------------------------------------------------------------
# Wynik czatu
# ---------------------------------------------------------------------------

@dataclass
class ChatResult:
    reply: str
    created_file_ids: list[UUID]
    run_modules: list[str]
    needs_clarification: bool
    clarification_question: str | None
    dry_run: bool = False
    side_effects_skipped: bool = False
    linked_project_id: UUID | None = None
    pending_project_creation: dict[str, Any] | None = None
    pending_project_deletion: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

class ChatOrchestratorUseCase:
    def __init__(
        self,
        llm: LlmClientPort,
        storage: LocalStorage,
        image_gen: ImageGeneratorPort | None = None,
        video_gen: VideoGeneratorPort | None = None,
        music_gen: MusicGeneratorPort | None = None,
        sound_gen: SoundGeneratorPort | None = None,
        llm_modules: LlmClientPort | None = None,
        lyria_music: OpenRouterLyriaMusicGenerator | None = None,
    ) -> None:
        self._llm = llm
        self._llm_modules = llm_modules or llm
        self._storage = storage
        self._image_gen = image_gen
        self._video_gen = video_gen
        self._music_gen = music_gen
        self._sound_gen = sound_gen
        self._lyria_music = lyria_music

    # --- Główny punkt wejścia ---

    async def execute(
        self,
        session: AsyncSession,
        user_id: UUID,
        message: str,
        project_id: UUID | None = None,
        attached_file_ids: list[UUID] | None = None,
        history: list[tuple[str, str]] | None = None,
        dry_run: bool = False,
        trace_context: LangfuseTraceContext | None = None,
    ) -> ChatResult:
        attached_file_ids = attached_file_ids or []
        history = history or []

        logger.debug("Orchestrator.execute: user=%s project=%s msg=%r", user_id, project_id, message[:120])
        context_block = await self._build_context(session, user_id, message, attached_file_ids, project_id)
        logger.debug("Context block length: %d chars", len(context_block))
        await session.commit()  # same odczyty; połączenie wraca do puli na czas pracy modelu

        hist_cap = get_settings().chat_orchestrator_max_messages
        hist_slice = history[-hist_cap:] if hist_cap > 0 else history
        api_messages: list[dict[str, Any]] = [
            {"role": role, "content": content} for role, content in hist_slice
        ]
        user_content = f"{context_block}\n{message.strip()}" if context_block else message.strip()
        api_messages.append({"role": "user", "content": user_content})

        tools_eff = get_tool_definitions()
        sys_eff = orchestrator_system_prompt()
        logger.debug("Calling LLM (%s) with %d messages, %d tools", type(self._llm).__name__, len(api_messages), len(tools_eff))
        completion = await billed_completion(
            session, self._llm, user_id=user_id, call_kind="orchestrator", module_name=None,
            messages=api_messages, tools=tools_eff, system_text=sys_eff, user_text=user_content, dry_run=dry_run,
            trace_context=trace_context,
        )
        logger.debug(
            "LLM response: provider=%s model=%s finish=%s tool_calls=%d text_len=%d tokens=%s",
            completion.provider, completion.model, completion.finish_reason,
            len(completion.tool_calls), len(completion.text or ""),
            completion.resolved_total_tokens(),
        )

        if not dry_run and _should_retry_llm_for_library_persist(completion, message, history):
            logger.info(
                "Orchestrator: ponawiam wywołanie LLM — prośba o zapis w bibliotece lub kontynuacja (np. krótka) bez generate_*/export.",
            )
            tool_hint = _orchestrator_retry_persist_hint_from_history(message, history)
            correction = (
                "【Wymóg systemu】 Poprzednia odpowiedź nie wywołała narzędzia zapisującego plik w „Moje materiały”. "
                "Użytkownik oczekuje pliku. " + tool_hint
                + " **reply_to_user** i samo **search_library_fragments** **nie** zapisują pliku — nie twierdź, że plik "
                "już powstał, dopóki nie użyjesz **generate_*** (lub **export_library_file** / **edit_presentation**)."
            )
            api_retry = [*api_messages, {"role": "user", "content": correction}]
            completion = await billed_completion(
                session, self._llm,
                user_id=user_id,
                call_kind="orchestrator_retry",
                module_name=None,
                messages=api_retry, tools=tools_eff,
                system_text=sys_eff,
                user_text=f"{user_content}\n\n[retry_persist]\n{correction}",
                dry_run=dry_run,
                trace_context=trace_context,
            )
            logger.debug(
                "LLM retry (persist): tool_calls=%d text_len=%d",
                len(completion.tool_calls), len(completion.text or ""),
            )

        return await self._process_tool_calls(
            session, user_id, project_id, message, context_block, completion, dry_run, history,
            trace_context=trace_context,
        )

    # --- Budowanie kontekstu ---

    @staticmethod
    async def _build_context(
        session: AsyncSession, user_id: UUID, message: str,
        attached_file_ids: list[UUID], project_id: UUID | None,
    ) -> str:
        parts: list[str] = []
        ctx_attached = await load_attached_context(session, user_id, attached_file_ids, message)
        if ctx_attached:
            parts.append(f"=== Załączone pliki ===\n{ctx_attached}")
        parts.append(await _build_projects_catalog_block(session, user_id, project_id))
        return "\n".join(parts)

    # --- Przetwarzanie tool calls ---

    async def _process_tool_calls(
        self, session: AsyncSession, user_id: UUID, project_id: UUID | None,
        user_message: str, context: str, completion: Any, dry_run: bool,
        history: list[tuple[str, str]],
        trace_context: LangfuseTraceContext | None = None,
    ) -> ChatResult:
        if not completion.tool_calls:
            return ChatResult(
                reply=completion.text or "Przepraszam, nie zrozumiałem. Możesz powtórzyć?",
                created_file_ids=[], run_modules=[],
                needs_clarification=False, clarification_question=None, dry_run=dry_run,
                linked_project_id=None,
                pending_project_creation=None,
                pending_project_deletion=None,
            )

        reply_parts: list[str] = []
        created: list[UUID] = []
        run_modules: list[str] = []
        needs_clarification = False
        clarification_question: str | None = None
        side_effects_skipped = False
        active_project_id: UUID | None = project_id
        linked_project_id: UUID | None = None
        last_created_file_id: UUID | None = None
        dynamic_context = context
        pending_project_creation: dict[str, Any] | None = None
        pending_project_deletion: dict[str, Any] | None = None
        scenario_used_this_turn = False
        # Flaga: gdy request_video_confirmation pojawi się w tej turze,
        # blokuje generate_video — użytkownik musi najpierw potwierdzić.
        video_confirmation_pending = False

        tool_calls_in = list(completion.tool_calls)
        tool_calls_eff = _filter_incremental_redundant_tool_calls(user_message, history, tool_calls_in)
        sorted_calls = sorted(tool_calls_eff, key=_tool_call_sort_key)
        turn_names = {(tc.name or "") for tc in sorted_calls}
        skip_paid_tools = clarification_blocks_paid_tools(turn_names)
        budget_exhausted = False

        async def _abort_paid_tool(tool_name: str, tool_args: dict[str, Any]) -> bool:
            nonlocal side_effects_skipped, budget_exhausted, needs_clarification, clarification_question
            if tool_name not in _PAID_OR_FILE_SIDE_EFFECT_TOOLS:
                return False
            if skip_paid_tools:
                side_effects_skipped = True
                return True
            if tool_name == "generate_music" and music_generation_needs_confirm(turn_names, history):
                needs_clarification = True
                side_effects_skipped = True
                msg = _build_music_confirmation_message(tool_args)
                clarification_question = clarification_question or msg
                reply_parts.append(msg)
                return True
            module = TOOL_TO_MODULE.get(tool_name)
            if module and is_paid_budget_module(module):
                if budget_exhausted:
                    side_effects_skipped = True
                    return True
                limit_msg = await monthly_cost_limit_user_message(session, user_id)
                if limit_msg:
                    budget_exhausted = True
                    side_effects_skipped = True
                    reply_parts.append(limit_msg)
                    return True
            return False

        for call_idx, tc in enumerate(sorted_calls):
            logger.debug("Processing tool call: %s (id=%s) args_keys=%s", tc.name, tc.id, list(tc.arguments.keys()))
            if tc.name == "ask_clarification":
                needs_clarification = True
                q = tc.arguments.get("question", "")
                suggestions = tc.arguments.get("suggestions", [])
                clarification_question = q
                text = f"{q}\n\nMogę też przygotować: {', '.join(suggestions)}." if suggestions else q
                reply_parts.append(text)

            elif tc.name == "request_video_confirmation":
                needs_clarification = True
                video_confirmation_pending = True
                msg = _build_video_confirmation_message(tc.arguments)
                clarification_question = msg
                reply_parts.append(msg)

            elif tc.name == "reply_to_user":
                raw_msg = (tc.arguments.get("message") or "").strip()
                if (
                    len(raw_msg) > _REPLY_TO_USER_MAX_AFTER_TEXT_MODULE
                    and _TEXT_FILE_MODULES.intersection(run_modules)
                ):
                    logger.info(
                        "Pominięto długi reply_to_user — pełna treść jest w zapisanym pliku modułu (%s).",
                        ", ".join(sorted(_TEXT_FILE_MODULES.intersection(run_modules))),
                    )
                else:
                    reply_parts.append(raw_msg)

            elif tc.name == "search_library_fragments":
                q = (tc.arguments.get("query") or "").strip() or user_message.strip()
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append("[Dry-run] Wyszukiwanie w bibliotece zostało pominięte.")
                    continue
                search_scope_id, scope_note = await _resolve_search_project_scope(
                    session, user_id, tc.arguments, active_project_id,
                )
                if scope_note:
                    reply_parts.append(scope_note)
                try:
                    search_hits = await semantic_search_chunks(
                        session, user_id, q, top_k=8, project_id=search_scope_id,
                    )
                except Exception as exc:
                    logger.exception("search_library_fragments failed")
                    reply_parts.append(f"Nie udało się przeszukać biblioteki: {exc}")
                    continue
                scope_hint = (
                    f" (katalog: {search_scope_id})"
                    if search_scope_id is not None
                    else " (cała biblioteka)"
                )
                ctx_search = "\n\n".join(
                    f"[{c.file_asset.name}]: {c.text}"
                    for c, _ in search_hits if c.file_asset is not None
                )
                if ctx_search:
                    block = f"=== Fragmenty z biblioteki (zapytanie: {q}{scope_hint}) ===\n{ctx_search}"
                    n_fr = len(search_hits)
                    later_persist = any(
                        ((x.name or "") in _PERSIST_FILE_NAMES_FOR_SEARCH_HINT)
                        for x in sorted_calls[call_idx + 1 :]
                    )
                    if later_persist:
                        reply_parts.append(
                            f"Przeszukałem Twoją bibliotekę ({n_fr} fragmentów). "
                            "Fragmenty są w kontekście narzędzia generującego — nie powielam surowych cytatów w czacie."
                        )
                    else:
                        reply_parts.append(
                            f"Przeszukałem Twoją bibliotekę ({n_fr} fragmentów) i dołączyłem je do kontekstu. "
                            "Aby w „Moje materiały” trafił plik, w tej samej odpowiedzi potrzebne jest też właściwe **generate_*** "
                            "(np. **generate_presentation**). Samo wyszukanie nic nie zapisuje."
                        )
                    dynamic_context = f"{dynamic_context}\n{block}" if dynamic_context else block
                else:
                    reply_parts.append(
                        "(Brak trafnych fragmentów w zindeksowanej bibliotece — upewnij się, że pliki są przesłane i zindeksowane.)"
                    )

            elif tc.name == "search_web":
                q = (tc.arguments.get("query") or "").strip() or user_message.strip()
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append("[Dry-run] Wyszukiwanie w internecie zostało pominięte.")
                    continue
                hits, err = await run_web_search(q)
                if err:
                    reply_parts.append(err)
                if hits:
                    block = format_hits_for_llm(q, hits)
                    reply_parts.append(
                        f"Wyszukałem w internecie ({len(hits)} wyników) — przekazałem je do opracowania; "
                        "Pełna lista źródeł będzie w zapisanym pliku (ostatnia sekcja dokumentu)."
                    )
                    dynamic_context = f"{dynamic_context}\n{block}" if dynamic_context else block
                elif not err:
                    reply_parts.append("(Brak wyników wyszukiwania w internecie dla tego zapytania.)")

            elif tc.name == "prepare_create_teacher_project":
                pname = (tc.arguments.get("name") or "").strip()
                if not pname:
                    reply_parts.append("Nie podano nazwy projektu.")
                    continue
                desc = tc.arguments.get("description")
                desc_str = str(desc).strip() if desc else None
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append(f"[Dry-run] Przygotowano by propozycję projektu „{pname}”.")
                    continue
                s = get_settings()
                token = create_project_creation_token(
                    user_id=user_id, name=pname, description=desc_str,
                )
                pending_project_creation = {
                    "confirmation_token": token,
                    "expires_in_seconds": s.confirmation_token_expire_minutes * 60,
                    "summary": f"Czy utworzyć projekt „{pname}”?",
                    "name": pname,
                    "description": desc_str or "",
                }
                reply_parts.append(
                    f"Przygotowałem propozycję projektu **„{pname}”**."
                    + (f" Opis: _{desc_str}_." if desc_str else "")
                    + "\n\nPotwierdź **utworzenie** przyciskiem pod tą odpowiedzią albo w zakładce „Moje materiały” "
                    "(bez potwierdzenia projekt **nie** powstanie). Dopiero po utworzeniu mogę zapisywać kolejne "
                    "pliki do tego folderu."
                )

            elif tc.name == "prepare_delete_teacher_project":
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append("[Dry-run] Usunięcie projektu byłoby tylko zaplanowane.")
                    continue
                proj_row, err = await _resolve_user_project_for_delete(session, user_id, tc.arguments)
                if err or proj_row is None:
                    reply_parts.append(err or "Nie udało się zidentyfikować projektu.")
                    continue
                n_files = await session.scalar(
                    select(func.count())
                    .select_from(FileAssetORM)
                    .where(FileAssetORM.project_id == proj_row.id)
                )
                nf = int(n_files or 0)
                s = get_settings()
                del_tok = create_resource_confirmation_token(
                    user_id=user_id,
                    action=ACTION_DELETE_PROJECT,
                    resource_type=RESOURCE_PROJECT,
                    resource_id=proj_row.id,
                )
                files_summary = (
                    f" Powiązane pliki ({nf}) zostaną trwale usunięte z biblioteki i indeksu."
                    if nf
                    else " W folderze nie ma plików — usunięty zostanie tylko projekt."
                )
                pending_project_deletion = {
                    "confirmation_token": del_tok,
                    "expires_in_seconds": s.confirmation_token_expire_minutes * 60,
                    "summary": f"Czy na pewno usunąć projekt „{proj_row.name}”?{files_summary}",
                    "project_id": str(proj_row.id),
                    "project_name": proj_row.name,
                }
                reply_parts.append(
                    f"Przygotowałem usunięcie projektu **„{proj_row.name}”**.{files_summary}"
                    "\n\nPotwierdź przyciskiem pod odpowiedzią lub w „Moje materiały” — bez potwierdzenia projekt **nie** "
                    "zostanie usunięty."
                )

            elif tc.name == "export_library_file":
                if await _abort_paid_tool(tc.name, tc.arguments):
                    continue
                fmt = (tc.arguments.get("format") or "pdf").lower().strip()
                fid_raw = tc.arguments.get("file_id")
                fid: UUID | None = None
                if fid_raw:
                    try:
                        fid = UUID(str(fid_raw).strip())
                    except (ValueError, TypeError):
                        reply_parts.append("Nieprawidłowy file_id do eksportu.")
                        continue
                else:
                    fid = last_created_file_id
                if fid is None:
                    reply_parts.append(
                        "Brak pliku do eksportu — podaj file_id (UUID) lub najpierw wygeneruj plik w tej samej odpowiedzi."
                    )
                    continue
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append(f"[Dry-run] Eksport do {fmt} byłby wykonany.")
                else:
                    try:
                        write_pid, write_note = await _resolve_write_project_id(
                            session, user_id, tc.arguments, active_project_id,
                        )
                        if write_note:
                            reply_parts.append(write_note)
                        new_fid = await persist_export_as_new_file(
                            session, user_id, fid, write_pid, fmt, self._storage,
                        )
                        created.append(new_fid)
                        last_created_file_id = new_fid
                        reply_parts.append(f"Zapisano eksport ({fmt}) w bibliotece.")
                    except ValueError as exc:
                        reply_parts.append(str(exc))

            elif tc.name == "edit_presentation":
                if await _abort_paid_tool(tc.name, tc.arguments):
                    continue
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append("[Symulacja] **edit_presentation** — pliki by nie powstały.")
                else:
                    write_pid, write_note = await _resolve_write_project_id(
                        session, user_id, tc.arguments, active_project_id,
                    )
                    if write_note:
                        reply_parts.append(write_note)
                    try:
                        e_fids, e_note = await self._handle_edit_presentation(
                            session, user_id, write_pid, user_message, dynamic_context, tc.arguments,
                            last_created_in_turn=last_created_file_id,
                            trace_context=trace_context,
                        )
                    except BudgetExceeded as exc:
                        side_effects_skipped = True
                        reply_parts.append(str(exc))
                        break
                    if e_fids:
                        for ef in e_fids:
                            created.append(ef)
                            last_created_file_id = ef
                        run_modules.append("presentation")
                        reply_body = await self._reply_for_saved_module(
                            session, "presentation", tc.arguments, e_fids,
                        )
                        if e_note:
                            reply_body = f"{reply_body}\n\n{e_note}"
                        reply_parts.append(reply_body)
                    else:
                        reply_parts.append(
                            e_note
                            or "Nie udało się zapisać poprawionej prezentacji (brak wyników albo błąd wykonania)."
                        )

            elif tc.name in TOOL_TO_MODULE:
                if await _abort_paid_tool(tc.name, tc.arguments):
                    continue
                module = TOOL_TO_MODULE[tc.name]
                if tc.name == "generate_video" and video_confirmation_pending:
                    logger.info(
                        "Zablokowano generate_video — request_video_confirmation w tej samej turze; "
                        "czekamy na potwierdzenie użytkownika."
                    )
                    reply_parts.append(
                        "Generowanie wideo zostanie uruchomione po Twojej odpowiedzi — "
                        "potwierdź powyższe szczegóły i koszt."
                    )
                    continue
                if tc.name == "generate_scenario":
                    if scenario_used_this_turn:
                        logger.info("Pominięto zduplikowane generate_scenario w tej samej turze czatu")
                        reply_parts.append(
                            "Pominięto dodatkowe wywołanie **generate_scenario** — w jednej odpowiedzi "
                            "backend zapisuje co najwyżej **jeden** scenariusz."
                        )
                        continue
                    scenario_used_this_turn = True
                run_modules.append(module)
                if dry_run:
                    side_effects_skipped = True
                    reply_parts.append(
                        f"[Symulacja] Moduł **{module}** zostałby uruchomiony — pliki oraz wywołania KIE/Lyria **nie** są wykonywane."
                    )
                else:
                    write_pid, write_note = await _resolve_write_project_id(
                        session, user_id, tc.arguments, active_project_id,
                    )
                    if write_note:
                        reply_parts.append(write_note)
                    try:
                        mod_fids, mod_note = await self._run_module(
                            session, user_id, write_pid, module, user_message, dynamic_context, tc.arguments,
                            trace_context=trace_context,
                        )
                    except BudgetExceeded as exc:
                        side_effects_skipped = True
                        reply_parts.append(str(exc))
                        run_modules.pop()
                        break
                    if mod_fids:
                        for mod_fid in mod_fids:
                            created.append(mod_fid)
                            last_created_file_id = mod_fid
                        reply_body = await self._reply_for_saved_module(
                            session, module, tc.arguments, mod_fids,
                        )
                        if mod_note:
                            reply_body = f"{reply_body}\n\n{mod_note}"
                        reply_parts.append(reply_body)
                    else:
                        if mod_note:
                            reply_parts.append(mod_note)
                        else:
                            reply_parts.append(
                                f"Moduł **{module}** nie zapisał pliku (pominięto lub błąd konfiguracji). "
                                "Sprawdź klucze LLM modułów i logi serwera."
                            )

        if completion.text and not reply_parts:
            reply_parts.append(completion.text)
        if not reply_parts and run_modules:
            reply_parts.append(f"Przygotowuję: {', '.join(run_modules)}.")

        return ChatResult(
            reply="\n\n".join(reply_parts) or "Gotowe!",
            created_file_ids=created, run_modules=run_modules,
            needs_clarification=needs_clarification, clarification_question=clarification_question,
            dry_run=dry_run, side_effects_skipped=side_effects_skipped,
            linked_project_id=linked_project_id,
            pending_project_creation=pending_project_creation,
            pending_project_deletion=pending_project_deletion,
        )

    async def _reply_for_saved_module(
        self,
        session: AsyncSession,
        module: str,
        tool_args: dict[str, Any],
        file_ids: list[UUID],
    ) -> str:
        stmt = select(FileAssetORM).where(FileAssetORM.id.in_(file_ids))
        rows = list((await session.scalars(stmt)).all())
        by_id = {r.id: r for r in rows}
        ordered = [by_id[i] for i in file_ids if i in by_id]
        if not ordered:
            return _MODULE_REPLY_FALLBACK.get(
                module,
                f'Zapisano materiał w „Moje materiały” (moduł {module}).',
            )
        mt = (tool_args.get("material_title") or "").strip()
        topic = (tool_args.get("topic") or "").strip()
        if mt:
            head = f"Przygotowałem materiał: „{mt}”."
        elif topic:
            head = f"Przygotowałem materiał: „{topic}”."
        else:
            head = "Zapisałem pliki w bibliotece."
        lines: list[str] = [head, "", "Znajdziesz je w zakładce „Moje materiały”:"]
        for r in ordered:
            lines.append(f"• {r.name} — {_brief_file_label(r.mime_type, r.name)}")
        if module == "music":
            has_audio = any((r.mime_type or "").lower().startswith("audio/") for r in ordered)
            if has_audio:
                lines.append(
                    "\nDołączono pliki audio: **KIE** (.mp3) i/lub **Lyria (Gemini)** — pobierzesz je pod wiadomością albo w „Moje materiały”."
                )
            else:
                lines.append(
                    "\nW pliku .txt jest m.in. tekst piosenki, styl oraz (jeśli KIE przyjęło zadanie) identyfikator taskId "
                    "i odpowiedź API; przy Lyrii — komunikaty z OpenRouter. Sprawdź też ewentualne błędy pobierania audio."
                )
        elif module == "graphics":
            lines.append("\nMożesz pobrać obraz przyciskiem pod wiadomością.")
        elif module == "sound":
            lines.append("\nTo krótki efekt dźwiękowy (SFX z ElevenLabs) — pobierzesz go przyciskiem pod wiadomością.")
        elif module == "video":
            dur = tool_args.get("duration_seconds")
            res = (tool_args.get("resolution") or "").strip()
            s = get_settings()
            dur_str = f"{_clamp_duration(dur)} s" if dur is not None else "do 8 s"
            res_str = res or s.veo_resolution
            lines.append(
                f"\nWideo ({dur_str}, {res_str}) wygenerowane przez **{s.veo_model}** — "
                "pobierzesz je przyciskiem pod wiadomością."
            )
        elif module == "presentation":
            lines.append(
                "\nZapisałem **.pptx**, plik planu (JSON, *plan* w nazwie) oraz **PDF planu** (zarys tytułu, opis i slajdy). "
                "W **.pptx** mogą być osadzone ilustracje (do 10) wygenerowane z planu, gdy w konfiguracji jest **OpenRouter** do grafiki. "
                "Edycja: **edit_presentation**; dodatkowy PDF z PPTX: **export_library_file** (treść wyciągnięta ze slajdów)."
            )
        else:
            lines.append("\nMożesz pobrać pliki przyciskami pod tą wiadomością.")
        return "\n".join(lines)

    # --- Uruchamianie modułu generowania ---

    async def _run_module(
        self, session: AsyncSession, user_id: UUID, project_id: UUID | None,
        module: str, user_message: str, context: str, tool_args: dict[str, Any],
        trace_context: LangfuseTraceContext | None = None,
    ) -> tuple[list[UUID], str | None]:
        mod = module.lower().strip()
        if mod == "sound":
            return await self._handle_sound_effect(session, user_id, project_id, tool_args, trace_context=trace_context)
        if mod == "presentation":
            return await self._handle_presentation(
                session, user_id, project_id, user_message, context, tool_args,
                trace_context=trace_context,
            )
        sys_prompt = MODULE_SYSTEM_PROMPTS.get(mod)
        if not sys_prompt:
            logger.warning("No system prompt for module %r — skipping", mod)
            return [], None

        args_for_prompt = dict(tool_args) if tool_args else {}
        args_for_prompt.pop("project_id", None)
        args_str = json.dumps(args_for_prompt, ensure_ascii=False) if args_for_prompt else ""
        user_part = f"Kontekst:\n{context}\n\nParametry:\n{args_str}\n\nProśba:\n{user_message}"
        logger.debug("Running module %r via %s", mod, type(self._llm_modules).__name__)
        mod_completion = await billed_completion(
            session, self._llm_modules, user_id=user_id, call_kind="module", module_name=mod,
            system_text=sys_prompt, user_text=user_part,
            trace_context=trace_context,
        )
        logger.debug(
            "Module %r result: provider=%s model=%s text_len=%d tokens=%s finish=%s",
            mod, mod_completion.provider, mod_completion.model,
            len(mod_completion.text or ""), mod_completion.resolved_total_tokens(),
            mod_completion.finish_reason,
        )
        content = mod_completion.text if mod_completion.text is not None else ""
        trunc_note: str | None = None
        if (mod_completion.finish_reason or "").lower() == "length":
            trunc_note = (
                "**Uwaga:** odpowiedź modelu mogła zostać ucięta na limicie długości — koniec pliku może być niepełny. "
                "Spróbuj krótszego zakresu (np. „tylko biografia + dwa wiersze”) albo zwiększ "
                "**OPENROUTER_MODULE_MAX_COMPLETION_TOKENS** w konfiguracji serwera."
            )

        if mod == "graphics":
            return [await self._handle_graphics(session, user_id, project_id, content, tool_args)], None
        if mod == "video":
            return [await self._handle_video(session, user_id, project_id, content, tool_args)], None
        if mod == "music":
            return await self._handle_music(session, user_id, project_id, content, tool_args)
        body = extract_text_module_content(content) if isinstance(content, str) else ""
        stem = _resolve_file_stem(mod, tool_args)
        docx = await run_file_work(text_to_docx, body, stem)
        fid = await self._persist_file(
            session, user_id, project_id, mod,
            data=docx,
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ext="docx",
            extra={"module": mod, "tool_args": tool_args, "format": "docx"},
            index_override=body[:20000],
        )
        return [fid], trunc_note

    async def _embed_presentation_images(
        self, session: AsyncSession, spec: dict[str, Any], user_id: UUID
    ) -> dict[int, bytes]:
        """Pierwsze N slajdów z ``include_image`` + ``image_hint`` (N = ``presentation_max_embedded_images``)."""
        s = get_settings()
        cap = int(s.presentation_max_embedded_images)
        if cap <= 0:
            return {}
        if self._image_gen is None:
            return {}
        out: dict[int, bytes] = {}
        work: list[tuple[int, str]] = []
        for i, sl in enumerate(spec.get("slides") or []):
            if not isinstance(sl, dict):
                continue
            if not sl.get("include_image"):
                continue
            hint = (sl.get("image_hint") or "").strip()
            if not hint:
                continue
            if len(work) >= cap:
                break
            title = (sl.get("title") or "").strip()
            if title:
                p = f"Ilustracja edukacyjna do slajdu (prezentacja): {title}. {hint}"
            else:
                p = f"Ilustracja edukacyjna do prezentacji: {hint}"
            work.append((i, p[:8000]))
        gen = self._image_gen
        for idx, prompt in work:
            try:
                async with reserve(session, user_id, IMAGE_USD) as hold:
                    result = await gen.generate(
                        prompt, style=None, size="1248x832", user_id=user_id
                    )
                    await hold.media("openrouter", result.model, "presentation_image", result.cost_usd)
                if result.image_data:
                    out[idx] = result.image_data
            except BudgetExceeded:
                break
            except Exception as exc:
                logger.warning("Grafika do slajdu %s: %s", idx, str(exc)[:500])
        return out

    async def _handle_presentation(
        self,
        session: AsyncSession,
        user_id: UUID,
        project_id: UUID | None,
        user_message: str,
        context: str,
        tool_args: dict[str, Any],
        trace_context: LangfuseTraceContext | None = None,
    ) -> tuple[list[UUID], str | None]:
        sys_prompt = MODULE_SYSTEM_PROMPTS["presentation"]
        args_for_prompt = dict(tool_args) if tool_args else {}
        args_for_prompt.pop("project_id", None)
        args_str = json.dumps(args_for_prompt, ensure_ascii=False) if args_for_prompt else ""
        user_part = f"Kontekst:\n{context}\n\nParametry:\n{args_str}\n\nProśba:\n{user_message}"
        mod_completion = await billed_completion(
            session, self._llm_modules, user_id=user_id, call_kind="module", module_name="presentation",
            system_text=sys_prompt, user_text=user_part,
            trace_context=trace_context,
        )
        content = mod_completion.text if mod_completion.text is not None else ""
        trunc_note: str | None = None
        if (mod_completion.finish_reason or "").lower() == "length":
            trunc_note = (
                "**Uwaga:** odpowiedź modelu mogła zostać ucięta — skróć zapytanie lub zwiększ "
                "**OPENROUTER_MODULE_MAX_COMPLETION_TOKENS**."
            )
        spec = parse_presentation_json(content)
        if spec is None and content.strip().startswith("{"):
            try:
                spec = normalize_presentation_spec(json.loads(content))
            except (json.JSONDecodeError, TypeError, ValueError):
                spec = None

        slide_imgs: dict[int, bytes] = {}
        if spec is not None:
            s_pres = get_settings()
            image_cap = int(s_pres.presentation_max_embedded_images)
            planned_image_count = min(
                image_cap,
                sum(
                    1
                    for slide in spec.get("slides") or []
                    if isinstance(slide, dict)
                    and slide.get("include_image")
                    and (slide.get("image_hint") or "").strip()
                ),
            )
            if int(s_pres.presentation_max_embedded_images) > 0 and self._image_gen is not None:
                try:
                    slide_imgs = await self._embed_presentation_images(session, spec, user_id)
                except Exception as exc:
                    logger.warning("PPTX osadzanie grafik: %s", str(exc)[:400])
            if len(slide_imgs) < planned_image_count:
                image_note = (
                    f"Nie udało się wygenerować wszystkich ilustracji ({len(slide_imgs)}/{planned_image_count}). "
                    "Prezentacja używa w tych miejscach pełnego układu tekstowego bez opisów technicznych."
                )
                trunc_note = f"{trunc_note}\n\n{image_note}" if trunc_note else image_note
            try:
                pptx_b = await run_file_work(partial(spec_to_pptx_bytes, spec, slide_images=slide_imgs))
            except Exception as exc:
                logger.exception("spec_to_pptx_bytes: %s", exc)
                spec = None
                pptx_b = b""
        else:
            pptx_b = b""

        if not spec:
            body = content if isinstance(content, str) else ""
            if not (body and body.strip()):
                return [], "Model nie zwrócił treści prezentacji (spróbuj ponowić lub dopracuj **topic** w narzędziu)."
            stem = _resolve_file_stem("presentation", tool_args)
            try:
                pptx_b = await run_file_work(text_to_pptx, body, stem)
            except Exception as exc:
                logger.warning("text_to_pptx fallback: %s", exc)
                pptx_b = b""
            extra = {"module": "presentation", "tool_args": tool_args, "format": "markdown_fallback"}
            plan_id = await self._persist_file(
                session, user_id, project_id, "presentation",
                data=body.encode("utf-8"), mime="text/plain; charset=utf-8", ext="txt",
                extra=extra, index_override=body[:20000],
            )
            try:
                pdf_plan = await run_file_work(text_to_pdf, body, stem)
            except Exception as exc:
                logger.warning("text_to_pdf (plan fallback): %s", exc)
                pdf_plan = b""
            ids_fb: list[UUID] = [plan_id]
            if pdf_plan:
                extra_pdf = {**extra, "file_stem_suffix": "plan_pdf", "companion": "plan_txt", "companion_id": str(plan_id)}
                pdf_id = await self._persist_file(
                    session, user_id, project_id, "presentation",
                    data=pdf_plan, mime="application/pdf", ext="pdf",
                    extra=extra_pdf, index_override=body[:20000],
                )
                ids_fb.append(pdf_id)
            if not pptx_b:
                return ids_fb, trunc_note
            extra_px = {**extra, "file_stem_suffix": "slajdy", "companion": "plan_txt", "companion_id": str(plan_id)}
            pptx_id = await self._persist_file(
                session, user_id, project_id, "presentation",
                data=pptx_b, mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ext="pptx", extra=extra_px, index_override=None,
            )
            ids_fb.append(pptx_id)
            return ids_fb, trunc_note

        plan_text = spec_to_json_text(spec)
        extra = {"module": "presentation", "tool_args": tool_args, "format": "json_spec", "role": "plan_source"}
        plan_id = await self._persist_file(
            session, user_id, project_id, "presentation",
            data=plan_text.encode("utf-8"), mime="text/plain; charset=utf-8", ext="txt",
            extra={**extra, "file_stem_suffix": "plan"},
            index_override=plan_text[:20000],
        )
        plan_plain = spec_to_readable_plan_text(spec)
        pdf_title = (spec.get("title") or _resolve_file_stem("presentation", tool_args))[:500]
        try:
            pdf_bytes = await run_file_work(text_to_pdf, plan_plain, pdf_title)
        except Exception as exc:
            logger.warning("text_to_pdf (plan): %s", exc)
            pdf_bytes = b""
        plan_pdf_id: UUID | None = None
        if pdf_bytes:
            extra_pdf = {
                **extra,
                "file_stem_suffix": "plan_pdf",
                "companion": "json_plan",
                "companion_id": str(plan_id),
                "format": "plan_pdf",
            }
            plan_pdf_id = await self._persist_file(
                session, user_id, project_id, "presentation",
                data=pdf_bytes, mime="application/pdf", ext="pdf",
                extra=extra_pdf, index_override=plan_plain[:20000],
            )
        extra_px = {
            "module": "presentation",
            "tool_args": tool_args,
            "format": "pptx",
            "file_stem_suffix": "slajdy",
            "companion": "json_plan",
            "companion_id": str(plan_id),
            "pptx_embedded_image_count": len(slide_imgs),
        }
        pptx_id = await self._persist_file(
            session, user_id, project_id, "presentation",
            data=pptx_b, mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ext="pptx", extra=extra_px, index_override=plan_plain[:20000],
        )
        out_ids: list[UUID] = [plan_id]
        if plan_pdf_id is not None:
            out_ids.append(plan_pdf_id)
        out_ids.append(pptx_id)
        return out_ids, trunc_note

    def _load_presentation_spec_from_file(
        self, raw: bytes, name_lower: str,
    ) -> dict[str, Any] | None:
        if name_lower.endswith(".pptx"):
            return pptx_to_spec(raw)
        if not name_lower.endswith((".txt", ".md", ".json")):
            return None
        text = raw.decode("utf-8", errors="replace")
        spec = parse_presentation_json(text)
        if spec is not None:
            return spec
        try:
            return normalize_presentation_spec(json.loads(text))
        except (json.JSONDecodeError, TypeError):
            return None

    async def _handle_edit_presentation(
        self,
        session: AsyncSession,
        user_id: UUID,
        project_id: UUID | None,
        user_message: str,
        context: str,
        tool_args: dict[str, Any],
        last_created_in_turn: UUID | None = None,
        trace_context: LangfuseTraceContext | None = None,
    ) -> tuple[list[UUID], str | None]:
        sn_raw = tool_args.get("slide_number")
        try:
            slide_number = int(sn_raw) if sn_raw is not None else 0
        except (TypeError, ValueError):
            slide_number = 0
        instruction = (tool_args.get("instruction") or "").strip()
        if slide_number < 1 or not instruction:
            return [], "Wymagane są co najmniej **slide_number** (od 1) i **instruction**."
        fid_raw = tool_args.get("file_id")
        fid: UUID | None = None
        if fid_raw not in (None, ""):
            try:
                fid = UUID(str(fid_raw).strip())
            except (ValueError, TypeError):
                return [], "Nieprawidłowy **file_id** (oczekiwany UUID)."
        else:
            fid = last_created_in_turn
        if fid is None:
            return (
                [],
                "Podaj **file_id** (PPTX albo plik *plan*) albo w tej samej odpowiedzi najpierw wywołaj **generate_presentation**, "
                "żeby domyślnie wskazać ostatnio zapisany plik.",
            )
        row = await session.get(FileAssetORM, fid)
        if not row or row.user_id != user_id:
            return [], "Plik nie istnieje lub nie należy do Ciebie."
        raw = await self._storage.get(row.storage_key)
        name_l = (row.name or "").lower()
        source_images: dict[int, bytes] = {}
        try:
            if name_l.endswith(".pptx"):
                spec, source_images = await run_file_work(pptx_to_spec_and_images, raw)
            else:
                spec = await run_file_work(self._load_presentation_spec_from_file, raw, name_l)
        except DocumentTooLarge as exc:
            return [], str(exc)
        if not spec:
            return [], "Nie udało się odczytać prezentacji. Użyj pliku **.pptx** albo pliku planu (JSON z *plan* w nazwie) z **Moje materiały**."
        n_content = len(spec.get("slides") or [])
        n_total = 1 + n_content
        if slide_number > n_total:
            return (
                [],
                f"Ten plik ma {n_total} slajd(ów) (numeracja: 1 = okładka, dalej treść). Wskaż w zakresie 1–{n_total}.",
            )
        edit_payload: dict[str, Any] = {
            "spec": spec,
            "slide_to_edit_1based": slide_number,
            "hint_slajd_1_to_okladka_merytoryczne_od_2": True,
            "mapowanie": "2 → slides[0], 3 → slides[1], itd.",
            "instruction": instruction,
            "nazwa_pliku_zrodlowego": row.name,
        }
        user_part = (
            f"Kontekst (skrót):\n{context[:10000]}\n\nDane (JSON) do modyfikacji:\n"
            f"{json.dumps(edit_payload, ensure_ascii=False)[:50000]}\n\nOryginalna prośba użytkownika (cała wiadomość):"
            f"\n{user_message}\n"
        )
        comp = await billed_completion(
            session, self._llm_modules, user_id=user_id, call_kind="module", module_name="presentation_edit",
            system_text=PRESENTATION_EDIT_SYSTEM, user_text=user_part,
            trace_context=trace_context,
        )
        new_spec = parse_presentation_json(comp.text or "")
        if not new_spec:
            return [], "Model nie zwrócił poprawnej zaktualizowanej specyfikacji — doprecyzuj polecenie (lub wskaż właściwy plik PPTX / planu)."
        new_spec = ensure_theme_persisted(new_spec, spec)
        new_spec = normalize_presentation_spec(new_spec)
        if not new_spec:
            return [], "Odpowiedź modelu nie da się ułożyć w poprawną specyfikację (JSON). Spróbuj jeszcze raz."
        image_preservation_note: str | None = None
        try:
            old_slides = spec.get("slides") or []
            new_slides = new_spec.get("slides") or []
            edited_content_idx = slide_number - 2 if slide_number >= 2 else None
            stable_order = len(old_slides) == len(new_slides) and all(
                idx == edited_content_idx or old.get("title") == new.get("title")
                for idx, (old, new) in enumerate(zip(old_slides, new_slides, strict=True))
            )
            preserved_images = {}
            if stable_order:
                preserved_images = {
                    idx: image
                    for idx, image in source_images.items()
                    if idx < len(new_slides) and new_slides[idx].get("include_image")
                }
            elif source_images:
                image_preservation_note = (
                    "Układ lub kolejność slajdów zmieniły się, więc wcześniejsze obrazy nie zostały "
                    "automatycznie przypisane do nowych slajdów."
                )
            pptx_b = await run_file_work(
                partial(spec_to_pptx_bytes, new_spec, slide_images=preserved_images)
            )
        except Exception as exc:
            logger.exception("edit spec_to_pptx: %s", exc)
            return [], f"Nie udało się złożyć pliku PPTX: {exc!s:.200}"
        plan_text = spec_to_json_text(new_spec)
        extra = {
            "module": "presentation",
            "tool_args": tool_args,
            "format": "json_spec",
            "role": "plan_source",
            "edited_from_file_id": str(fid),
        }
        plan_id = await self._persist_file(
            session, user_id, project_id, "presentation",
            data=plan_text.encode("utf-8"), mime="text/plain; charset=utf-8", ext="txt",
            extra={**extra, "file_stem_suffix": "plan"},
            index_override=plan_text[:20000],
        )
        plan_plain = spec_to_readable_plan_text(new_spec)
        pdf_title = (new_spec.get("title") or _resolve_file_stem("presentation", tool_args))[:500]
        try:
            pdf_bytes = await run_file_work(text_to_pdf, plan_plain, pdf_title)
        except Exception as exc:
            logger.warning("text_to_pdf (edit plan): %s", exc)
            pdf_bytes = b""
        plan_pdf_id: UUID | None = None
        if pdf_bytes:
            extra_pdf = {
                **extra,
                "file_stem_suffix": "plan_pdf",
                "companion": "json_plan",
                "companion_id": str(plan_id),
                "format": "plan_pdf",
            }
            plan_pdf_id = await self._persist_file(
                session, user_id, project_id, "presentation",
                data=pdf_bytes, mime="application/pdf", ext="pdf",
                extra=extra_pdf, index_override=plan_plain[:20000],
            )
        extra_px = {
            "module": "presentation",
            "tool_args": tool_args,
            "format": "pptx",
            "file_stem_suffix": "slajdy",
            "companion": "json_plan",
            "companion_id": str(plan_id),
            "edited_from_file_id": str(fid),
        }
        idx_pptx = (plan_plain or await run_file_work(extract_pptx_plain_text, pptx_b) or plan_text)[:20000]
        pptx_id = await self._persist_file(
            session, user_id, project_id, "presentation",
            data=pptx_b, mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ext="pptx", extra=extra_px, index_override=idx_pptx,
        )
        out_e: list[UUID] = [plan_id]
        if plan_pdf_id is not None:
            out_e.append(plan_pdf_id)
        out_e.append(pptx_id)
        return out_e, image_preservation_note

    async def _handle_sound_effect(
        self,
        session: AsyncSession,
        user_id: UUID,
        project_id: UUID | None,
        tool_args: dict[str, Any],
        trace_context: LangfuseTraceContext | None = None,
    ) -> tuple[list[UUID], str | None]:
        gen = self._sound_gen
        if gen is None:
            return [], (
                "Krótkie efekty dźwiękowe wymagają **ELEVENLABS_API_KEY** w konfiguracji serwera. "
                "Możesz też wywołać **POST /v1/sound/generate** z API."
            )
        desc = (tool_args.get("description") or "").strip()
        if not desc:
            return [], "Brak **description** efektu (np. plusk wody, deszcz)."
        dur_raw = tool_args.get("duration_seconds", 8)
        try:
            dur = int(dur_raw)
        except (TypeError, ValueError):
            dur = 8
        cap = int(get_settings().elevenlabs_sound_max_duration_seconds)
        cap = max(1, min(cap, 30))
        dur = max(1, min(cap, dur))
        s = get_settings()
        try:
            async with reserve(session, user_id, s.elevenlabs_sfx_estimated_cost_usd) as hold:
                result = await gen.generate(desc, duration_seconds=dur, mode="sfx")
                await hold.media("elevenlabs", result.model, "sound")
        except BudgetExceeded:
            raise
        except TimeoutError as exc:
            logger.warning("ElevenLabs SFX timeout user=%s: %s", user_id, exc)
            return [], f"Timeout generowania dźwięku: {exc!s:.200}"
        except Exception as exc:
            logger.error("ElevenLabs SFX error user=%s: %s", user_id, exc)
            return [], f"Błąd ElevenLabs: {exc!s:.300}"

        await asyncio.to_thread(
            record_langfuse_model_call_sync,
            observation_name="elevenlabs:sound_effect",
            model=result.model,
            provider="elevenlabs",
            input_data={"prompt": desc, "duration_seconds": dur, "source": "orchestrator"},
            output_text=f"audio bytes={len(result.audio_data)} mime={result.mime_type}",
            user_id=user_id,
            metadata={"call_kind": "sound_effect", "module": "sound"},
            usage=None,
            cost_usd=s.elevenlabs_sfx_estimated_cost_usd,
            trace_context=trace_context,
        )
        ext = "mp3" if result.mime_type == "audio/mpeg" else "wav"
        extra: dict[str, Any] = {
            "module": "sound",
            "kind": "sfx",
            "tool_args": tool_args,
            "prompt": desc,
            "duration_seconds": result.duration_seconds,
            "elevenlabs_model": result.model,
        }
        index_txt = f"Krótki efekt dźwiękowy (SFX, nie piosenka): {desc}"
        fid = await self._persist_file(
            session,
            user_id,
            project_id,
            "sound",
            data=result.audio_data,
            mime=result.mime_type,
            ext=ext,
            extra=extra,
            index_override=index_txt,
        )
        return [fid], None

    # --- Grafika ---

    async def _handle_graphics(
        self, session: AsyncSession, user_id: UUID, project_id: UUID | None,
        llm_content: str, tool_args: dict[str, Any],
    ) -> UUID:
        prompt_data = _parse_media_json(llm_content)
        desc_fallback = str(tool_args.get("description", "") or "")
        prompt_main = (
            str(prompt_data.get("prompt_image") or "").strip()
            or str(prompt_data.get("prompt_en") or "").strip()
            or desc_fallback
        )
        prompt_en_legacy = str(prompt_data.get("prompt_en") or "").strip()
        extra: dict[str, Any] = {
            "module": "graphics",
            "tool_args": tool_args,
            "prompt_image": prompt_data.get("prompt_image"),
            "prompt_en": prompt_en_legacy or None,
            "style_notes": prompt_data.get("style_notes", ""),
            "description_pl": prompt_data.get("description_pl", desc_fallback),
        }

        if self._image_gen:
            try:
                async with reserve(session, user_id, IMAGE_USD) as hold:
                    result = await self._image_gen.generate(
                        prompt=prompt_main,
                        style=tool_args.get("style"),
                        size=tool_args.get("size", "1024x1024"),
                        user_id=user_id,
                    )
                    await hold.media("openrouter", result.model, "graphics", result.cost_usd)
                extra["revised_prompt"] = result.revised_prompt
                extra["generator_model"] = result.model
                index_text = (
                    f"{extra['description_pl']}\n{prompt_main}\n{result.revised_prompt or ''}".strip()
                )
                mime = result.mime_type or "image/png"
                ext = "png"
                if "jpeg" in mime or "jpg" in mime:
                    ext = "jpg"
                elif "webp" in mime:
                    ext = "webp"
                return await self._persist_file(
                    session, user_id, project_id, "graphics",
                    data=result.image_data, mime=mime, ext=ext, extra=extra,
                    index_override=index_text,
                )
            except BudgetExceeded:
                raise
            except Exception as exc:
                logger.error("Image generation failed: %s", exc)
                extra["generation_error"] = str(exc)[:500]

        return await self._persist_file(
            session, user_id, project_id, "graphics",
            data=llm_content.encode("utf-8"), mime="application/json; charset=utf-8",
            ext="json", extra=extra,
        )

    # --- Wideo ---

    async def _handle_video(
        self, session: AsyncSession, user_id: UUID, project_id: UUID | None,
        llm_content: str, tool_args: dict[str, Any],
    ) -> UUID:
        prompt_data = _parse_media_json(llm_content)
        prompt_en = prompt_data.get("prompt_en", "")
        if not prompt_en:
            # Fallback: zbuduj prompt z parametrów narzędzia
            characters = tool_args.get("characters") or []
            scene = tool_args.get("scene_description", "")
            events = tool_args.get("key_events") or []
            parts = []
            if characters:
                parts.append("Characters: " + "; ".join(str(c) for c in characters))
            if scene:
                parts.append(f"Scene: {scene}")
            if events:
                parts.append("Events: " + ". ".join(str(e) for e in events))
            prompt_en = " | ".join(parts) or tool_args.get("scene_description", "educational video")

        description_pl = (
            prompt_data.get("description_pl")
            or tool_args.get("scene_description", "")
        )
        duration = _clamp_duration(tool_args.get("duration_seconds"))
        style = tool_args.get("style")

        # Jeśli tool_args zawiera resolution, użyj go (nadpisuje ustawienie serwera)
        resolution_override = (tool_args.get("resolution") or "").strip() or None

        extra: dict[str, Any] = {
            "module": "video",
            "tool_args": tool_args,
            "prompt_en": prompt_en,
            "storyboard": prompt_data.get("storyboard", []),
            "description_pl": description_pl,
            "duration_seconds": duration,
            "resolution": resolution_override,
        }

        if self._video_gen:
            try:
                async with reserve(session, user_id, _estimate_veo_cost_usd(duration)) as hold:
                    result = await self._video_gen.generate(
                        prompt=prompt_en,
                        duration_seconds=duration,
                        style=style,
                        resolution=resolution_override,
                    )
                    if result.status != "failed":
                        await hold.media("google", result.model, "video")
                extra["generator_model"] = result.model
                extra["video_status"] = result.status
                if result.status == "completed" and result.video_data:
                    index_text = f"{description_pl}\n{prompt_en}".strip()
                    return await self._persist_file(
                        session, user_id, project_id, "video",
                        data=result.video_data, mime=result.mime_type, ext="mp4", extra=extra,
                        index_override=index_text,
                    )
                extra["poll_url"] = result.poll_url
                extra["message"] = result.message
            except BudgetExceeded:
                raise
            except Exception as exc:
                logger.error("Video generation failed: %s", exc)
                extra["generation_error"] = str(exc)[:500]

        return await self._persist_file(
            session, user_id, project_id, "video",
            data=llm_content.encode("utf-8"), mime="application/json; charset=utf-8",
            ext="json", extra=extra,
        )

    # --- Muzyka (LLM + KIE + opcjonalnie OpenRouter Lyria) ---

    async def _handle_music(
        self,
        session: AsyncSession,
        user_id: UUID,
        project_id: UUID | None,
        llm_content: str,
        tool_args: dict[str, Any],
    ) -> tuple[list[UUID], str | None]:
        s = get_settings()
        topic = (tool_args.get("topic") or "Utwór edukacyjny").strip()
        age = tool_args.get("age_group")
        style = (tool_args.get("style") or "").strip() or None
        music_data = _parse_music_json(llm_content or "")
        explicit_lyrics = (
            (music_data.get("lyrics_pl") or music_data.get("lyrics") or "").strip()
        )
        style_en = (music_data.get("style_en") or "").strip() or None
        material_md = (music_data.get("material_md") or music_data.get("document_pl") or "").strip()
        legacy_full = (llm_content or "").strip()
        if explicit_lyrics:
            lyrics_body = explicit_lyrics
            api_prompt = explicit_lyrics[:8000]
        else:
            lyrics_body = legacy_full
            lines = [f"Temat: {topic}"]
            if age:
                lines.append(f"Grupa wiekowa: {age}")
            if lyrics_body:
                lines.append(lyrics_body)
            api_prompt = "\n\n".join(lines)[:8000]
        title = (topic[:80] if topic else "TeacherHelper track")[:80]
        style_full = (style_en or style or "Educational pop for children, cheerful, classroom-friendly")
        t_dur_raw = tool_args.get("target_duration_seconds")
        target_d: int | None = None
        if t_dur_raw is not None and str(t_dur_raw).strip() != "":
            try:
                target_d = int(t_dur_raw)
            except (TypeError, ValueError):
                target_d = None
        if target_d is not None:
            target_d = max(1, min(int(target_d), 24 * 3600))

        n_variants = min(max(1, int(s.music_variants_per_provider)), 5)
        extra: dict[str, Any] = {
            "module": "music",
            "tool_args": tool_args,
            "kie_submitted": False,
            "music_variants_per_provider": n_variants,
            "openrouter_music_model": s.openrouter_music_model,
        }
        if target_d is not None:
            extra["target_duration_seconds"] = target_d
        result = None
        kie_saved = 0
        lyria_saved = 0
        kie_saved_files: list[tuple[int, bytes, str, str]] = []
        lyria_wav_files: list[tuple[int, bytes]] = []

        if self._music_gen:
            req = MusicSubmitRequest(
                prompt=api_prompt,
                title=title,
                style=style_full,
                instrumental=False,
                model=s.kie_music_model,
                custom_mode=s.kie_music_custom_mode,
                call_back_url=s.kie_music_callback_url,
                negative_tags=s.kie_music_negative_tags,
                vocal_gender=s.kie_music_vocal_gender,
                style_weight=s.kie_music_style_weight,
                weirdness_constraint=s.kie_music_weirdness_constraint,
                audio_weight=s.kie_music_audio_weight,
                persona_id=s.kie_music_persona_id,
                persona_model=s.kie_music_persona_model,
            )
            try:
                async with reserve(session, user_id, s.kie_music_estimated_cost_usd) as hold:
                    result = await self._music_gen.submit(req)
                    if result.ok and result.task_id:
                        try:
                            await register_generation(session, result.task_id, user_id)
                        finally:
                            await hold.media("kie.ai", s.kie_music_model, "music_kie")
                extra["kie_submitted"] = True
                extra["kie_http_status"] = result.http_status
                extra["kie_response"] = result.payload
                if result.ok and result.task_id:
                    extra["kie_task_id"] = result.task_id
                if not result.ok:
                    extra["kie_error"] = (result.error_detail or "")[:1200]
            except BudgetExceeded:
                raise
            except Exception as exc:
                logger.error("KIE music generation failed: %s", exc)
                extra["kie_error"] = str(exc)[:800]

        if (
            self._music_gen
            and result
            and result.ok
            and extra.get("kie_task_id")
            and s.kie_music_poll_timeout_seconds > 0
        ):
            fetch = getattr(self._music_gen, "fetch_task_record", None)
            if callable(fetch):
                deadline = time.monotonic() + float(s.kie_music_poll_timeout_seconds)
                interval = max(0.35, float(s.kie_music_poll_interval_seconds))
                while time.monotonic() < deadline:
                    rec = await fetch(result.task_id)
                    st, urls, perr = parse_task_record(rec)
                    extra["kie_poll_status"] = st
                    if perr:
                        extra["kie_poll_error"] = perr
                    logger.debug(
                        "KIE record-info: task=%s status=%s audio_urls=%d",
                        result.task_id, st, len(urls),
                    )
                    if urls and st in KIE_STATUSES_WITH_POSSIBLE_AUDIO:
                        extra["kie_audio_urls"] = urls
                        dl_errors: list[str] = []
                        for idx, url in enumerate(urls[:n_variants], start=1):
                            try:
                                mp3_b = await download_audio_url(url)
                                extra[f"kie_audio_downloaded_from_{idx}"] = url
                                kie_saved_files.append((idx, mp3_b, url, audio_identity(rec, url)))
                                kie_saved += 1
                            except Exception as dl_exc:
                                logger.warning(
                                    "KIE audio download failed #%s: task_id=%s host=%s error=%s",
                                    idx, result.task_id, urlsplit(url).hostname,
                                    str(dl_exc) if isinstance(dl_exc, ValueError) else type(dl_exc).__name__,
                                )
                                dl_errors.append(f"#{idx}: {dl_exc!s:.350}")
                        if dl_errors:
                            extra["kie_download_errors"] = dl_errors
                        if kie_saved == 0 and dl_errors:
                            extra["kie_download_error"] = "; ".join(dl_errors)[:800]
                        if urls:
                            extra["kie_audio_downloaded_from"] = urls[0]
                        break
                    if st == "SUCCESS" and not urls:
                        pass
                    elif st in KIE_TERMINAL_FAIL_STATUSES:
                        break
                    await asyncio.sleep(interval)

        # Metadata only: no prompt, lyrics or audio URL.
        if not self._music_gen:
            logger.warning("KIE skipped: KIE_API_KEY is not set")
        elif not kie_saved:
            logger.warning(
                "KIE produced no audio: task_id=%s http=%s status=%s error=%s poll_error=%s",
                extra.get("kie_task_id"),
                extra.get("kie_http_status"),
                extra.get("kie_poll_status"),
                str(extra.get("kie_error") or "-")[:300],
                str(extra.get("kie_poll_error") or "-")[:300],
            )

        lyria_errors: list[str] = []
        lyria_traces: list[Any] = []
        if (
            self._lyria_music
            and s.openrouter_music_enabled
            and (s.openrouter_api_key or "").strip()
        ):
            extra["lyria_submitted"] = True

            async def _one_lyria(
                variant_index: int,
            ) -> tuple[int, bytes | None, str | None, list[dict[str, Any]], str | None]:
                suffix = (
                    f"Produce a distinct full song — arrangement variant {variant_index} of {n_variants} "
                    "(different melody, rhythm or energy while preserving the same lyrics and title theme)."
                )
                async with reserve(session, user_id, s.openrouter_lyria_estimated_cost_usd) as hold:
                    audio_b, cdn_url, trace, err = await self._lyria_music.generate(
                        title=title,
                        style=style_full,
                        lyrics=api_prompt,
                        instrumental=False,
                        variation_suffix=suffix,
                        user_id=user_id,
                    )
                    if audio_b and not err:
                        await hold.media("openrouter", s.openrouter_music_model, "music_lyria")
                return variant_index, audio_b, cdn_url, trace, err

            raw_results = await asyncio.gather(
                *(_one_lyria(i) for i in range(1, n_variants + 1)),
                return_exceptions=True,
            )
            for item in raw_results:
                if isinstance(item, BaseException):
                    lyria_errors.append(f"Lyria: {item!s:.500}")
                    continue
                variant_index, audio_b, _cdn, trace, err = item
                if trace:
                    lyria_traces.append({"variant": variant_index, "trace": trace[:12]})
                if err:
                    lyria_errors.append(f"Lyria #{variant_index}: {err[:600]}")
                elif audio_b:
                    extra[f"lyria_audio_variant_{variant_index}_bytes"] = len(audio_b)
                    lyria_wav_files.append((variant_index, audio_b))
                    lyria_saved += 1
            if lyria_traces:
                extra["lyria_traces_compact"] = lyria_traces
            if lyria_errors:
                extra["lyria_errors"] = lyria_errors

        if material_md:
            doc_body = material_md
        elif music_data:
            chunks: list[str] = []
            if style_en:
                chunks.append(f"### Styl (Suno, EN)\n\n{style_en}")
            if lyrics_body:
                chunks.append(f"### Tekst piosenki\n\n{lyrics_body}")
            doc_body = "\n\n".join(chunks) if chunks else legacy_full
        else:
            doc_body = legacy_full
        parts = ["# Muzyka — materiał asystenta\n\n", doc_body]
        if extra.get("kie_submitted"):
            parts.append("\n\n## Odpowiedź KIE.ai (API)\n")
            parts.append(json.dumps(extra.get("kie_response"), ensure_ascii=False, indent=2))
            tid = extra.get("kie_task_id")
            if tid:
                parts.append(
                    f"\n\nZadanie zarejestrowane asynchronicznie — **taskId:** `{tid}` "
                    "(wynik audio także przez callback skonfigurowany w KIE)."
                )
            if extra.get("kie_poll_status"):
                parts.append(f"\n\n**Status zadania (polling):** `{extra['kie_poll_status']}`")
            if extra.get("kie_download_error"):
                parts.append(f"\n\n**Błąd pobierania MP3:** {extra['kie_download_error']}")
            elif kie_saved:
                parts.append(
                    f"\n\n**Pobrano {kie_saved} plik(ów) audio z KIE** i zapisano jako `.mp3` w bibliotece."
                )
        if extra.get("lyria_submitted"):
            parts.append("\n\n## OpenRouter Lyria\n\n")
            parts.append(f"Model: `{extra.get('openrouter_music_model')}`\n")
            if lyria_errors:
                parts.append("\n**Komunikaty:**\n" + "\n".join(str(x) for x in lyria_errors[:10]))
            if lyria_saved:
                parts.append(f"\n\nZapisano **{lyria_saved}** plik(ów) `.wav` w bibliotece.")
        if extra.get("kie_error"):
            parts.append("\n\n## Błąd KIE.ai\n")
            parts.append(str(extra["kie_error"]))
        combined = "\n".join(parts)
        txt_id = await self._persist_file(
            session, user_id, project_id, "music",
            data=combined.encode("utf-8"), mime="text/plain; charset=utf-8",
            ext="txt", extra=extra,
            index_override=api_prompt[:12000],
        )
        out: list[UUID] = [txt_id]
        if kie_saved_files and not await lock_generation(session, extra["kie_task_id"], user_id):
            raise RuntimeError("Missing KIE receipt")
        for idx, mp3_b, url, audio_id in kie_saved_files:
            task_id = extra["kie_task_id"]
            previous = await existing_output(session, task_id, audio_id)
            if previous:
                if previous not in out:
                    out.append(previous)
                continue
            mp3_extra: dict[str, Any] = {
                "module": "music",
                "tool_args": tool_args,
                "kie_task_id": extra.get("kie_task_id"),
                "kie_audio_url": url,
                "file_stem_suffix": f"kie_{idx}",
                "related_txt_context": "Powiązany raport KIE w pliku .txt z tej samej generacji.",
            }
            idx_text = f"{title}\n{url}\n{api_prompt[:4000]}".strip()
            mp3_id = await self._persist_file(
                session, user_id, project_id, "music",
                data=mp3_b, mime="audio/mpeg", ext="mp3",
                extra=mp3_extra,
                index_override=idx_text,
            )
            session.add(KieOutputORM(task_id=task_id, audio_id=audio_id, file_id=mp3_id))
            out.append(mp3_id)
        for variant_index, wav_b in lyria_wav_files:
            wav_extra: dict[str, Any] = {
                "module": "music",
                "tool_args": tool_args,
                "openrouter_music_model": extra.get("openrouter_music_model"),
                "lyria_variant": variant_index,
                "file_stem_suffix": f"lyria_{variant_index}",
                "related_txt_context": "Powiązany raport w pliku .txt z tej samej generacji.",
            }
            widx = f"{title}\nLyria wariant {variant_index}\n{api_prompt[:4000]}".strip()
            wav_id = await self._persist_file(
                session, user_id, project_id, "music",
                data=wav_b, mime="audio/wav", ext="wav",
                extra=wav_extra,
                index_override=widx,
            )
            out.append(wav_id)
        poll_enabled = bool(
            self._music_gen
            and result
            and result.ok
            and extra.get("kie_task_id")
            and s.kie_music_poll_timeout_seconds > 0,
        )
        music_providers_configured = bool(self._music_gen) or bool(
            self._lyria_music
            and s.openrouter_music_enabled
            and (s.openrouter_api_key or "").strip()
        )
        has_saved_audio = kie_saved + lyria_saved > 0
        note = _music_kie_status_note(
            extra,
            has_saved_audio,
            result,
            poll_enabled=poll_enabled,
            music_providers_configured=music_providers_configured,
        )
        return out, note

    # --- Wspólny zapis pliku (jedna metoda zamiast czterech) ---

    async def _persist_file(
        self, session: AsyncSession, user_id: UUID, project_id: UUID | None,
        mod: str, *, data: bytes, mime: str, ext: str,
        extra: dict[str, Any], index_override: str | None = None,
    ) -> UUID:
        ta = extra.get("tool_args") if isinstance(extra.get("tool_args"), dict) else {}
        stem = _resolve_file_stem(mod, ta)
        suf = extra.get("file_stem_suffix")
        if isinstance(suf, str) and suf.strip():
            stem = f"{stem}_{suf.strip().replace(' ', '_')[:48]}"
        name = f"{stem}_{uuid.uuid4().hex[:8]}.{ext}"
        key = await stage_object(session, self._storage, data, user_id)
        row = FileAssetORM(
            id=uuid.uuid4(), user_id=user_id, project_id=project_id,
            name=name, category=category_for_module(mod), mime_type=mime,
            storage_key=key, version=1, size_bytes=len(data),
            status=FileStatus.draft, extra=extra,
        )
        session.add(row)
        await session.flush()

        if index_override is not None:
            await index_file_content(session, row, index_override.encode("utf-8"), f"{name}.txt")
        else:
            await index_file_content(session, row, data, name)
        return row.id


# ---------------------------------------------------------------------------
# Helpery
# ---------------------------------------------------------------------------

def extract_text_module_content(raw: str) -> str:
    """Unwrap the content field when a text module responds with JSON."""
    try:
        text = raw.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("content"), str):
            return data["content"]
    except (json.JSONDecodeError, TypeError):
        pass
    return raw


def _parse_music_json(raw: str) -> dict[str, Any]:
    """Odpowiedź modułu muzyka: JSON ze stylami, samymi słowami piosenki i materiałem dla nauczyciela."""
    try:
        t = raw.strip()
        if t.startswith("```"):
            t = t.split("\n", 1)[-1]
            if "```" in t:
                t = t.rsplit("```", 1)[0]
        data = json.loads(t)
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, TypeError):
        pass
    return {}


def _parse_media_json(raw: str) -> dict[str, Any]:
    try:
        t = raw.strip()
        if t.startswith("```"):
            t = t.split("\n", 1)[-1]
            if "```" in t:
                t = t.rsplit("```", 1)[0]
        return json.loads(t)
    except (json.JSONDecodeError, TypeError):
        return {"prompt_en": raw[:500]}


def parse_orchestration_json(raw: str) -> dict:
    """Fallback parser dla legacy JSON (używany w /v1/intent/analyze)."""
    try:
        t = raw.strip()
        if t.startswith("```"):
            t = t.split("\n", 1)[-1]
            if "```" in t:
                t = t.rsplit("```", 1)[0]
        data = json.loads(t)
        return {
            "assistant_reply": str(data.get("assistant_reply", "")),
            "run_modules": list(data.get("run_modules") or []),
            "needs_clarification": bool(data.get("needs_clarification", False)),
            "clarification_question": data.get("clarification_question"),
        }
    except (json.JSONDecodeError, TypeError):
        return {
            "assistant_reply": raw[:4000] if raw else "Nie udało się zinterpretować odpowiedzi modelu.",
            "run_modules": [], "needs_clarification": False, "clarification_question": None,
        }
