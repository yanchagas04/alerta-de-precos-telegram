"""Fluxo completo, do post ao /economia, com Postgres real e Telegram simulado."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from sqlalchemy import func, select

from app.bot import handlers
from app.extraction.gemini import Extractor
from app.models import Group, Offer, Product, Purchase
from app.offers import OfferService
from tests.conftest import OWNER

NOW = datetime.now(UTC)


class StubReader:
    def __init__(self):
        self.links = []

    async def add_group(self, link):
        self.links.append(link)
        return Group(title="Promos & Cia", link=link)


@pytest.fixture
def reader():
    return StubReader()


@pytest.fixture
def send(bot, sessions, reader):
    handlers.router._parent_router = None  # o router é do módulo; cada teste tem um dispatcher
    dispatcher = handlers.create_dispatcher(OWNER, sessions, reader)

    async def _send(text=None, *, callback=None, user=OWNER):
        chat = Chat(id=user, type="private")
        sender = User(id=user, is_bot=False, first_name="Yan")
        message = Message(message_id=1, date=NOW, chat=chat, from_user=sender, text=text)
        if callback:
            query = CallbackQuery(
                id="1", from_user=sender, chat_instance="1", data=callback, message=message
            )
            update = Update(update_id=1, callback_query=query)
        else:
            update = Update(update_id=1, message=message)
        await dispatcher.feed_update(bot, update)

    return _send


@pytest.fixture
def service(sessions, bot):
    return OfferService(sessions, Extractor(None, ""), bot, OWNER)


@pytest.fixture
async def publish(sessions, service):
    from app.extraction.schema import Post

    async with sessions.begin() as session:
        group = Group(telegram_chat_id=-1001, title="Grupo <X>", link="https://t.me/grupo")
        session.add(group)
    counter = iter(range(1, 1000))

    async def _publish(text, hours_ago=0):
        post = Post(
            message_id=next(counter),
            text=text,
            posted_at=datetime.now(UTC) - timedelta(hours=hours_ago),
            link="https://t.me/c/1/1",
        )
        await service.process_post(group, post, await service.active_products())

    return _publish


async def count(sessions, model):
    async with sessions() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def test_from_post_to_savings(send, publish, telegram, sessions):
    await send("/adicionar_produto iPhone 15")
    await publish("iPhone 15\nR$ 4.000 no pix", hours_ago=72)
    await publish("iPhone 15\nR$ 5.000 no pix", hours_ago=48)
    assert len(telegram.texts) == 1  # posts antigos entram só no histórico

    await publish("iPhone 15 <b>\nR$ 4.200 no pix\n10x de R$ 450 sem juros\nhttps://amzn.to/b")
    alert = telegram.calls[-1]
    assert "iPhone 15 &lt;b&gt;" in alert.text
    assert "Menor: R$ 4.000,00" in alert.text and "+5,0%" in alert.text
    assert "Média: R$ 4.500,00 · −6,7%" in alert.text
    assert "Maior: R$ 5.000,00" in alert.text and "−16,0%" in alert.text
    assert "Melhor avaliar antes" in alert.text and "mais perto do menor" in alert.text
    buttons = [row[0] for row in alert.reply_markup.inline_keyboard]
    assert [b.text for b in buttons] == [
        "Comprei no Pix · R$ 4.200,00",
        "Comprei em 10x · R$ 4.500,00",
    ]

    await send("/historico_de_preco iphone 15")
    assert "Último: R$ 4.200,00" in telegram.texts[-1]

    await send(callback=buttons[0].callback_data)
    assert any(isinstance(c, EditMessageReplyMarkup) for c in telegram.calls)
    assert "economia de R$ 300,00" in telegram.texts[-1]

    await send(callback=buttons[0].callback_data)  # toque duplo
    await send(callback=buttons[1].callback_data)
    assert await count(sessions, Purchase) == 1

    await send("/listar_produtos")
    assert "vazia" in telegram.texts[-1]
    await send("/economia")
    assert "gasto: <b>R$ 4.200,00" in telegram.texts[-1]
    assert "economizado: <b>R$ 300,00" in telegram.texts[-1]

    await send("/adicionar_produto IPHONE 15")  # volta com o histórico
    assert await count(sessions, Product) == 1
    await publish("iPhone 15\nR$ 3.500 no pix")
    assert "Vale a pena" in telegram.texts[-1]


async def test_repeated_offer_is_not_stored(send, publish, telegram, sessions):
    await send("/adicionar_produto iPhone 15")
    await publish("iPhone 15\nR$ 4.000 no pix\nhttps://amzn.to/a")
    await publish("iPhone 15 128GB\nR$ 4.000 no pix")
    assert await count(sessions, Offer) == 1
    await publish("iPhone 15\nR$ 4.000 no pix\nhttps://kabum.com.br/a")  # outra loja
    await publish("iPhone 15\nR$ 3.900 no pix\nhttps://amzn.to/a")  # outro preço
    assert await count(sessions, Offer) == 3


async def test_same_price_counts_again_after_24h(send, publish, sessions):
    await send("/adicionar_produto iPhone 15")
    await publish("iPhone 15\nR$ 4.000 no pix", hours_ago=25)
    await publish("iPhone 15\nR$ 4.000 no pix")
    assert await count(sessions, Offer) == 2


async def test_first_purchase_has_no_comparison(send, publish, telegram, sessions):
    await send("/adicionar_produto iPhone 15")
    await publish("iPhone 15\nR$ 4.000 no pix")
    assert "Primeiro registro" in telegram.texts[-1]
    await send(callback="buy:1:pix")
    await send("/economia")
    assert "sem base de comparação" in telegram.texts[-1]
    async with sessions() as session:
        assert (await session.scalar(select(Purchase))).amount_paid == D("4000")


async def test_failed_alert_is_retried(send, publish, service, telegram):
    await send("/adicionar_produto iPhone 15")
    telegram.fail = True
    await publish("iPhone 15\nR$ 4.000 no pix")
    telegram.fail = False
    await service.notify_pending()
    await service.notify_pending()
    assert sum("🔔" in t for t in telegram.texts) == 1


async def test_strangers_are_ignored(send, telegram, sessions):
    await send("/adicionar_produto iPhone 15", user=7)
    await send(callback="buy:1:pix", user=7)
    assert telegram.calls == []
    assert await count(sessions, Product) == 0


async def test_products_and_groups_commands(send, telegram, sessions, reader):
    await send("/adicionar_produto")
    assert "Informe o nome" in telegram.texts[-1]
    await send("/adicionar_produto Café <forte>")
    await send("/listar_produtos")
    assert "Café &lt;forte&gt;" in telegram.texts[-1]
    await send("/remover_produto cafe forte")
    assert "saiu da lista" in telegram.texts[-1]
    await send("/remover_produto cafe forte")
    assert "Não achei" in telegram.texts[-1]
    await send("/historico_de_preco cafe forte")
    assert "Ainda não vi" in telegram.texts[-1]

    await send("https://t.me/+abc")
    await send("/adicionar_grupo @promos")
    assert reader.links == ["https://t.me/+abc", "@promos"]
    assert "Promos &amp; Cia" in telegram.texts[-1]

    async with sessions.begin() as session:
        session.add(Group(telegram_chat_id=-1, title="G", link="t.me/g"))
    await send("/listar_grupos")
    assert 'href="https://t.me/g"' in telegram.texts[-1]
    await send("/remover_grupo 1")
    await send("/listar_grupos")
    assert "Nenhum grupo" in telegram.texts[-1]
    await send("/remover_grupo 99999999999999999999")
    assert "Informe o número" in telegram.texts[-1]


async def test_invalid_button_data(send, telegram):
    await send(callback="buy:99:pix")
    assert isinstance(telegram.calls[-1], AnswerCallbackQuery)
    await send("oi")
    assert isinstance(telegram.calls[-1], SendMessage)
