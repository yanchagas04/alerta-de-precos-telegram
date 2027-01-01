"""Gera a TELEGRAM_SESSION. Rode no seu computador: uv run python scripts/login.py

O código de login é digitado aqui, no terminal. Nunca o envie por uma conversa do Telegram:
o Telegram invalida códigos compartilhados em chats.
"""

from getpass import getpass

from telethon.sessions import StringSession
from telethon.sync import TelegramClient

api_id = int(input("API ID (my.telegram.org): "))
api_hash = getpass("API hash (não aparece na tela): ").strip()

client = TelegramClient(StringSession(), api_id, api_hash)
client.start(
    phone=lambda: input("Telefone com DDI, ex.: +5511999999999: "),
    password=lambda: getpass("Senha da verificação em duas etapas: "),
)
with client:
    me = client.get_me()
    print(f"\nConectado. OWNER_TELEGRAM_ID={me.id}")
    print("\nEsta sessão dá acesso à sua conta. Guarde-a como uma senha:\n")
    print(f"TELEGRAM_SESSION={client.session.save()}")
