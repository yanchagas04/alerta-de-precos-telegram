from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Money = Numeric(12, 2)
Timestamp = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class Group(Base):
    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    title: Mapped[str] = mapped_column(Text)
    link: Mapped[str] = mapped_column(Text)
    last_message_id: Mapped[int] = mapped_column(BigInteger, default=0)
    active: Mapped[bool] = mapped_column(default=True)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    normalized_name: Mapped[str] = mapped_column(Text, unique=True)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        UniqueConstraint("product_id", "group_id", "message_id"),
        Index("ix_offers_product_id_posted_at", "product_id", "posted_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"))
    message_id: Mapped[int] = mapped_column(BigInteger)
    message_link: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    store: Mapped[str | None] = mapped_column(Text)
    store_url: Mapped[str | None] = mapped_column(Text)
    coupon: Mapped[str | None] = mapped_column(Text)
    price_pix: Mapped[Decimal | None] = mapped_column(Money)
    installment_total: Mapped[Decimal | None] = mapped_column(Money)
    installments: Mapped[int | None]
    price_other: Mapped[Decimal | None] = mapped_column(Money)
    # Menor preço do post: base das comparações de histórico.
    reference_price: Mapped[Decimal] = mapped_column(Money)
    extracted_by: Mapped[str] = mapped_column(String(10))
    posted_at: Mapped[datetime] = mapped_column(Timestamp)
    notified_at: Mapped[datetime | None] = mapped_column(Timestamp)

    product: Mapped[Product] = relationship()
    group: Mapped[Group] = relationship()


class Purchase(Base):
    __tablename__ = "purchases"

    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), unique=True)
    method: Mapped[str] = mapped_column(String(12))
    amount_paid: Mapped[Decimal] = mapped_column(Money)
    # Nulos quando não havia nenhuma oferta anterior para comparar.
    average_price: Mapped[Decimal | None] = mapped_column(Money)
    savings: Mapped[Decimal | None] = mapped_column(Money)
    purchased_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())

    offer: Mapped[Offer] = relationship()
