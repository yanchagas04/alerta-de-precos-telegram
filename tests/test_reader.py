import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from telethon import errors, types

from app import reader as reader_module
from app.models import Group
from app.reader import GroupError, Reader, message_link, post_text


class FakeClient:
    """Imita o Telethon e acusa o uso simultâneo da mesma sessão."""

    online = 0
    max_online = 0

    def __init__(self, messages=()):
        self.messages = list(messages)
        self.entities = {}
        self.invite = None
        self.revoked = False

    async def connect(self):
        self.disconnected = asyncio.get_running_loop().create_future()
        FakeClient.online += 1
        FakeClient.max_online = max(FakeClient.max_online, FakeClient.online)

    async def disconnect(self):
        if not self.disconnected.done():
            self.disconnected.set_result(None)
            FakeClient.online -= 1

    async def is_user_authorized(self):
        return not self.revoked

    async def get_dialogs(self):
        return []

    def add_event_handler(self, handler, event):
        self.handler = handler

    async def iter_messages(self, chat_id, min_id, reverse):
        if self.revoked:
            raise errors.SessionRevokedError(None)
        for message in [m for m in self.messages if m.id > min_id]:
            yield message

    async def get_messages(self, entity, limit):
        return [message(77)]

    async def get_entity(self, key):
        return self.entities[key if isinstance(key, str) else key.channel_id]

    async def __call__(self, request):
        return self.invite


class FakeOffers:
    def __init__(self):
        self.posts = []
        self.fail_on = None
        self.warnings = []

    async def active_products(self):
        return []

    async def process_post(self, group, post, products):
        self.posts.append(post.message_id)
        if post.message_id == self.fail_on:
            raise ValueError("post estranho")

    async def notify_pending(self):
        pass


def message(id, text="oi", **extra):
    fields = dict(id=id, message=text, entities=None, reply_markup=None, date=datetime.now(UTC))
    return SimpleNamespace(**fields | extra)


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.02)


@pytest.fixture
def make_reader(sessions, database_url, monkeypatch):
    monkeypatch.setattr(reader_module, "LOCK_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(reader_module, "DEBOUNCE_SECONDS", 0)
    FakeClient.online = FakeClient.max_online = 0

    def _make(client):
        offers = FakeOffers()

        async def notify(text):
            offers.warnings.append(text)

        reader = Reader(
            database_url=database_url,
            sessions=sessions,
            offers=offers,
            create_client=lambda: client,
            notify_owner=notify,
        )
        return reader, offers

    return _make


async def add_group(sessions, **fields):
    async with sessions.begin() as session:
        session.add(Group(telegram_chat_id=-1001, title="G", link="t.me/g", **fields))


async def last_id(sessions):
    async with sessions() as session:
        return await session.scalar(select(Group.last_message_id))


async def test_only_one_instance_connects(make_reader):
    old, _ = make_reader(FakeClient())
    new, _ = make_reader(FakeClient())
    old.start()
    await until(lambda: old.connected)
    new.start()
    await asyncio.sleep(0.3)
    assert not new.connected

    await old.stop()
    await until(lambda: new.connected)
    assert FakeClient.max_online == 1
    await new.stop()
    assert FakeClient.online == 0


async def test_recovers_missed_posts_and_reads_new_ones(make_reader, sessions):
    await add_group(sessions, last_message_id=10)
    client = FakeClient([message(9), message(11), message(12, ""), message(13)])
    reader, offers = make_reader(client)
    offers.fail_on = 11  # um post com erro não pode travar os seguintes
    reader.start()
    await until(lambda: offers.posts == [11, 13])

    client.messages.append(message(14))
    await until(lambda: reader.connected)
    await client.handler(SimpleNamespace(chat_id=-1001))
    await client.handler(SimpleNamespace(chat_id=-999))
    await until(lambda: 14 in offers.posts)
    await reader.stop()
    assert await last_id(sessions) == 14


async def test_reconnects_after_disconnect(make_reader, monkeypatch):
    monkeypatch.setattr(reader_module, "RETRY_SECONDS", 0.05)
    client = FakeClient()
    reader, _ = make_reader(client)
    reader.start()
    await until(lambda: reader.connected)
    first = client.disconnected
    await asyncio.sleep(0.1)
    await client.disconnect()
    await until(lambda: reader.connected and client.disconnected is not first)
    await reader.stop()


async def test_warns_when_session_is_revoked_while_reading(make_reader, sessions, monkeypatch):
    monkeypatch.setattr(reader_module, "RETRY_SECONDS", 0.05)
    await add_group(sessions)
    client = FakeClient()
    reader, offers = make_reader(client)
    reader.start()
    await until(lambda: reader.connected)
    client.revoked = True
    await reader.sync_all()
    await until(lambda: offers.warnings)
    assert "scripts/login.py" in offers.warnings[0]
    await reader.stop()
    assert FakeClient.online == 0


def channel(**extra):
    return types.Channel(
        id=5, title="Promos", photo=None, date=None, access_hash=1, megagroup=True, **extra
    )


async def test_add_group(make_reader, sessions):
    client = FakeClient()
    client.entities = {
        "promos": channel(), 5: channel(), "fora": channel(left=True), "joao": types.User(id=1)
    }  # fmt: skip
    client.invite = types.ChatInviteAlready(chat=channel())
    reader, _ = make_reader(client)
    with pytest.raises(GroupError, match="conectado"):
        await reader.add_group("@promos")
    reader.start()
    await until(lambda: reader.connected)

    links = ["@promos", "t.me/promos", "https://t.me/promos/123", "https://t.me/c/5/9",
             "https://t.me/+AbC-1", "https://t.me/joinchat/AbC"]  # fmt: skip
    for link in links:
        assert (await reader.add_group(link)).telegram_chat_id == -1000000000005
    assert await last_id(sessions) == 77

    client.invite = types.ChatInvite(title="x", photo=None, participants_count=1, color=1)
    refused = {
        "t.me/fora": "não participa",
        "t.me/+x": "não participa",
        "t.me/joao": "não é de um grupo",
        "bobagem": "Envie um link",
    }
    for link, reason in refused.items():
        with pytest.raises(GroupError, match=reason):
            await reader.add_group(link)
    await reader.stop()


def test_post_text_exposes_hidden_links():
    hidden = types.MessageEntityTextUrl(offset=3, length=6, url="https://amzn.to/x")
    button = types.KeyboardInlineButton("Loja", types.InlineButtonTypeUrl("https://kabum.com.br"))
    markup = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([button])])
    post = message(1, "🔥 Compre já", entities=[hidden], reply_markup=markup)
    assert post_text(post) == "🔥 Compre (https://amzn.to/x) já\nLoja (https://kabum.com.br)"


def test_message_link():
    assert message_link(-1000000000005, 9) == "https://t.me/c/5/9"
    assert message_link(-5, 9) is None
