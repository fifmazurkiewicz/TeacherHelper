from teacher_helper.config import (
    Settings,
    async_database_url,
    asyncpg_connect_args,
    normalize_postgres_url,
    uses_transaction_pooler,
)


def test_normalize_postgres_url_bare_to_psycopg() -> None:
    url = "postgresql://user:pass@pooler.supabase.com:6543/postgres"
    assert normalize_postgres_url(url, "psycopg") == (
        "postgresql+psycopg://user:pass@pooler.supabase.com:6543/postgres"
    )


def test_normalize_postgres_url_bare_to_asyncpg() -> None:
    url = "postgresql://user:pass@pooler.supabase.com:6543/postgres"
    assert normalize_postgres_url(url, "asyncpg") == (
        "postgresql+asyncpg://user:pass@pooler.supabase.com:6543/postgres"
    )


def test_normalize_postgres_url_heroku_style() -> None:
    url = "postgres://user:pass@host:5432/db"
    assert normalize_postgres_url(url, "psycopg") == "postgresql+psycopg://user:pass@host:5432/db"


def test_normalize_postgres_url_psycopg2_to_psycopg() -> None:
    url = "postgresql+psycopg2://user:pass@host:5432/db"
    assert normalize_postgres_url(url, "psycopg") == "postgresql+psycopg://user:pass@host:5432/db"


def test_uses_transaction_pooler() -> None:
    assert uses_transaction_pooler("postgresql+asyncpg://user:pass@pooler.supabase.com:6543/postgres")
    assert uses_transaction_pooler("postgresql://user:pass@aws-0-eu.pooler.supabase.com:6543/postgres")
    assert not uses_transaction_pooler("postgresql+asyncpg://postgres:postgres@localhost:5432/teacher")


def test_asyncpg_connect_args_disables_statement_cache_for_pooler() -> None:
    pooler = "postgresql+asyncpg://user:pass@pooler.supabase.com:6543/postgres"
    assert asyncpg_connect_args(pooler) == {"statement_cache_size": 0}
    local = "postgresql+asyncpg://postgres:postgres@localhost:5432/teacher"
    assert asyncpg_connect_args(local) == {}


def test_async_database_url_disables_sqlalchemy_prepared_cache_for_pooler() -> None:
    pooler = "postgresql+asyncpg://user:pass@pooler.supabase.com:6543/postgres"
    assert async_database_url(pooler).endswith("prepared_statement_cache_size=0")
    local = "postgresql+asyncpg://postgres:postgres@localhost:5432/teacher"
    assert async_database_url(local) == local


def test_web_search_is_disabled_by_default() -> None:
    assert Settings.model_fields["web_search_enabled"].default is False


def test_cors_preflight_cache_lasts_one_day() -> None:
    from fastapi.middleware.cors import CORSMiddleware

    from teacher_helper.adapters.http import create_app

    cors = next(middleware for middleware in create_app().user_middleware if middleware.cls is CORSMiddleware)
    assert cors.kwargs["max_age"] == 86_400


def test_settings_normalize_supabase_sync_url(monkeypatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL_SYNC",
        "postgresql://user:pass@aws-0-eu-central-1.pooler.supabase.com:6543/postgres",
    )
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user:pass@aws-0-eu-central-1.pooler.supabase.com:6543/postgres",
    )
    settings = Settings()
    assert settings.database_url_sync.startswith("postgresql+psycopg://")
    assert settings.database_url.startswith("postgresql+asyncpg://")


NEON_POOLED = (
    "postgresql+asyncpg://neondb_owner:pw@ep-x-pooler.c-9.eu-central-1.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)


def test_neon_connection_string_works_with_asyncpg() -> None:
    from teacher_helper.config import async_database_url, asyncpg_connect_args

    url = async_database_url(NEON_POOLED)
    assert url == (
        "postgresql+asyncpg://neondb_owner:pw@ep-x-pooler.c-9.eu-central-1.aws.neon.tech/neondb"
        "?prepared_statement_cache_size=0"
    )
    assert asyncpg_connect_args(NEON_POOLED) == {"statement_cache_size": 0, "ssl": "require"}


def test_disabled_ssl_and_plain_local_urls_pass_through() -> None:
    from teacher_helper.config import async_database_url, asyncpg_connect_args

    local = "postgresql+asyncpg://postgres:postgres@localhost:5432/teacher"
    assert async_database_url(local) == local
    assert asyncpg_connect_args(local) == {}
    assert asyncpg_connect_args(f"{local}?sslmode=disable") == {}
