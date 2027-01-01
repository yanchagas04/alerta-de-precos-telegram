import os
from datetime import UTC, datetime

import psycopg
import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import EditMessageReplyMarkup, SendMessage
from aiogram.types import Chat, Message
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.db import create_engine, create_session_factory

OWNER = 42
ADMIN_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5433/precos"
)
# Banco separado: os testes nunca tocam nos dados de desenvolvimento.
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/precos_test"


class FakeTelegram(BaseSession):
    """Registra as chamadas do bot em vez de enviá-las."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail = False

    async def make_request(self, bot, method, timeout=None):  # noqa: ASYNC109
        if self.fail:
            raise ConnectionError("sem rede")
        self.calls.append(method)
        if isinstance(method, SendMessage | EditMessageReplyMarkup):
            chat = Chat(id=OWNER, type="private")
            return Message(message_id=len(self.calls), date=datetime.now(UTC), chat=chat)
        return True

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        raise NotImplementedError
        yield

    @property
    def texts(self):
        return [c.text for c in self.calls if isinstance(c, SendMessage)]


@pytest.fixture(scope="session")
def database_url():
    try:
        connection = psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("Postgres indisponível: rode `docker compose up -d db`")
    with connection:
        connection.execute("DROP DATABASE IF EXISTS precos_test WITH (FORCE)")
        connection.execute("CREATE DATABASE precos_test")
    os.environ["DATABASE_URL"] = TEST_URL
    command.upgrade(Config("alembic.ini"), "head")
    return TEST_URL.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture
async def sessions(database_url):
    engine = create_engine(database_url)
    async with engine.begin() as connection:
        await connection.execute(
            text("TRUNCATE groups, products, offers, purchases RESTART IDENTITY CASCADE")
        )
    yield create_session_factory(engine)
    await engine.dispose()


@pytest.fixture
def telegram():
    return FakeTelegram()


@pytest.fixture
def bot(telegram):
    return Bot("1:teste", session=telegram, default=DefaultBotProperties(parse_mode="HTML"))
