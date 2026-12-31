"""Short PostgreSQL transactions. No budget lock or checkout across provider I/O."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.models import LlmBudgetReservationORM as Hold
from teacher_helper.infrastructure.db.models import LlmUsageLogORM as Usage
from teacher_helper.infrastructure.db.models import UserORM
from teacher_helper.infrastructure.usage_limits import effective_user_llm_monthly_cost_limit_usd
from teacher_helper.use_cases.budget import AccountingError, BudgetExceeded

TEXT_USD = 0.05
IMAGE_USD = 0.20


@dataclass
class Reservation:
    sessions: async_sessionmaker[AsyncSession]
    id: UUID
    user_id: UUID
    amount: Decimal
    started: datetime = field(init=False)
    settling: bool = False

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self.sessions.begin() as db:
                yield db
        except BudgetExceeded:
            raise
        except Exception:
            raise AccountingError() from None

    async def admit(self) -> None:
        settings = get_settings()
        async with self.transaction() as db:
            # One site-wide lock also protects shared headroom across different accounts.
            await db.execute(select(func.pg_advisory_xact_lock(0x54484232)))
            self.started = datetime.now(timezone.utc)
            start = self.started.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            user = await db.get(UserORM, self.user_id)
            if user is None:
                raise BudgetExceeded()
            personal = effective_user_llm_monthly_cost_limit_usd(user, settings)
            site = settings.llm_monthly_cost_hard_limit_usd
            # One READ COMMITTED snapshot sees either a hold or its replacement charge.
            ledger = union_all(
                select(Usage.user_id, Usage.cost_usd.label("amount")).where(
                    Usage.created_at >= start, Usage.dry_run.is_(False)
                ),
                select(Hold.user_id, Hold.amount).where(Hold.created_at >= start),
            ).subquery()
            total = func.sum(ledger.c.amount)
            spent, mine = (await db.execute(select(total, total.filter(ledger.c.user_id == self.user_id)))).one()
            for limit, used in ((site, spent), (personal, mine)):
                if limit is not None and (used or 0) + self.amount > Decimal(str(limit)):
                    raise BudgetExceeded()
            db.add(Hold(id=self.id, user_id=self.user_id, amount=self.amount, created_at=self.started))

    async def finish(self, usage: Usage | None = None) -> None:
        # A failed settlement must leave the hold intact for reconciliation.
        self.settling = True
        async with self.transaction() as db:
            removed = await db.scalar(
                delete(Hold).where(Hold.id == self.id, Hold.user_id == self.user_id).returning(Hold.id)
            )
            if removed is None:
                raise RuntimeError("Missing budget reservation")
            if usage is not None:
                if usage.user_id != self.user_id or usage.dry_run:
                    raise ValueError("Invalid budget owner or usage")
                usage.created_at = self.started
                cost = usage.cost_usd
                if cost is None or not cost.is_finite() or cost < 0:
                    usage.cost_usd = self.amount
                db.add(usage)

    async def media(self, provider: str, model: str, module: str, cost: float | None = None) -> None:
        await self.finish(
            Usage(
                user_id=self.user_id,
                provider=provider,
                model=model[:256],
                call_kind="module",
                module_name=module,
                cost_usd=Decimal(str(cost)) if cost is not None else None,
                dry_run=False,
            )
        )


@asynccontextmanager
async def reserve(session: AsyncSession, user_id: UUID, estimate: float) -> AsyncIterator[Reservation]:
    amount = Decimal(str(estimate))
    if not amount.is_finite() or amount < Decimal("0.00000001"):
        raise BudgetExceeded()
    hold = Reservation(async_sessionmaker(session.bind), uuid4(), user_id, amount)
    await hold.admit()
    try:
        yield hold
    finally:
        if not hold.settling:
            await hold.finish()
