"""C5/C8: cursor pagination, new-turn-only jobs, summary context and no idle transaction during model work."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from teacher_helper.adapters.http import create_app, deps, routes_chat
from teacher_helper.config import get_settings
from teacher_helper.infrastructure import http_client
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
from teacher_helper.infrastructure.jobs import GenerationJobORM, create_job, get_job
from teacher_helper.infrastructure.llm_openrouter import OpenRouterLlmClient
from teacher_helper.infrastructure.rate_limit_db import RateLimitEventORM
from teacher_helper.use_cases import chat_job_runner as runner
from teacher_helper.use_cases.chat_orchestrator import ChatOrchestratorUseCase
from teacher_helper.use_cases.ports import LlmCompletion

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
TABLES = [
    UserORM, ProjectORM, TopicORM, FileAssetORM, ConversationORM, MessageORM, GenerationJobORM,
    LlmUsageLogORM, LlmBudgetReservationORM, SystemIncidentORM, RateLimitEventORM,
]


def answer(text):
    return LlmCompletion(text=text, provider="test", model="test", cost_usd=0.001)


@pytest.fixture
async def world(postgres, monkeypatch):
    engine = create_async_engine(postgres)
    tables = [m.__table__ for m in TABLES]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(runner, "async_session_factory", sessions)
    me = UserORM(id=uuid4(), email=f"{uuid4()}@example.invalid")
    other = UserORM(id=uuid4(), email=f"{uuid4()}@example.invalid")
    mine, foreign = uuid4(), uuid4()
    async with sessions.begin() as session:
        session.add_all([me, other])
        await session.flush()
        session.add(ConversationORM(id=mine, user_id=me.id, updated_at=T0))
        session.add(ConversationORM(id=foreign, user_id=other.id, updated_at=T0))
        await session.flush()
        session.add(MessageORM(id=uuid4(), conversation_id=foreign, role="user", content="secret", created_at=T0))

    async def db_session():
        async with sessions() as session:
            yield session

    app = create_app()
    app.dependency_overrides[deps.get_db_session] = db_session
    app.dependency_overrides[deps.require_approved] = lambda: me
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        yield sessions, engine, client, me, mine, foreign
    finally:
        await client.aclose()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await engine.dispose()


async def seed(sessions, conversation_id, n, per_second=1):
    async with sessions.begin() as session:
        for i in range(n):
            session.add(
                MessageORM(
                    id=uuid4(),
                    conversation_id=conversation_id,
                    role="user" if i % 2 == 0 else "assistant",
                    content=f"m{i}",
                    created_at=T0 + timedelta(seconds=i // per_second),
                )
            )


async def test_message_pages_cover_the_thread_once_and_keep_the_old_contract(world):
    sessions, _, client, _, mine, foreign = world
    await seed(sessions, mine, 11, per_second=2)  # shared timestamps: the cursor must break ties by id
    url = f"/v1/conversations/{mine}/messages"
    everything = (await client.get(url)).json()
    assert len(everything) == 11

    newest = (await client.get(url, params={"limit": 4})).json()
    assert newest == everything[-4:]
    older = (await client.get(url, params={"limit": 4, "before": newest[0]["id"]})).json()
    assert older == everything[-8:-4]
    increment = (await client.get(url, params={"limit": 50, "after": everything[6]["id"]})).json()
    assert increment == everything[7:]

    async with sessions() as session:
        secret = await session.scalar(select(MessageORM.id).where(MessageORM.conversation_id == foreign))
    assert (await client.get(url, params={"after": str(secret)})).status_code == 400
    assert (await client.get(f"/v1/conversations/{foreign}/messages", params={"limit": 4})).status_code == 404
    assert (await client.get(url, params={"limit": 4, "after": str(secret), "before": str(secret)})).status_code == 400
    assert (await client.get(url, params={"limit": 201})).status_code == 422


async def test_conversation_pages_are_stable_and_owned(world):
    sessions, _, client, me, _, foreign = world
    async with sessions.begin() as session:
        for i in range(6):
            session.add(ConversationORM(id=uuid4(), user_id=me.id, updated_at=T0 + timedelta(seconds=i // 2)))
    everything = (await client.get("/v1/conversations")).json()
    assert len(everything) == 7 and str(foreign) not in {c["id"] for c in everything}

    seen, params = [], {"limit": 3}
    while page := (await client.get("/v1/conversations", params=params)).json():
        seen += page
        params = {"limit": 3, "before_updated_at": page[-1]["updated_at"], "before_id": page[-1]["id"]}
    assert seen == everything
    assert (await client.get("/v1/conversations", params={"before_id": str(foreign)})).status_code == 400


class Model:
    """Records what reaches the model and whether a DB connection stays checked out."""

    def __init__(self, engine):
        self.engine, self.calls, self.checked_out = engine, [], []

    async def complete(self, system, user):
        self.checked_out.append(self.engine.pool.checkedout())
        self.calls.append(user)
        return answer(f"summary {len(self.calls)}")

    async def complete_with_tools(self, system, messages, tools):
        self.checked_out.append(self.engine.pool.checkedout())
        self.history = [m["content"] for m in messages[:-1]]
        return answer("done")


async def run_turn(sessions, me, cid, text, **body):
    async with sessions.begin() as session:
        session.add(MessageORM(id=uuid4(), conversation_id=cid, role="user", content=text, created_at=func.now()))
        payload = {"message": text, **body}
        job = await create_job(session, user_id=me.id, conversation_id=cid, kind="chat", payload=payload)
    await runner.run_chat_job(job.id, me.id, routes_chat.ChatRequest(**payload))
    async with sessions() as session:
        assert (await get_job(session, job.id)).status == "done"


async def test_summary_continues_from_saved_point_without_holding_a_connection(world, monkeypatch):
    sessions, engine, _, me, mine, _ = world
    model = Model(engine)
    monkeypatch.setattr(runner, "_llm_summary", model)
    monkeypatch.setattr(runner, "_orchestrator", ChatOrchestratorUseCase(model, None))
    monkeypatch.setattr(get_settings(), "chat_summary_recent_turns", 2)
    await seed(sessions, mine, 10)

    await run_turn(sessions, me, mine, "first")
    head_1 = model.calls[0]
    assert "m0" in head_1 and "m6" in head_1 and "m7" not in head_1
    assert model.history[0].endswith("summary 1") and model.history[1:4] == ["m7", "m8", "m9"]

    await run_turn(sessions, me, mine, "second")
    head_2 = model.calls[1]
    # only the previous summary plus messages that left the tail since then
    assert "summary 1" in head_2 and "m7" in head_2 and "m8" in head_2
    assert "m6" not in head_2 and "m9" not in head_2
    assert model.history[0].endswith("summary 2") and model.history[1:] == ["m9", "first", "done", "second"]
    async with sessions() as session:
        assert (await session.get(ConversationORM, mine)).extra["context"]["covers_count"] == 9
    assert model.checked_out == [0, 0, 0, 0]


async def test_saved_thread_ignores_client_history_and_does_not_store_it(world, monkeypatch):
    sessions, engine, client, me, mine, _ = world
    started = []

    async def capture(job_id, user_id, body):
        started.append(job_id)

    monkeypatch.setattr(routes_chat, "run_chat_job", capture)
    await seed(sessions, mine, 2)
    stale = [{"role": "user", "content": "stale copy from an old tab"}]
    response = await client.post("/v1/chat", json={"message": "new", "conversation_id": str(mine), "history": stale})
    assert response.status_code == 202
    async with sessions() as session:
        job = await get_job(session, started[0])
        assert "history" not in job.payload and job.payload["message"] == "new"
    rows = (await client.get(f"/v1/conversations/{mine}/messages")).json()
    assert [r["content"] for r in rows] == ["m0", "m1", "new"]

    model = Model(engine)
    monkeypatch.setattr(runner, "_orchestrator", ChatOrchestratorUseCase(model, None))
    async with sessions.begin() as session:
        await session.delete(await session.get(GenerationJobORM, started[0]))
    await run_turn(sessions, me, mine, "again", history=stale)
    assert model.history == ["m0", "m1", "new", "again"]


async def test_llm_client_reuses_one_connection_pool_until_shutdown(monkeypatch):
    seen = []
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        reply = {"choices": [{"message": {"content": "ok"}}]}
        client = real(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=reply)))
        seen.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    await http_client.close_shared_client()
    first, second = OpenRouterLlmClient("k", "m"), OpenRouterLlmClient("k", "m")
    await first.complete("s", "u")
    await first.complete("s", "u")
    await second.complete("s", "u")
    assert len(seen) == 1
    await http_client.close_shared_client()
    assert seen[0].is_closed
