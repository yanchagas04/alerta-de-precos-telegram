import logging
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ErrorEvent,
    LinkPreviewOptions,
    Message,
)
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.bot import messages
from app.db import SessionFactory
from app.extraction.schema import PaymentMethod
from app.matching import normalize
from app.models import Group, Offer, Product, Purchase
from app.offers import PurchaseError, price_history, register_purchase
from app.reader import GroupError, Reader

logger = logging.getLogger(__name__)
router = Router()

COMMANDS = [
    BotCommand(command="adicionar_produto", description="Monitorar um produto"),
    BotCommand(command="remover_produto", description="Parar de monitorar um produto"),
    BotCommand(command="listar_produtos", description="Ver produtos monitorados"),
    BotCommand(command="historico_de_preco", description="Menor, maior e último preço"),
    BotCommand(command="economia", description="Quanto você já economizou"),
    BotCommand(command="adicionar_grupo", description="Ler um grupo de promoções"),
    BotCommand(command="remover_grupo", description="Parar de ler um grupo"),
    BotCommand(command="listar_grupos", description="Ver grupos monitorados"),
]
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
MAX_NAME = 100


async def find_product(sessions: SessionFactory, name: str) -> Product | None:
    async with sessions() as session:
        return await session.scalar(
            select(Product).where(Product.normalized_name == normalize(name))
        )


@router.message(CommandStart())
@router.message(Command("help", "ajuda"))
async def show_help(message: Message) -> None:
    await message.answer(messages.HELP)


@router.message(Command("adicionar_produto"))
async def add_product(message: Message, command: CommandObject, sessions: SessionFactory) -> None:
    name = " ".join((command.args or "").split())
    normalized = normalize(name)
    if not normalized or len(name) > MAX_NAME:
        await message.answer(
            f"Informe o nome do produto, com até {MAX_NAME} caracteres. "
            "Exemplo: /adicionar_produto iPhone 15 128GB"
        )
        return
    async with sessions.begin() as session:
        product = await session.scalar(
            select(Product).where(Product.normalized_name == normalized).with_for_update()
        )
        if product and product.active:
            reply = f"<b>{messages.escape(product.name)}</b> já está na sua lista."
        else:
            if product:
                product.active = True
            else:
                session.add(Product(name=name, normalized_name=normalized))
            reply = f"✅ Vou avisar quando <b>{messages.escape(name)}</b> aparecer em promoção."
    await message.answer(reply)


@router.message(Command("remover_produto"))
async def remove_product(
    message: Message, command: CommandObject, sessions: SessionFactory
) -> None:
    async with sessions.begin() as session:
        product = await session.scalar(
            select(Product).where(
                Product.normalized_name == normalize(command.args or ""), Product.active
            )
        )
        if product:
            product.active = False
    if product:
        await message.answer(
            f"🗑 <b>{messages.escape(product.name)}</b> saiu da lista. O histórico foi mantido."
        )
    else:
        await message.answer("Não achei esse produto na lista. Confira em /listar_produtos.")


@router.message(Command("listar_produtos"))
async def list_products(message: Message, sessions: SessionFactory) -> None:
    async with sessions() as session:
        products = await session.scalars(
            select(Product).where(Product.active).order_by(Product.name)
        )
        await message.answer(messages.products_text(products.all()))


@router.message(Command("historico_de_preco"))
async def show_history(message: Message, command: CommandObject, sessions: SessionFactory) -> None:
    product = await find_product(sessions, command.args or "")
    if product is None:
        await message.answer(
            "Não conheço esse produto. Use o nome como aparece em /listar_produtos."
        )
        return
    async with sessions() as session:
        stats = await price_history(session, product.id)
    await message.answer(messages.history_text(product, stats))


@router.message(Command("economia"))
async def show_economy(message: Message, sessions: SessionFactory) -> None:
    async with sessions() as session:
        purchases = await session.scalars(
            select(Purchase)
            .options(joinedload(Purchase.offer).joinedload(Offer.product))
            .order_by(Purchase.purchased_at.desc())
        )
        await message.answer(messages.economy_text(purchases.all()))


@router.message(Command("listar_grupos"))
async def list_groups(message: Message, sessions: SessionFactory) -> None:
    async with sessions() as session:
        groups = await session.scalars(select(Group).where(Group.active).order_by(Group.id))
        text = messages.groups_text(groups.all())
    await message.answer(text, link_preview_options=NO_PREVIEW)


@router.message(Command("remover_grupo"))
async def remove_group(message: Message, command: CommandObject, sessions: SessionFactory) -> None:
    number = (command.args or "").strip()
    group = None
    # O limite evita estourar o inteiro da coluna.
    if re.fullmatch(r"[0-9]{1,9}", number):
        async with sessions.begin() as session:
            group = await session.get(Group, int(number))
            if group and not group.active:
                group = None
            if group:
                group.active = False
    if group:
        await message.answer(f"🗑 Parei de ler <b>{messages.escape(group.title)}</b>.")
    else:
        await message.answer("Informe o número do grupo, como aparece em /listar_grupos.")


@router.message(Command("adicionar_grupo"))
async def add_group_command(message: Message, command: CommandObject, reader: Reader) -> None:
    await add_group(message, command.args or "", reader)


@router.message(F.text.regexp(r"^\s*(?:https?://)?(?:t|telegram)\.me/\S+\s*$"))
async def add_group_link(message: Message, reader: Reader) -> None:
    await add_group(message, message.text, reader)


async def add_group(message: Message, link: str, reader: Reader) -> None:
    try:
        group = await reader.add_group(link.strip())
    except GroupError as error:
        await message.answer(str(error))
    else:
        await message.answer(f"✅ Agora leio <b>{messages.escape(group.title)}</b>.")


@router.callback_query(F.data.regexp(r"^buy:(\d+):(\w+)$").as_("match"))
async def buy(
    callback: CallbackQuery, match: re.Match[str], sessions: SessionFactory, bot: Bot
) -> None:
    try:
        purchase = await register_purchase(
            sessions, int(match.group(1)), PaymentMethod(match.group(2))
        )
    except PurchaseError as error:
        await callback.answer(str(error), show_alert=True)
        return
    await callback.answer("Compra registrada!")
    try:
        # Pelo bot, e não por callback.message, que pode vir inacessível em mensagens antigas.
        await bot.edit_message_reply_markup(
            chat_id=callback.message.chat.id,
            message_id=callback.message.message_id,
            reply_markup=messages.bought_keyboard(purchase.amount_paid),
        )
    except TelegramBadRequest:
        logger.warning("Não foi possível atualizar os botões da oferta %s", purchase.offer_id)
    await bot.send_message(
        callback.from_user.id,
        f"🛒 Compra de {messages.brl(purchase.amount_paid)} registrada: "
        f"{messages.savings_line(purchase.savings)}. O produto saiu da lista.",
    )


@router.callback_query(F.data == "noop")
async def already_bought(callback: CallbackQuery) -> None:
    await callback.answer("Essa compra já foi registrada.")


@router.message()
async def unknown(message: Message) -> None:
    await message.answer("Não entendi. Veja os comandos em /ajuda.")


@router.errors()
async def on_error(event: ErrorEvent, bot: Bot, owner_id: int) -> bool:
    logger.error("Erro ao tratar uma atualização", exc_info=event.exception)
    await bot.send_message(owner_id, "Algo deu errado. Tente de novo em instantes.")
    return True


def create_dispatcher(owner_id: int, sessions: SessionFactory, reader: Reader) -> Dispatcher:
    dispatcher = Dispatcher(owner_id=owner_id, sessions=sessions, reader=reader)
    # O bot é de uso pessoal: qualquer outra pessoa (ou grupo) é ignorada em silêncio.
    dispatcher.message.filter(F.from_user.id == owner_id, F.chat.type == "private")
    dispatcher.callback_query.filter(F.from_user.id == owner_id)
    dispatcher.include_router(router)
    return dispatcher
