# Miesięczny budżet generowania (B2)

Decyzja z 2026-12-31. Kontrola przy przyjęciu czatu pozostaje wstępna. Przy wolnych środkach pomniejszonych o rezerwacje zadanie może zakończyć się odmową już po HTTP 202. Odmowa przy kolejnym module zachowuje wcześniejsze pliki. Bezpośrednie API zwraca 429. Panel pokazuje tylko rozliczony koszt.

Każde wywołanie modelu (także podsumowanie, ponowienie i analiza intencji), obraz, wariant Lyrii, wideo, SFX lub zlecenie KIE wymaga osobnej rezerwacji. Symulacja dry-run używa lokalnego modelu zastępczego. RAG, transkrypcja i wyszukiwanie poza zakresem. Istniejące koszty w llm_usage_log wchodzą do sumy.

1. Krótka transakcja PostgreSQL z pg_advisory_xact_lock serializuje decyzje także między kontami. Po uzyskaniu blokady jeden odczyt READ COMMITTED sumuje wydatki bez dry-run i aktywne rezerwacje od początku miesiąca UTC. NULL oznacza limit domyślny, zero wyłącza wyłącznie limit konta. Równość z limitem jest dozwolona. Kosztem prostoty jest dodatkowe połączenie i agregacja przy każdym wywołaniu.
2. Po zatwierdzeniu rezerwacji dostawca działa bez blokady. Kwoty planistyczne wynoszą 0,05 USD za tekst i 0,20 USD za obraz. Dla KIE (także separacji), Lyrii, SFX i Veo obowiązują szacunki z konfiguracji lub kalkulatora Veo. Brak dodatniego szacunku blokuje wywołanie.
3. Po sukcesie osobna transakcja usuwa rezerwację i zapisuje pełny koszt w miesiącu rozpoczęcia. Cena zerowa jest ważna. Przy braku ceny, wartości ujemnej lub nieskończonej lub NaN księgowany jest szacunek. KIE rozliczamy przy przyjęciu zadania. Szacunki nie gwarantują maksymalnej ceny. Wyższy rachunek może przekroczyć limit i zablokować następne operacje. Błąd lub anulowanie przed wynikiem zwalnia rezerwację, mimo że dostawca mógł już pobrać opłatę.
4. Po awarii procesu lub zapisu rozliczenia sprawdź llm_budget_reservations (id, user_id, created_at, amount) i porównaj z rachunkiem dostawcy przed ręczną korektą. Nie ponawiaj generacji. Nierozliczona rezerwacja chroni środki do końca miesiąca UTC. Sprzątanie stosuje retencję użycia z minimum 32 dni. Usunięcie konta usuwa rezerwacje.

Migracja 019 dodaje tabelę. Starsze procesy ignorują rezerwacje, więc pełna ochrona działa po ich zatrzymaniu. Przy wycofaniu aplikacji zachowaj schemat i dane.

[Przepływ rozliczenia](reservations.html) · [Źródło Archify](candidate.json)
