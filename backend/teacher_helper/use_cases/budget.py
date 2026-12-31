class BudgetExceeded(Exception):
    def __init__(self) -> None:
        super().__init__("Brak wolnych środków w miesięcznym limicie LLM (UTC). Spróbuj po zakończeniu innych zadań.")


class AccountingError(Exception):
    def __init__(self) -> None:
        super().__init__("Błąd rozliczenia budżetu. Sprawdź stan zadania przed ponowieniem.")
