"""Ofertas e compras: o que acontece entre um post do grupo e um alerta."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from aiogram import Bot
from aiogram.types import LinkPreviewOptions
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.bot import messages
from app.db import SessionFactory
from app.extraction.gemini import Extractor
from app.extraction.schema import ExtractedOffer, PaymentMethod, Post
from app.matching import find_block
from app.models import Group, Offer, Product, Purchase
from app.pricing import PricePoint, PriceStats, compute_savings, compute_stats

logger = logging.getLogger(__name__)

# Repetição da mesma oferta dentro da janela é ignorada; post mais velho não gera alerta.
REPEAT_WINDOW = timedelta(hours=24)
ALERT_MAX_AGE = timedelta(hours=24)


async def price_history(
    session: AsyncSession, product_id: int, before_offer_id: int | None = None
) -> PriceStats | None:
    query = select(Offer.reference_price, Offer.posted_at).where(Offer.product_id == product_id)
    if before_offer_id is not None:
        query = query.where(Offer.id < before_offer_id)
    return compute_stats([PricePoint(*row) for row in await session.execute(query)])


async def _already_seen(
    session: AsyncSession, product_id: int, offer: ExtractedOffer, posted_at: datetime
) -> bool:
    """Mesmo produto e preços em outro post recente.

    Os grupos omitem dados diferentes, então um campo ausente em um dos lados não conta
    como diferença. O menor preço sempre precisa ser igual.
    """
    conditions = [
        or_(column == value, column.is_(None))
        for column, value in (
            (Offer.store, offer.store),
            (Offer.price_pix, offer.price_pix),
            (Offer.price_other, offer.price_other),
            (Offer.installment_total, offer.installment_total),
            (Offer.installments, offer.installments),
        )
        if value is not None
    ]
    query = select(Offer.id).where(
        Offer.product_id == product_id,
        Offer.reference_price == offer.reference_price,
        Offer.posted_at >= posted_at - REPEAT_WINDOW,
        *conditions,
    )
    return (await session.scalar(query.limit(1))) is not None


class OfferService:
    def __init__(
        self, sessions: SessionFactory, extractor: Extractor, bot: Bot, owner_id: int
    ) -> None:
        self._sessions = sessions
        self._extractor = extractor
        self._bot = bot
        self._owner_id = owner_id

    async def active_products(self) -> Sequence[Product]:
        async with self._sessions() as session:
            return (await session.scalars(select(Product).where(Product.active))).all()

    async def process_post(self, group: Group, post: Post, products: Sequence[Product]) -> None:
        for product in products:
            if find_block(product.name, post.text) is None:
                continue
            extracted = await self._extractor.extract(product.name, post)
            if extracted is None:
                logger.info("Post %s sem oferta de %r", post.link or post.message_id, product.name)
                continue
            offer_id = await self._save(group, post, product, extracted)
            if offer_id and datetime.now(UTC) - post.posted_at < ALERT_MAX_AGE:
                await self.notify(offer_id)

    async def _save(
        self, group: Group, post: Post, product: Product, extracted: ExtractedOffer
    ) -> int | None:
        async with self._sessions.begin() as session:
            current = await session.get(Product, product.id, with_for_update=True)
            if current is None or not current.active:
                return None
            if await _already_seen(session, product.id, extracted, post.posted_at):
                logger.info("Oferta repetida de %r ignorada", product.name)
                return None
            offer = Offer(
                product_id=product.id,
                group_id=group.id,
                message_id=post.message_id,
                message_link=post.link,
                posted_at=post.posted_at,
                title=extracted.title,
                description=extracted.description,
                store=extracted.store,
                store_url=extracted.store_url,
                coupon=extracted.coupon,
                price_pix=extracted.price_pix,
                installment_total=extracted.installment_total,
                installments=extracted.installments,
                price_other=extracted.price_other,
                reference_price=extracted.reference_price,
                extracted_by=extracted.extracted_by,
            )
            session.add(offer)
            await session.flush()
            return offer.id

    async def notify(self, offer_id: int) -> None:
        """Envia o alerta. Em caso de falha, `notified_at` fica nulo e o cron tenta de novo."""
        async with self._sessions() as session:
            offer = await session.get(Offer, offer_id, options=[joinedload(Offer.group)])
            history = await price_history(session, offer.product_id, before_offer_id=offer.id)
            try:
                await self._bot.send_message(
                    self._owner_id,
                    messages.offer_text(offer, history),
                    reply_markup=messages.offer_keyboard(offer),
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception:
                logger.exception("Falha ao enviar o alerta da oferta %s", offer_id)
                return
            offer.notified_at = datetime.now(UTC)
            await session.commit()

    async def notify_pending(self) -> None:
        async with self._sessions() as session:
            pending = (
                await session.scalars(
                    select(Offer.id)
                    .join(Offer.product)
                    .where(
                        Offer.notified_at.is_(None),
                        Offer.posted_at > datetime.now(UTC) - ALERT_MAX_AGE,
                        Product.active,
                    )
                    .order_by(Offer.id)
                )
            ).all()
        for offer_id in pending:
            await self.notify(offer_id)


class PurchaseError(Exception):
    """A compra não pode ser registrada; a mensagem é mostrada ao usuário."""


async def register_purchase(
    sessions: SessionFactory, offer_id: int, method: PaymentMethod
) -> Purchase:
    """Grava a compra e tira o produto da lista, em uma única transação."""
    async with sessions.begin() as session:
        offer = await session.get(Offer, offer_id)
        if offer is None:
            raise PurchaseError("Não encontrei essa oferta.")
        # A trava na linha do produto faz um toque duplo esperar e cair nas checagens abaixo.
        product = await session.get(Product, offer.product_id, with_for_update=True)
        if await session.scalar(select(Purchase.id).where(Purchase.offer_id == offer_id)):
            raise PurchaseError("Essa compra já foi registrada.")
        if not product.active:
            raise PurchaseError(
                "Esse produto não está mais na sua lista. Adicione-o de novo para registrar."
            )
        amount: Decimal | None = {
            PaymentMethod.PIX: offer.price_pix,
            PaymentMethod.INSTALLMENTS: offer.installment_total,
            PaymentMethod.OTHER: offer.price_other,
        }[method]
        if amount is None:
            raise PurchaseError("Essa oferta não tem esse método de pagamento.")

        history = await price_history(session, product.id, before_offer_id=offer.id)
        purchase = Purchase(
            offer=offer,
            method=method,
            amount_paid=amount,
            average_price=history.average if history else None,
            savings=compute_savings(amount, history),
        )
        session.add(purchase)
        product.active = False
        return purchase
