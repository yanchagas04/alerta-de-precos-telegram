from types import SimpleNamespace

import httpx
import pytest
from aiogram.methods import DeleteWebhook, SetWebhook

from app import main
from app.bot import handlers
from app.config import get_settings
from app.main import app

CRON, WEBHOOK = "c" * 16, "w" * 16


@pytest.fixture
async def api(monkeypatch, bot):
    for name, value in {
        "DATABASE_URL": "postgresql://x/y",
        "TELEGRAM_BOT_TOKEN": "1:x",
        "OWNER_TELEGRAM_ID": "42",
        "TELEGRAM_API_ID": "1",
        "TELEGRAM_API_HASH": "x",
        "CRON_SECRET": CRON,
        "WEBHOOK_SECRET": WEBHOOK,
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()

    state = SimpleNamespace(syncs=0, updates=[])

    async def sync_all():
        state.syncs += 1

    async def feed_update(bot, update):
        state.updates.append(update)
        raise RuntimeError("falha no handler")

    app.state.bot = bot
    app.state.reader = SimpleNamespace(connected=False, sync_all=sync_all)
    app.state.dispatcher = SimpleNamespace(feed_update=feed_update)
    app.state.sync_task = None
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        state.client = client
        yield state
    get_settings.cache_clear()


async def test_health_does_not_depend_on_reader(api):
    response = await api.client.get("/health")
    assert (response.status_code, response.json()["reader_connected"]) == (200, False)


async def test_cron_requires_secret(api):
    assert (await api.client.post("/cron/sync")).status_code == 401
    wrong = {"Authorization": "Bearer errado-é".encode("latin-1")}
    assert (await api.client.post("/cron/sync", headers=wrong)).status_code == 401
    right = {"Authorization": f"Bearer {CRON}"}
    assert (await api.client.post("/cron/sync", headers=right)).status_code == 202
    await app.state.sync_task
    assert api.syncs == 1


async def test_webhook_requires_secret_and_never_fails(api):
    update = {"update_id": 1}
    assert (await api.client.post("/telegram/webhook", json=update)).status_code == 401
    headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK}
    response = await api.client.post("/telegram/webhook", json=update, headers=headers)
    assert (response.status_code, len(api.updates)) == (200, 1)


async def test_startup_registers_webhook_and_shutdown_keeps_it(
    api, monkeypatch, bot, telegram, database_url
):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("TELEGRAM_SESSION", "")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://precos.onrender.com")
    get_settings.cache_clear()
    monkeypatch.setattr(main, "Bot", lambda *_, **__: bot)
    handlers.router._parent_router = None
    async with main.lifespan(app):
        webhook = next(c for c in telegram.calls if isinstance(c, SetWebhook))
        assert webhook.url == "https://precos.onrender.com/telegram/webhook"
        assert webhook.secret_token == WEBHOOK
    assert not any(isinstance(c, DeleteWebhook) for c in telegram.calls)
