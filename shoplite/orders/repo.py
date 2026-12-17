import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import DateTime, String, Uuid, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


@dataclass(frozen=True)
class OrderRecord:
    id: uuid.UUID
    sku: str
    quantity: int
    amount_cents: int
    status: str
    payment_id: str
    created_at: datetime


class OrderRepo(Protocol):
    async def save(self, order: OrderRecord) -> None: ...

    async def get(self, order_id: uuid.UUID) -> OrderRecord | None: ...


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    sku: Mapped[str] = mapped_column(String(32))
    quantity: Mapped[int]
    amount_cents: Mapped[int]
    status: Mapped[str] = mapped_column(String(20))
    payment_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PostgresOrderRepo:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def init_schema(self) -> None:
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def save(self, order: OrderRecord) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                insert(Order).values(
                    id=order.id,
                    sku=order.sku,
                    quantity=order.quantity,
                    amount_cents=order.amount_cents,
                    status=order.status,
                    payment_id=order.payment_id,
                    created_at=order.created_at,
                )
            )

    async def get(self, order_id: uuid.UUID) -> OrderRecord | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(select(*Order.__table__.columns).where(Order.id == order_id))
            ).one_or_none()
        if row is None:
            return None
        return OrderRecord(
            id=row.id,
            sku=row.sku,
            quantity=row.quantity,
            amount_cents=row.amount_cents,
            status=row.status,
            payment_id=row.payment_id,
            created_at=row.created_at,
        )
