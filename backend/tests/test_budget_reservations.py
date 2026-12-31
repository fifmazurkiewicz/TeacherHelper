"""B2 on an isolated local Postgres. Providers never leave the process."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from importlib import import_module
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from teacher_helper.adapters.http import routes_intent
from teacher_helper.adapters.http.schemas import AnalyzeIntentRequest
from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.budget import reserve
from teacher_helper.infrastructure.db.llm_usage import billed_completion
from teacher_helper.infrastructure.db.models import (
    Base,
    FileAssetORM,
    FileCleanupORM,
    LlmBudgetReservationORM,
    LlmUsageLogORM,
    ProjectORM,
    TopicORM,
    UserORM,
)
from teacher_helper.use_cases.budget import BudgetExceeded
from teacher_helper.use_cases.chat_orchestrator import ChatOrchestratorUseCase
from teacher_helper.use_cases.ports import ImageResult, LlmCompletion, SoundResult, ToolCall

TABLES = [m.__table__ for m in (UserORM, LlmUsageLogORM, ProjectORM, TopicORM, FileAssetORM, FileCleanupORM)]


def migrate(conn):
    Base.metadata.create_all(conn, tables=TABLES)
    with Operations.context(MigrationContext.configure(conn)):
        import_module("migrations.versions.019_llm_budget").upgrade()


@pytest.fixture
async def db(postgres, monkeypatch):
    engine = create_async_engine(postgres)
    async with engine.begin() as conn:
        await conn.run_sync(migrate)
    monkeypatch.setattr(get_settings(), "llm_monthly_cost_hard_limit_usd", None)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield sessions
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(
                Base.metadata.drop_all,
                tables=[LlmBudgetReservationORM.__table__, *TABLES],
            )
        await engine.dispose()


async def account(db, limit="0.05"):
    async with db.begin() as session:
        user = UserORM(email=f"{uuid4()}@example.invalid", llm_monthly_cost_limit_usd=Decimal(limit))
        session.add(user)
    return user


class Provider:
    def __init__(self, cost=0.01):
        self.cost = cost
        self.requests = []

    async def complete(self, system, user):
        self.requests.append(user)
        return LlmCompletion("ok", "fake", "test", cost_usd=self.cost)


async def generate(db, user, provider):
    async with db() as session:
        return await billed_completion(
            session, provider, user_id=user.id, call_kind="module", system_text="", user_text="synthetic"
        )


async def ledger(db):
    async with db() as session:
        return (
            list(await session.scalars(select(LlmUsageLogORM.cost_usd).where(LlmUsageLogORM.dry_run.is_(False)))),
            list(await session.scalars(select(LlmBudgetReservationORM.amount))),
        )


@pytest.mark.parametrize("site", [False, True])
async def test_last_allowance_has_one_winner(db, monkeypatch, site):
    gate = asyncio.Event()
    entered = asyncio.Event()

    class Slow(Provider):
        async def complete(self, system, user):
            entered.set()
            await gate.wait()
            return await super().complete(system, user)

    first = await account(db, "0" if site else "0.05")
    second = await account(db, "0") if site else first
    if site:
        monkeypatch.setattr(get_settings(), "llm_monthly_cost_hard_limit_usd", 0.05)
    provider = Slow()
    tasks = [asyncio.create_task(generate(db, user, provider)) for user in (first, second)]
    try:
        async with asyncio.timeout(4):
            await entered.wait()
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            assert len(pending) == 1
            assert isinstance(done.pop().exception(), BudgetExceeded)
            assert await ledger(db) == ([], [Decimal("0.05")])
    finally:
        gate.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert provider.requests == ["synthetic"]
    assert await ledger(db) == ([Decimal("0.01")], [])


@pytest.mark.parametrize("error", [TimeoutError, asyncio.CancelledError])
async def test_interrupted_provider_releases_budget(db, error):
    class Broken(Provider):
        async def complete(self, system, user):
            raise error()

    user = await account(db)
    with pytest.raises(error):
        await generate(db, user, Broken())
    await generate(db, user, Provider(0.05))
    assert await ledger(db) == ([Decimal("0.05")], [])


@pytest.mark.parametrize("cost,charged", [(None, "0.05"), (-1, "0.05"), (float("nan"), "0.05"), (0.08, "0.08")])
async def test_settlement_blocks_direct_bypass_after_output_rollback(db, monkeypatch, cost, charged):
    user = await account(db)
    await generate(db, user, Provider(cost))
    assert await ledger(db) == ([Decimal(charged)], [])
    direct = Provider()
    monkeypatch.setattr(routes_intent, "_llm", direct)
    async with db() as session:
        with pytest.raises(BudgetExceeded):
            await routes_intent.analyze_intent(session, user, AnalyzeIntentRequest(message="synthetic"))
    assert not direct.requests


async def test_each_slide_needs_headroom(db):
    class Images:
        async def generate(self, prompt, **kwargs):
            return ImageResult(b"image", "image/png", prompt, "test", cost_usd=0.07)

    user = await account(db, "0.27")
    chat = ChatOrchestratorUseCase(None, None, image_gen=Images())
    slides = [{"include_image": True, "image_hint": "tree"}] * 3
    async with db() as session:
        result = await chat._embed_presentation_images(session, {"slides": slides}, user.id)
    assert result == {0: b"image", 1: b"image"}
    assert await ledger(db) == ([Decimal("0.07")] * 2, [])


async def test_previous_month_and_dry_run_do_not_consume_allowance(db):
    user = await account(db)
    provider = Provider(0)
    async with db.begin() as session:
        old = datetime(2020, 12, 31, 23, 59, tzinfo=timezone.utc)
        session.add(LlmBudgetReservationORM(id=uuid4(), user_id=user.id, amount=1, created_at=old))
        session.add(
            LlmUsageLogORM(
                user_id=user.id, provider="fake", model="test", call_kind="module", created_at=old, cost_usd=1
            )
        )
        await billed_completion(
            session, provider, user_id=user.id, call_kind="orchestrator", system_text="", user_text="dry", dry_run=True
        )
    assert not provider.requests
    await generate(db, user, provider)
    assert provider.requests == ["synthetic"]
    assert sorted((await ledger(db))[0]) == [0, 1]


async def test_invalid_estimate_refused_before_call(db):
    user = await account(db)
    async with db() as session:
        with pytest.raises(BudgetExceeded):
            async with reserve(session, user.id, 0):
                pytest.fail("unpriced paid operation admitted")


async def test_second_denial_preserves_first_file(db, monkeypatch):
    class Audio:
        async def generate(self, prompt, **kwargs):
            return SoundResult(b"audio", "audio/mpeg", prompt, "test", 2)

    class Store:
        async def put_at(self, key, data):
            pass

    async def no_index(*args):
        pass

    monkeypatch.setattr("teacher_helper.use_cases.chat_orchestrator.index_file_content", no_index)
    user = await account(db, "0.03")
    chat = ChatOrchestratorUseCase(None, Store(), sound_gen=Audio())
    calls = [
        ToolCall(str(i), "generate_sound_effect", {"description": name}) for i, name in enumerate(["rain", "waves"])
    ]
    async with db.begin() as session:
        result = await chat._process_tool_calls(
            session, user.id, None, "two sounds", "", LlmCompletion("", "test", "test", tool_calls=calls), False, []
        )
    assert result.side_effects_skipped and "limicie" in result.reply
    assert len(result.created_file_ids) == 1
    async with db() as session:
        assert list(await session.scalars(select(FileAssetORM.id))) == result.created_file_ids
    assert await ledger(db) == ([Decimal("0.02")], [])
