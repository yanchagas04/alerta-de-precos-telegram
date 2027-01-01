"""Leitor dos grupos: usa a conta do dono (MTProto), pois bots não leem grupos alheios."""

import asyncio
import logging
import re
from collections.abc import Callable
from contextlib import suppress

import psycopg
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from telethon import TelegramClient, errors, events, types, utils
from telethon.helpers import add_surrogate, del_surrogate
from telethon.sessions import StringSession
from telethon.tl.functions.messages import CheckChatInviteRequest

from app.db import SessionFactory
from app.extraction.schema import Post
from app.models import Group
from app.offers import OfferService

logger = logging.getLogger(__name__)

LOCK_KEY = 7_203_815_562  # qualquer número fixo; identifica esta aplicação no Postgres
LOCK_RETRY_SECONDS = 5
HEARTBEAT_SECONDS = 15
RETRY_SECONDS = 15
INVALID_SESSION_RETRY_SECONDS = 600
# Junta mensagens que chegam em sequência em uma única busca.
DEBOUNCE_SECONDS = 1

INVITE_LINK = re.compile(r"^(?:https?://)?(?:t|telegram)\.me/(?:\+|joinchat/)([\w-]+)/?$", re.I)
PRIVATE_LINK = re.compile(r"^(?:https?://)?(?:t|telegram)\.me/c/(\d+)(?:/.*)?$", re.I)
PUBLIC_LINK = re.compile(
    r"^(?:@|(?:https?://)?(?:t|telegram)\.me/(?:s/)?)([a-z]\w{3,31})(?:[/?].*)?$", re.I
)

NOT_A_MEMBER = (
    "Sua conta não participa desse grupo. Entre nele pelo Telegram e envie o link de novo."
)


class GroupError(Exception):
    """O grupo não pode ser adicionado; a mensagem é mostrada ao usuário."""


class InvalidSession(Exception):
    """O Telegram recusou a sessão: é preciso gerar outra com scripts/login.py."""


def post_text(message: types.Message) -> str:
    """Texto do post com os links ocultos (e de botões) escritos logo após o rótulo."""
    text = add_surrogate(message.message or "")
    for entity in sorted(message.entities or [], key=lambda e: e.offset, reverse=True):
        if isinstance(entity, types.MessageEntityTextUrl):
            end = entity.offset + entity.length
            text = f"{text[:end]} ({entity.url}){text[end:]}"
    text = del_surrogate(text)
    if isinstance(message.reply_markup, types.ReplyInlineMarkup):
        for row in message.reply_markup.rows:
            for button in row.buttons:
                if isinstance(button.type, types.InlineButtonTypeUrl):
                    text += f"\n{button.text} ({button.type.url})"
    return text


def message_link(chat_id: int, message_id: int) -> str | None:
    """Grupos básicos não têm link de mensagem; canais e supergrupos têm."""
    real_id, peer_type = utils.resolve_id(chat_id)
    return f"https://t.me/c/{real_id}/{message_id}" if peer_type is types.PeerChannel else None


class Reader:
    def __init__(
        self,
        *,
        database_url: str,
        sessions: SessionFactory,
        offers: OfferService,
        create_client: Callable[[], TelegramClient] | None,
        notify_owner: Callable[[str], object],
    ) -> None:
        self._lock_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        self._sessions = sessions
        self._offers = offers
        self._create_client = create_client
        self._notify_owner = notify_owner
        self._client: TelegramClient | None = None
        self._task: asyncio.Task[None] | None = None
        # Serializa o processamento: evita avaliar a mesma oferta em paralelo.
        self._sync_lock = asyncio.Lock()
        self._dirty: set[int] = set()
        self._wake = asyncio.Event()
        self._chat_ids: set[int] = set()

    @property
    def connected(self) -> bool:
        return self._client is not None

    def start(self) -> None:
        if self._create_client is None:
            logger.warning("TELEGRAM_SESSION não definida: os grupos não serão lidos")
            return
        self._task = asyncio.create_task(self._supervise())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    # --- conexão -----------------------------------------------------------------------

    async def _supervise(self) -> None:
        warned = False
        while True:
            try:
                await self._run()
            except (InvalidSession, errors.AuthKeyError, errors.UnauthorizedError) as error:
                logger.error("Sessão do Telegram inválida: %r", error)
                if not warned:
                    warned = True
                    with suppress(Exception):
                        await self._notify_owner(
                            "⚠️ O Telegram encerrou a sessão que lê seus grupos. Gere outra com "
                            "scripts/login.py e atualize TELEGRAM_SESSION."
                        )
                await asyncio.sleep(INVALID_SESSION_RETRY_SECONDS)
            except errors.FloodWaitError as error:
                logger.warning("O Telegram pediu uma pausa de %ss", error.seconds)
                await asyncio.sleep(error.seconds)
            except Exception:
                logger.exception("Leitor interrompido; nova tentativa em %ss", RETRY_SECONDS)
                await asyncio.sleep(RETRY_SECONDS)

    async def _run(self) -> None:
        """Mantém o leitor conectado enquanto esta instância tiver a trava.

        Num deploy, a instância antiga e a nova ficam no ar juntas. Duas conexões com a mesma
        sessão fazem o Telegram invalidá-la, então só conecta quem tem o advisory lock. Ele é
        do Postgres e some sozinho se a conexão cair.
        """
        async with await psycopg.AsyncConnection.connect(
            self._lock_url, autocommit=True, connect_timeout=10
        ) as lock:
            while not await self._try_lock(lock):
                logger.info("Outra instância está lendo os grupos; aguardando")
                await asyncio.sleep(LOCK_RETRY_SECONDS)

            client = self._create_client()
            worker = None
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    raise InvalidSession("sessão não autorizada")
                # StringSession não guarda os grupos; a lista de conversas os torna acessíveis.
                await client.get_dialogs()
                client.add_event_handler(self._on_message, events.NewMessage())
                self._client = client
                logger.info("Leitor conectado")
                worker = asyncio.create_task(self._sync_when_notified())
                await self.sync_all()
                await self._watch(client, lock)
            finally:
                self._client = None
                if worker:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                # Desconecta antes de o bloco `async with` soltar a trava.
                await client.disconnect()

    @staticmethod
    async def _try_lock(lock: psycopg.AsyncConnection) -> bool:
        cursor = await lock.execute("SELECT pg_try_advisory_lock(%s::bigint)", (LOCK_KEY,))
        return (await cursor.fetchone())[0]

    @staticmethod
    async def _watch(client: TelegramClient, lock: psycopg.AsyncConnection) -> None:
        """Retorna com erro quando o Telegram desconecta ou a trava é perdida."""
        while True:
            done, _ = await asyncio.wait({client.disconnected}, timeout=HEARTBEAT_SECONDS)
            if done:
                await client.disconnected
                raise ConnectionError("o Telegram encerrou a conexão")
            await asyncio.wait_for(lock.execute("SELECT 1"), timeout=10)

    # --- leitura -----------------------------------------------------------------------

    async def _on_message(self, event: events.NewMessage.Event) -> None:
        """Só sinaliza: a busca por `last_message_id` garante ordem e não perde posts."""
        if event.chat_id in self._chat_ids:
            self._dirty.add(event.chat_id)
            self._wake.set()

    async def _sync_when_notified(self) -> None:
        while True:
            await self._wake.wait()
            await asyncio.sleep(DEBOUNCE_SECONDS)
            self._wake.clear()
            chat_ids, self._dirty = self._dirty, set()
            try:
                await self.sync_all(chat_ids)
            except Exception:
                logger.exception("Falha ao ler posts novos; o cron tentará de novo")

    async def sync_all(self, chat_ids: set[int] | None = None) -> None:
        """Busca posts novos em todos os grupos ativos, ou só nos informados."""
        async with self._sync_lock:
            try:
                async with self._sessions() as session:
                    groups = (await session.scalars(select(Group).where(Group.active))).all()
                self._chat_ids = {g.telegram_chat_id for g in groups}
                for group in groups:
                    if chat_ids is None or group.telegram_chat_id in chat_ids:
                        await self._sync_group(group)
                if chat_ids is None:
                    await self._offers.notify_pending()
            except SQLAlchemyError:
                logger.exception("Banco indisponível; os posts serão lidos na próxima tentativa")

    async def _sync_group(self, group: Group) -> None:
        client = self._client
        if client is None:
            return
        products = await self._offers.active_products()
        last_id = group.last_message_id
        try:
            async for message in client.iter_messages(
                group.telegram_chat_id, min_id=last_id, reverse=True
            ):
                text = post_text(message)
                if text:
                    post = Post(
                        message_id=message.id,
                        text=text,
                        posted_at=message.date,
                        link=message_link(group.telegram_chat_id, message.id),
                    )
                    try:
                        await self._offers.process_post(group, post, products)
                    except SQLAlchemyError:
                        raise  # falha do banco: não avança, para tentar este post de novo
                    except Exception:
                        logger.exception("Post %s ignorado por erro", post.link or post.message_id)
                last_id = message.id
        except SQLAlchemyError:
            raise
        except (errors.AuthKeyError, errors.UnauthorizedError):
            # Sessão revogada: ao desconectar, _supervise reconecta, confirma e avisa o dono.
            logger.exception("O Telegram recusou a sessão durante a leitura")
            await client.disconnect()
        except Exception:
            # Ex.: você saiu do grupo. Não pode impedir a leitura dos outros.
            logger.exception("Não foi possível ler o grupo %r", group.title)
        finally:
            if last_id > group.last_message_id:
                async with self._sessions.begin() as session:
                    stored = await session.get(Group, group.id)
                    stored.last_message_id = max(stored.last_message_id, last_id)

    # --- cadastro de grupos ------------------------------------------------------------

    async def add_group(self, link: str) -> Group:
        client = self._client
        if client is None:
            raise GroupError("Ainda não estou conectado à sua conta. Tente de novo em instantes.")
        try:
            entity = await self._resolve(client, link)
            latest = await client.get_messages(entity, limit=1)
        except (errors.InviteHashExpiredError, errors.InviteHashInvalidError) as error:
            raise GroupError("Esse convite é inválido ou expirou.") from error
        except (errors.ChannelPrivateError, errors.ChannelInvalidError) as error:
            raise GroupError(NOT_A_MEMBER) from error
        except errors.FloodWaitError as error:
            raise GroupError(
                f"O Telegram pediu uma pausa. Tente de novo em {error.seconds} segundos."
            ) from error
        except (ValueError, errors.UsernameInvalidError, errors.UsernameNotOccupiedError) as error:
            raise GroupError("Não encontrei esse grupo. Confira o link.") from error

        chat_id = utils.get_peer_id(entity)
        last_id = latest[0].id if latest else 0
        async with self._sessions.begin() as session:
            group = await session.scalar(select(Group).where(Group.telegram_chat_id == chat_id))
            if group is None:
                group = Group(telegram_chat_id=chat_id, last_message_id=last_id)
                session.add(group)
            elif not group.active:
                group.last_message_id = last_id
            group.title = entity.title
            group.link = f"https://t.me/{link[1:]}" if link.startswith("@") else link
            group.active = True
        self._chat_ids.add(chat_id)
        return group

    @staticmethod
    async def _resolve(client: TelegramClient, link: str) -> types.Chat | types.Channel:
        if match := INVITE_LINK.match(link):
            invite = await client(CheckChatInviteRequest(match[1]))
            if not isinstance(invite, types.ChatInviteAlready):
                raise GroupError(NOT_A_MEMBER)
            entity = invite.chat
        elif match := PRIVATE_LINK.match(link):
            entity = await client.get_entity(types.PeerChannel(int(match[1])))
        elif match := PUBLIC_LINK.match(link):
            entity = await client.get_entity(match[1])
        else:
            raise GroupError("Envie um link como https://t.me/nome_do_grupo ou o convite do grupo.")

        if not isinstance(entity, types.Chat | types.Channel):
            raise GroupError("Esse link não é de um grupo nem de um canal.")
        if entity.left:
            raise GroupError(NOT_A_MEMBER)
        return entity


def telethon_client_factory(
    session: str | None, api_id: int, api_hash: str
) -> Callable[[], TelegramClient] | None:
    if not session:
        return None
    return lambda: TelegramClient(StringSession(session), api_id, api_hash)
