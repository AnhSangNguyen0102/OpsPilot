from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import String, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


@dataclass(frozen=True)
class CatalogEntry:
    """The part of a product that rarely changes, so it is safe to cache."""

    sku: str
    name: str
    price_cents: int


class InsufficientStockError(Exception):
    """Raised when a reservation asks for more units than are in stock."""


class InventoryRepo(Protocol):
    async def get_catalog_entry(self, sku: str) -> CatalogEntry | None: ...

    async def get_stock(self, sku: str) -> int | None: ...

    async def reserve(self, sku: str, quantity: int) -> None:
        """Take `quantity` units out of stock, or raise InsufficientStockError."""
        ...

    async def release(self, sku: str, quantity: int) -> None:
        """Put `quantity` units back, undoing a reservation."""
        ...


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "products"

    sku: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    price_cents: Mapped[int]
    stock: Mapped[int]


# Large stock so background load (task 2.6) does not run it out during an experiment.
SEED_PRODUCTS: list[dict[str, str | int]] = [
    {"sku": "SKU-001", "name": "Mechanical keyboard", "price_cents": 8900, "stock": 1_000_000},
    {"sku": "SKU-002", "name": "Wireless mouse", "price_cents": 2900, "stock": 1_000_000},
    {"sku": "SKU-003", "name": "USB-C hub", "price_cents": 4500, "stock": 1_000_000},
    {"sku": "SKU-004", "name": "27-inch monitor", "price_cents": 25900, "stock": 1_000_000},
    {"sku": "SKU-005", "name": "Laptop stand", "price_cents": 3900, "stock": 1_000_000},
]


class PostgresInventoryRepo:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def init_schema(self) -> None:
        """Create the products table and seed it; safe to run on every start."""
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(insert(Product).values(SEED_PRODUCTS).on_conflict_do_nothing())

    async def get_catalog_entry(self, sku: str) -> CatalogEntry | None:
        stmt = select(Product.sku, Product.name, Product.price_cents).where(Product.sku == sku)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        if row is None:
            return None
        return CatalogEntry(sku=row.sku, name=row.name, price_cents=row.price_cents)

    async def get_stock(self, sku: str) -> int | None:
        async with self._engine.connect() as conn:
            stock = await conn.scalar(select(Product.stock).where(Product.sku == sku))
        return stock

    async def reserve(self, sku: str, quantity: int) -> None:
        # One conditional UPDATE, so two concurrent orders cannot both take the last unit.
        stmt = (
            update(Product)
            .where(Product.sku == sku, Product.stock >= quantity)
            .values(stock=Product.stock - quantity)
            .returning(Product.sku)
        )
        async with self._engine.begin() as conn:
            updated = (await conn.execute(stmt)).one_or_none()
        if updated is None:
            raise InsufficientStockError(sku)

    async def release(self, sku: str, quantity: int) -> None:
        stmt = update(Product).where(Product.sku == sku).values(stock=Product.stock + quantity)
        async with self._engine.begin() as conn:
            await conn.execute(stmt)
