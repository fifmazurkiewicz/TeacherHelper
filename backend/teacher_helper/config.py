from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Katalog główny repozytorium (…/TeacherHelper/.env), niezależnie od cwd przy starcie uvicorn.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_ROOT_ENV_FILE = _PROJECT_ROOT / ".env"


def normalize_postgres_url(url: str, driver: str) -> str:
    """Map bare Supabase/Heroku URLs to the installed SQLAlchemy driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url.removeprefix("postgres://")
    if url.startswith("postgresql+psycopg2://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgresql+psycopg2://")
    if url.startswith(f"postgresql+{driver}://"):
        return url
    if url.startswith("postgresql://"):
        return f"postgresql+{driver}://" + url.removeprefix("postgresql://")
    return url


def uses_transaction_pooler(database_url: str) -> bool:
    """Supavisor / PgBouncer (transaction mode) — port 6543 or pooler host."""
    lower = database_url.lower()
    return ":6543" in lower or "pooler" in lower


# libpq-only query params (Neon/Supabase strings) that asyncpg.connect() rejects.
_LIBPQ_ONLY_PARAMS = ("sslmode", "channel_binding")


def _libpq_ssl_mode(database_url: str) -> str | None:
    query = parse_qs(urlsplit(database_url).query)
    values = query.get("sslmode")
    return values[0] if values else None


def _strip_libpq_params(database_url: str) -> str:
    parts = urlsplit(database_url)
    if not parts.query:
        return database_url
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _LIBPQ_ONLY_PARAMS]
    return urlunsplit(parts._replace(query=urlencode(kept)))


def asyncpg_connect_args(database_url: str) -> dict[str, int | str]:
    """PgBouncer transaction pooling breaks asyncpg prepared statements; sslmode → asyncpg `ssl`."""
    args: dict[str, int | str] = {}
    if uses_transaction_pooler(database_url):
        args["statement_cache_size"] = 0
    ssl_mode = _libpq_ssl_mode(database_url)
    if ssl_mode and ssl_mode != "disable":
        args["ssl"] = ssl_mode
    return args


def async_database_url(database_url: str) -> str:
    """URL for asyncpg: libpq-only params removed; SQLAlchemy prepared cache off behind poolers."""
    database_url = _strip_libpq_params(database_url)
    if not uses_transaction_pooler(database_url):
        return database_url
    if "prepared_statement_cache_size=" in database_url:
        return database_url
    sep = "&" if "?" in database_url else "?"
    return f"{database_url}{sep}prepared_statement_cache_size=0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "TeacherHelper API"
    debug: bool = False
    # Swagger / Redoc — domyślnie włączone (lokalnie); na produkcji ustaw OPENAPI_DOCS=false
    openapi_docs: bool = True

    # --- Baza danych ---
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/teacher"
    database_url_sync: str = "postgresql+psycopg://postgres:postgres@localhost:5432/teacher"

    # --- Tokeny potwierdzeń zasobów (HS256, podpisywane przez backend) ---
    jwt_secret: str = "change-me-in-production-use-openssl-rand"
    jwt_algorithm: str = "HS256"

    # --- Neon Auth (Managed Better Auth, logowanie tylko przez Google) ---
    # NEON_AUTH_URL — adres Auth z konsoli Neon (np. https://ep-….neonauth….aws.neon.tech/neondb/auth)
    neon_auth_url: str | None = None
    # NEON_AUTH_JWKS_URL — opcjonalnie; domyślnie {NEON_AUTH_URL}/.well-known/jwks.json
    neon_auth_jwks_url: str | None = None
    # Usuwanie konta (RODO): Neon API, gałąź z użytkownikami Neon Auth
    neon_api_key: str | None = None
    neon_api_base_url: str = "https://console.neon.tech/api/v2"
    neon_project_id: str | None = None
    neon_branch_id: str | None = None

    # --- Storage plików ---
    # local — dysk (tylko dev); neon — Neon Object Storage (S3, path-style)
    storage_backend: Literal["local", "neon"] = "local"
    neon_storage_endpoint_url: str | None = None
    neon_storage_region: str = "eu-central-1"
    neon_storage_bucket: str = "teacherhelper"
    neon_storage_access_key_id: str | None = None
    neon_storage_secret_access_key: str | None = None
    storage_root: Path = Path("data/storage")

    # --- Retencja danych operacyjnych (treści użytkownika pozostają do ręcznego usunięcia/konta) ---
    retention_cleanup_interval_hours: int = Field(default=24, ge=1, le=168)
    generation_job_retention_days: int = Field(default=90, ge=1)
    llm_usage_retention_days: int = Field(default=730, ge=30)
    system_incident_retention_days: int = Field(default=365, ge=30)

    # --- xAI (Grok) — transkrypcja mowy STT w Asystencie (POST /v1/voice/transcribe → api.x.ai/v1/stt) ---
    xai_api_key: str | None = None
    xai_base_url: str = "https://api.x.ai/v1"

    # --- OpenRouter: jeden OPENROUTER_API_KEY, modele wybierasz osobno (zmienne .env w nawiasach) ---
    openrouter_api_key: str | None = None
    # OPENROUTER_MODEL — główny czat / orchestrator
    openrouter_model: str = Field(default="google/gemini-3.1-flash-lite-preview")
    # OPENROUTER_MODULE_MODEL — wywołania LLM w modułach (scenariusz, tekst piosenki itd.)
    openrouter_module_model: str = Field(default="google/gemini-3-flash-preview")
    # OPENROUTER_IMAGE_MODEL — generacja obrazów wyłącznie przez OpenRouter (modalities image).
    # Domyślnie Nano Banana 2: google/gemini-3.1-flash-image-preview.
    # Nano Banana (Gemini 2.5 Flash Image): google/gemini-2.5-flash-image
    openrouter_image_model: str = Field(default="google/gemini-3.1-flash-image-preview")
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_http_referer: str | None = None
    # Limit długości uzupełnienia (max_tokens); zapobiega ucięciu długich opracowań w modułach.
    openrouter_max_completion_tokens: int | None = Field(default=8192, ge=256)
    openrouter_module_max_completion_tokens: int | None = Field(default=16384, ge=512)
    # Muzyka (Lyria): OPENROUTER_MUSIC_ENABLED, OPENROUTER_MUSIC_MODEL, OPENROUTER_MUSIC_TIMEOUT_SECONDS
    openrouter_music_enabled: bool = Field(default=True)
    openrouter_music_model: str = Field(default="google/lyria-3-pro-preview")
    openrouter_music_timeout_seconds: float = Field(default=300.0)
    # Ile osobnych utworów zlecać każdemu dostawcy (KIE + Lyria) przy jednym generate_music (max 5).
    music_variants_per_provider: int = 1
    # Minimalny cosine score (1 - distance) przy wyszukiwaniu fragmentów biblioteki / tematu.
    rag_min_score: float = Field(default=0.25, ge=0.0, le=1.0)
    # Generacja obrazów (OpenRouter chat/completions + modalities); tylko gdy OPENROUTER_API_KEY.
    openrouter_image_timeout_seconds: float = Field(default=120.0)
    # Opcjonalnie: image_config.image_size dla modeli Gemini Image (np. 1K, 2K); puste = nie wysyłaj.
    openrouter_image_size: str | None = Field(default="1K")
    # Ile maks. obrazów osadzamy w jednym PPTX (slajdy z include_image + image_hint) — reszta tylko tekst/placeholder
    presentation_max_embedded_images: int = Field(default=10, ge=0, le=10)

    # --- Embeddingi: OpenAI (bezpośrednio) albo OpenRouter (/v1/embeddings); patrz EMBEDDINGS_BACKEND ---
    embeddings_backend: Literal["auto", "openai", "openrouter"] = "auto"
    openai_api_key: str | None = None
    openai_embedding_model: str = "text-embedding-3-small"
    openrouter_embedding_model: str = "openai/text-embedding-3-small"
    embedding_dim: int = 1536

    # --- DALL-E (nieużywane — grafika wyłącznie przez OpenRouter; pola zostają dla starych .env) ---
    dalle_api_key: str | None = None
    dalle_model: str = "dall-e-3"

    # --- KIE.ai (generacja muzyki — POST /api/v1/generate) ---
    kie_api_key: str | None = None
    kie_api_base_url: str = "https://api.kie.ai"
    kie_music_model: str = "V4_5ALL"
    # Wymagane przez wiele konfiguracji KIE — URL webhooka po zakończeniu generacji.
    kie_music_callback_url: str | None = None
    # True = customMode (style, title, dłuższy prompt); False = tryb uproszczony z dokumentacji (tylko prompt ≤ 500).
    kie_music_custom_mode: bool = True
    # Polling GET /api/v1/generate/record-info po taskId (0 = wyłączony). Max ~3 żądania/s na task wg dokumentacji.
    kie_music_poll_timeout_seconds: int = 120
    kie_music_poll_interval_seconds: float = 1.0
    kie_music_negative_tags: str | None = None
    kie_music_vocal_gender: str | None = None  # "m" | "f"
    kie_music_style_weight: float | None = None
    kie_music_weirdness_constraint: float | None = None
    kie_music_audio_weight: float | None = None
    kie_music_persona_id: str | None = None
    kie_music_persona_model: str | None = None
    kie_audio_hosts: str = "tempfile.aiquickdraw.com,cdn1.suno.ai,cdn2.suno.ai"
    # Wymagany dla webhooka i separacji wokalu.
    kie_webhook_hmac_key: str | None = None

    # --- Admin ---
    admin_api_key: str | None = None
    # Gdy ustawione — tylko te e-maile mają rolę admin (reszta zdegradowana do teacher przy logowaniu).
    admin_emails: str = ""
    resend_api_key: str | None = None
    resend_mail: str = "fifmazurkiewicz@gmail.com"
    resend_from: str = "Powiadomienia <powiadomienia@fmazurkiewicz.dev>"
    default_rate_limit_rpm: int = 100

    # --- Limity kosztu LLM (USD, miesiąc kalendarzowy UTC) — wszystkie modele per użytkownik ---
    llm_monthly_cost_soft_limit_usd: float | None = None
    llm_monthly_cost_hard_limit_usd: float | None = None
    # Gdy użytkownik nie ma własnego limitu w bazie — stosowany miesięczny limit (UTC) w USD.
    default_user_llm_monthly_cost_limit_usd: float = Field(default=10.0, ge=0.01, le=100_000.0)
    # Szacunkowy koszt (USD) gdy API nie zwraca ceny — opcjonalne nadpisanie.
    kie_music_estimated_cost_usd: float = Field(default=0.10, ge=0.0)
    openrouter_lyria_estimated_cost_usd: float = Field(default=0.16, ge=0.0)
    elevenlabs_sfx_estimated_cost_usd: float = Field(default=0.02, ge=0.0)

    # --- Kontekst rozmowy (zwijanie długich wątków) ---
    chat_summary_enabled: bool = Field(default=True)
    # Ile ostatnich tur (para user+asystent) trzymać dosłownie w kontekście modelu.
    chat_summary_recent_turns: int = Field(default=14, ge=2, le=80)
    # Szacunek znaków surowej historii — powyżej próbujemy zwinąć starszą część w podsumowanie.
    chat_context_max_chars: int = Field(default=45000, ge=8000, le=500000)
    # Maks. liczba wiadomości (user+assistant) przekazywana do orchestratora po ewentualnym skrócie.
    chat_orchestrator_max_messages: int = Field(default=36, ge=8, le=200)
    # Osobne wywołanie LLM do skrótu — domyślnie ten sam model co orchestrator; można ustawić tańszy.
    openrouter_summary_model: str | None = None
    openrouter_summary_max_completion_tokens: int | None = Field(default=2048, ge=256)

    # --- Operacje destrukcyjne ---
    require_resource_confirmation: bool = True
    confirmation_token_expire_minutes: int = 15

    # --- Tavily — wyszukiwanie w internecie (narzędzie search_web w asystencie) ---
    web_search_enabled: bool = False
    tavily_api_key: str | None = None
    web_search_max_results: int = Field(default=5, ge=1, le=15)

    # --- Opcjonalne: Langfuse ---
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # --- CORS ---
    cors_origins: str = "*"

    # --- ElevenLabs — krótkie SFX / odgłosy (Text to Sound) ---
    # https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert
    elevenlabs_api_key: str | None = None
    elevenlabs_sound_model_id: str = "eleven_text_to_sound_v2"
    # Jako parametr query `output_format` (np. mp3_44100_128) — zob. dokumentację API.
    elevenlabs_sound_output_format: str = "mp3_44100_128"
    elevenlabs_sound_timeout_seconds: float = Field(default=90.0, ge=5.0)
    elevenlabs_sound_max_duration_seconds: int = Field(default=30, ge=1, le=30)
    elevenlabs_sound_prompt_influence: float = Field(default=0.3, ge=0.0, le=1.0)
    # Gdy wykryto np. polski w opisie SFX, krótkie tłumaczenie na angielski przed wysyłką do ElevenLabs
    # (wymaga OPENROUTER_API_KEY). Wyłącz, jeśli wolisz wysyłać tylko surowy tekst.
    elevenlabs_sfx_translate_to_english: bool = True
    elevenlabs_sfx_translate_timeout_seconds: float = Field(default=25.0, ge=3.0)
    elevenlabs_sfx_translate_max_tokens: int = Field(default=220, ge=32, le=500)
    # Pusty = OPENROUTER_MODULE_MODEL
    elevenlabs_sfx_translate_model: str | None = None

    # --- Google Veo 3.1 (generowanie wideo przez Gemini API) ---
    video_generation_enabled: bool = False
    # Klucz API Google (ten sam co do Gemini, jeśli masz dostęp do Veo w swoim projekcie)
    veo_api_key: str | None = None
    # Model Veo: "veo-3.1-fast" (tańszy, szybszy) | "veo-3.1-generate-preview" | "veo-3.0-generate-preview"
    veo_model: str = "veo-3.1-generate-preview"
    # Rozdzielczość wyjściowa
    veo_resolution: Literal["720p", "1080p", "4k"] = "1080p"
    # Maks. czas oczekiwania na wygenerowanie wideo (sekundy)
    veo_timeout_seconds: float = Field(default=300.0, ge=30.0)
    # Odstęp między żądaniami pollingu statusu operacji Veo
    veo_poll_interval_seconds: float = Field(default=10.0, ge=2.0)
    # Cena per sekunda (USD) do szacowania kosztu — domyślnie wg modelu; ustaw, jeśli korzystasz z resellera
    veo_price_per_second_usd: float | None = None

    # --- Opcjonalne: Alerty webhook ---
    alert_webhook_url: str | None = None

    @model_validator(mode="after")
    def _normalize_database_urls(self) -> Self:
        self.database_url = normalize_postgres_url(self.database_url, "asyncpg")
        self.database_url_sync = normalize_postgres_url(self.database_url_sync, "psycopg")
        return self

    @model_validator(mode="after")
    def _strip_secret_strings(self) -> Self:
        for name in (
            "xai_api_key",
            "openrouter_api_key",
            "openai_api_key",
            "dalle_api_key",
            "kie_api_key",
            "admin_api_key",
            "langfuse_public_key",
            "langfuse_secret_key",
            "kie_webhook_hmac_key",
            "tavily_api_key",
            "elevenlabs_api_key",
            "veo_api_key",
            "neon_api_key",
            "neon_storage_access_key_id",
            "neon_storage_secret_access_key",
        ):
            val = getattr(self, name)
            if isinstance(val, str):
                s = val.strip()
                setattr(self, name, s or None)
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


def parse_admin_emails(raw: str) -> frozenset[str]:
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())
