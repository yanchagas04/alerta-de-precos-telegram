import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.types import Update
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response

from app.bot.handlers import COMMANDS, create_dispatcher
from app.config import get_settings
from app.db import create_engine, create_session_factory
from app.extraction.gemini import Extractor
from app.offers import OfferService
from app.reader import Reader, telethon_client_factory

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telethon").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/telegram/webhook"
ALLOWED_UPDATES = ["message", "callback_query"]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    database_url = settings.database_url.get_secret_value()
    engine = create_engine(database_url)
    sessions = create_session_factory(engine)
    bot = Bot(
        settings.telegram_bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode="HTML"),
    )
    gemini_key = settings.gemini_api_key
    extractor = Extractor(gemini_key and gemini_key.get_secret_value(), settings.gemini_model)
    owner_id = settings.owner_telegram_id
    session = settings.telegram_session
    reader = Reader(
        database_url=database_url,
        sessions=sessions,
        offers=OfferService(sessions, extractor, bot, owner_id),
        create_client=telethon_client_factory(
            session and session.get_secret_value(),
            settings.telegram_api_id,
            settings.telegram_api_hash.get_secret_value(),
        ),
        notify_owner=lambda text: bot.send_message(owner_id, text),
    )
    dispatcher = create_dispatcher(owner_id, sessions, reader)
    app.state.bot, app.state.dispatcher, app.state.reader = bot, dispatcher, reader
    app.state.sync_task = None

    await bot.set_my_commands(COMMANDS)
    polling = None
    if settings.base_url:
        await bot.set_webhook(
            settings.base_url + WEBHOOK_PATH,
            secret_token=settings.webhook_secret.get_secret_value(),
            allowed_updates=ALLOWED_UPDATES,
        )
    else:
        logger.info("PUBLIC_URL não definida: recebendo comandos por polling")
        await bot.delete_webhook()
        polling = asyncio.create_task(
            dispatcher.start_polling(
                bot, handle_signals=False, allowed_updates=ALLOWED_UPDATES, close_bot_session=False
            )
        )
    reader.start()
    try:
        yield
    finally:
        # O webhook não é removido: num deploy, a nova instância já está usando-o.
        await reader.stop()
        for task in (polling, app.state.sync_task):
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await bot.session.close()
        await engine.dispose()


app = FastAPI(
    title="Alerta de preços", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)


def matches_secret(received: str | None, expected: str) -> bool:
    return secrets.compare_digest((received or "").encode(), expected.encode())


def require_cron_secret(authorization: str | None = Header(default=None)) -> None:
    expected = f"Bearer {get_settings().cron_secret.get_secret_value()}"
    if not matches_secret(authorization, expected):
        raise HTTPException(401)


def require_webhook_secret(
    token: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
) -> None:
    if not matches_secret(token, get_settings().webhook_secret.get_secret_value()):
        raise HTTPException(401)


@app.get("/health")
async def health(request: Request) -> dict[str, object]:
    """Sempre 200: durante um deploy, a instância nova ainda não pode ter a trava do leitor."""
    return {"status": "ok", "reader_connected": request.app.state.reader.connected}


@app.post("/cron/sync", status_code=202, dependencies=[Depends(require_cron_secret)])
async def cron_sync(request: Request) -> dict[str, bool]:
    """Mantém o serviço acordado e recupera posts e alertas perdidos."""
    state = request.app.state
    if state.sync_task is None or state.sync_task.done():
        state.sync_task = asyncio.create_task(state.reader.sync_all())
    return {"reader_connected": state.reader.connected}


@app.post(WEBHOOK_PATH, dependencies=[Depends(require_webhook_secret)])
async def telegram_webhook(request: Request) -> Response:
    state = request.app.state
    update = Update.model_validate(await request.json(), context={"bot": state.bot})
    try:
        await state.dispatcher.feed_update(state.bot, update)
    except Exception:
        # Responder erro faria o Telegram reenviar a mesma atualização várias vezes.
        logger.exception("Falha ao tratar uma atualização do Telegram")
    return Response()
