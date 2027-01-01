"""Textos (HTML do Telegram) e teclados."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.extraction.schema import PaymentMethod
from app.models import Group, Offer, Product, Purchase
from app.pricing import PricePoint, PriceStats, Verdict, judge, percent_diff

TIMEZONE = ZoneInfo("America/Sao_Paulo")
MAX_MESSAGE = 4000

VERDICT_EMOJI = {
    Verdict.FIRST_RECORD: "🆕",
    Verdict.WORTH_IT: "✅",
    Verdict.CONSIDER: "🤔",
    Verdict.AVOID: "🚫",
}

HELP = (
    "Eu leio seus grupos de promoção e aviso quando um produto da sua lista aparecer.\n\n"
    "<b>Produtos</b>\n"
    "/adicionar_produto &lt;nome&gt;\n"
    "/remover_produto &lt;nome&gt;\n"
    "/listar_produtos\n"
    "/historico_de_preco &lt;nome&gt;\n"
    "/economia\n\n"
    "<b>Grupos</b>\n"
    "/adicionar_grupo &lt;link&gt; (ou só envie o link)\n"
    "/remover_grupo &lt;número&gt;\n"
    "/listar_grupos"
)


def brl(value: Decimal) -> str:
    text = f"{abs(value):,.2f}".translate(str.maketrans(",.", ".,"))
    return f"{'−' if value < 0 else ''}R$ {text}"


def percent(value: Decimal) -> str:
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}{abs(value)}%".replace(".", ",")


def day(date: datetime) -> str:
    return date.astimezone(TIMEZONE).strftime("%d/%m/%Y")


def link(url: str, label: str) -> str:
    if "://" not in url:
        url = f"https://{url}"
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'


def clip(lines: Sequence[str]) -> str:
    """Corta em linhas inteiras para não quebrar o HTML nem o limite do Telegram."""
    text = ""
    for line in lines:
        if len(text) + len(line) > MAX_MESSAGE:
            return text + "…"
        text += line + "\n"
    return text.rstrip()


def payment_options(offer: Offer) -> list[tuple[PaymentMethod, Decimal, str]]:
    options = []
    if offer.price_pix:
        options.append((PaymentMethod.PIX, offer.price_pix, "no Pix"))
    if offer.installment_total:
        label = f"em {offer.installments}x"
        options.append((PaymentMethod.INSTALLMENTS, offer.installment_total, label))
    if offer.price_other:
        options.append((PaymentMethod.OTHER, offer.price_other, "por"))
    return options


def offer_keyboard(offer: Offer) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Comprei {label} · {brl(amount)}",
                    callback_data=f"buy:{offer.id}:{method}",
                )
            ]
            for method, amount, label in payment_options(offer)
        ]
    )


def bought_keyboard(amount: Decimal) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(text=f"✅ Comprado · {brl(amount)}", callback_data="noop")
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


def verdict_text(price: Decimal, history: PriceStats | None) -> str:
    verdict = judge(price, history)
    text = f"{VERDICT_EMOJI[verdict]} <b>{verdict.value}</b>"
    if history is None:
        return text

    if price < history.average:
        versus_average = "abaixo da média"
    elif price > history.average:
        versus_average = "acima da média"
    else:
        versus_average = "na média"

    if verdict is not Verdict.CONSIDER:
        return f"{text} ({versus_average})"

    above = price - history.lowest.price
    below = history.highest.price - price
    if above == below:
        closer = "Está no meio do caminho entre os dois"
    else:
        closer = f"Está mais perto do {'menor' if above < below else 'maior'}"
    return (
        f"{text}: {brl(above)} acima do menor e {brl(below)} abaixo do maior. "
        f"{closer} e {versus_average}."
    )


def offer_text(offer: Offer, history: PriceStats | None) -> str:
    price = offer.reference_price

    def compared(emoji: str, name: str, point: PricePoint) -> str:
        diff = percent(percent_diff(price, point.price))
        return f"{emoji} {name}: {brl(point.price)} ({day(point.date)}) · {diff}"

    store = f" · {escape(offer.store)}" if offer.store else ""
    lines = [f"🔔 <b>{escape(offer.title)}</b>{store}"]
    if offer.price_pix:
        lines.append(f"💰 Pix: <b>{brl(offer.price_pix)}</b>")
    if offer.price_other:
        lines.append(f"💵 Preço: <b>{brl(offer.price_other)}</b>")
    if offer.installment_total and offer.installments:
        each = offer.installment_total / offer.installments
        lines.append(
            f"💳 {offer.installments}x de {brl(each)} sem juros ({brl(offer.installment_total)})"
        )
    if offer.coupon:
        lines.append(f"🎟 Cupom: <code>{escape(offer.coupon)}</code>")

    lines.append("")
    if history:
        lines += [
            compared("📉", "Menor", history.lowest),
            f"📊 Média: {brl(history.average)} · {percent(percent_diff(price, history.average))}",
            compared("📈", "Maior", history.highest),
            "",
        ]
    lines += [verdict_text(price, history), ""]

    source = [link(offer.group.link, offer.group.title)]
    if offer.message_link:
        source.append(link(offer.message_link, "ver post"))
    if offer.store_url:
        source.append(link(offer.store_url, "abrir loja"))
    lines.append("📢 " + " · ".join(source))
    return "\n".join(lines)


def products_text(products: Sequence[Product]) -> str:
    if not products:
        return "Sua lista está vazia. Use /adicionar_produto &lt;nome&gt;."
    return clip(["<b>Produtos monitorados</b>", *(f"• {escape(p.name)}" for p in products)])


def groups_text(groups: Sequence[Group]) -> str:
    if not groups:
        return "Nenhum grupo ainda. Envie o link de um grupo do qual você participa."
    return clip(
        ["<b>Grupos monitorados</b>", *(f"{g.id}. {link(g.link, g.title)}" for g in groups)]
    )


def history_text(product: Product, stats: PriceStats | None) -> str:
    title = f"<b>{escape(product.name)}</b>"
    if stats is None:
        return f"{title}\nAinda não vi nenhuma promoção desse produto."
    return "\n".join(
        [
            title,
            f"📉 Menor: {brl(stats.lowest.price)} ({day(stats.lowest.date)})",
            f"📈 Maior: {brl(stats.highest.price)} ({day(stats.highest.date)})",
            f"🕐 Último: {brl(stats.latest.price)} ({day(stats.latest.date)})",
        ]
    )


def savings_line(savings: Decimal | None) -> str:
    if savings is None:
        return "sem base de comparação"
    if savings < 0:
        return f"{brl(-savings)} acima da média"
    return f"economia de {brl(savings)}"


def economy_text(purchases: Sequence[Purchase]) -> str:
    if not purchases:
        return "Nenhuma compra registrada ainda. Toque em “Comprei” quando aproveitar uma oferta."
    spent = sum((p.amount_paid for p in purchases), Decimal(0))
    saved = sum((p.savings or Decimal(0) for p in purchases), Decimal(0))
    return clip(
        [
            f"💸 Total gasto: <b>{brl(spent)}</b>",
            f"🐷 Total economizado: <b>{brl(saved)}</b>",
            "<i>Comparado ao preço médio visto antes de cada compra.</i>",
            "",
            *(
                f"• {escape(p.offer.product.name)}: {brl(p.amount_paid)} "
                f"em {day(p.purchased_at)} ({savings_line(p.savings)})"
                for p in purchases
            ),
        ]
    )
