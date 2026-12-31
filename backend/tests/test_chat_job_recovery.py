"""B1: real transactions, isolated local PostgreSQL, synthetic generation."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from teacher_helper.adapters.http import app
from teacher_helper.adapters.http.schemas import ChatRequest
from teacher_helper.infrastructure.db.llm_usage import record_usage_log
from teacher_helper.infrastructure.db.models import (
    Base,
    ConversationORM,
    FileAssetORM,
    LlmBudgetReservationORM,
    LlmUsageLogORM,
    MessageORM,
    ProjectORM,
    SystemIncidentORM,
    TopicORM,
    UserORM,
)
from teacher_helper.infrastructure.jobs import (
    GenerationJobORM,
    conversation_has_active_chat_job,
    create_job,
    get_job,
    reap_stale_running_jobs,
)
from teacher_helper.use_cases import chat_job_runner as runner
from teacher_helper.use_cases.chat_orchestrator import ChatResult


@pytest.fixture
async def chat(postgres, monkeypatch):
    engine = create_async_engine(postgres)
    models = [
        UserORM, ProjectORM, TopicORM, FileAssetORM, ConversationORM, MessageORM,
        GenerationJobORM, LlmUsageLogORM, LlmBudgetReservationORM, SystemIncidentORM,
    ]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[m.__table__ for m in models])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(app, "async_session_factory", sessions)
    monkeypatch.setattr(runner, "async_session_factory", sessions)
    async with sessions.begin() as session:
        uid, cid = uuid4(), uuid4()
        session.add(UserORM(id=uid, email=f"{uid}@example.invalid"))
        session.add(ConversationORM(id=cid, user_id=uid))
        await session.flush()
        job = await create_job(session, user_id=uid, conversation_id=cid, kind="chat", payload={})
    try:
        yield sessions, job
    finally:
        await engine.dispose()


async def age(sessions, job, minutes, **changes):
    async with sessions.begin() as session:
        await session.execute(
            update(GenerationJobORM)
            .where(GenerationJobORM.id == job.id)
            .values(updated_at=datetime.now(timezone.utc) - timedelta(minutes=minutes), **changes)
        )


async def wait_for_job(sessions, job, condition):
    async with asyncio.timeout(4):
        while True:
            async with sessions() as session:
                current = await get_job(session, job.id)
                if condition(current):
                    return current
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("status,minutes", [("pending", 6), ("running", 16)])
async def test_restart_then_polling_alone_releases_conversation(chat, monkeypatch, status, minutes):
    sessions, job = chat
    monkeypatch.setattr(app, "REAP_INTERVAL_SECONDS", 0.03)
    await age(sessions, job, minutes - 2, status=status)
    async with app._lifespan(None):
        async with sessions() as session:
            assert (await get_job(session, job.id)).status == status
        await age(sessions, job, minutes)
        expired = await wait_for_job(sessions, job, lambda row: row.status == "error")
        assert expired.error and expired.result is None
        async with sessions() as session:
            assert await conversation_has_active_chat_job(session, job.conversation_id) is None


@pytest.mark.parametrize("expire", [False, True])
async def test_generation_racing_reaper(chat, monkeypatch, expire):
    sessions, job = chat
    monkeypatch.setattr(runner, "HEARTBEAT_INTERVAL_SECONDS", 60 if expire else 0.03)
    calls = []
    body = ChatRequest(message="synthetic")

    async def generate(session, user_id, *args, **kwargs):
        calls.append(user_id)
        await record_usage_log(
            session, user_id=user_id, provider="fake", model="fake", call_kind="chat", cost_usd=Decimal("0.12")
        )
        await age(sessions, job, 16)
        if not expire:
            await wait_for_job(sessions, job, lambda row: row.updated_at > job.created_at and row.status == "running")
        async with sessions.begin() as other:
            await reap_stale_running_jobs(other)
        return ChatResult("answer", [], [], False, None)

    monkeypatch.setattr(runner._orchestrator, "execute", generate)
    await runner.run_chat_job(job.id, uuid4(), body)
    assert not calls
    await asyncio.gather(*(runner.run_chat_job(job.id, job.user_id, body) for _ in range(2)))
    await runner.run_chat_job(job.id, job.user_id, body)
    assert calls == [job.user_id]
    async with sessions() as session:
        final = await get_job(session, job.id)
        costs = await session.scalars(select(LlmUsageLogORM.cost_usd).where(LlmUsageLogORM.user_id == job.user_id))
        assert list(costs) == [Decimal("0.12")]
        messages = await session.scalars(
            select(MessageORM.content).where(MessageORM.conversation_id == job.conversation_id)
        )
        if expire:
            assert final.status == "error" and final.result is None
            assert list(messages) == []
        else:
            assert final.status == "done" and final.result["reply"] == "answer"
            assert list(messages) == ["answer"]


async def test_budget_denial_is_not_a_provider_incident(chat, monkeypatch):
    from teacher_helper.use_cases.chat_orchestrator import ChatOrchestratorUseCase

    class Model:
        async def complete_with_tools(self, *args):
            pytest.fail("over-budget job reached provider")

    sessions, job = chat
    async with sessions.begin() as session:
        user = await session.get(UserORM, job.user_id)
        user.llm_monthly_cost_limit_usd = Decimal("0.01")
    monkeypatch.setattr(runner, "_orchestrator", ChatOrchestratorUseCase(Model(), None))
    await runner.run_chat_job(job.id, job.user_id, ChatRequest(message="Hello"))
    async with sessions() as session:
        current = await get_job(session, job.id)
        assert current.status == "error" and "limicie" in current.error
        assert not await session.scalar(select(SystemIncidentORM).where(SystemIncidentORM.user_id == job.user_id))
