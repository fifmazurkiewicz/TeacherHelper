"""Only application-defined diagnostics may cross the chat failure boundary."""

from enum import StrEnum
from uuid import uuid4

CHAT_FAILURE_MESSAGE = "Nie udało się ukończyć zadania czatu."


class FailureCode(StrEnum):
    HTTP = "provider_http"
    TIMEOUT = "provider_timeout"
    TRANSPORT = "provider_transport"
    INVALID_RESPONSE = "provider_invalid_response"
    UNKNOWN = "chat_job_failed"


class ProviderError(RuntimeError):
    def __init__(self, code: FailureCode, status: int | None = None):
        self.code = FailureCode(code)
        self.status = status if type(status) is int and 100 <= status <= 599 else None
        self.correlation_id = str(uuid4())
        super().__init__(f"{self.code} status={self.status} correlation_id={self.correlation_id}")
