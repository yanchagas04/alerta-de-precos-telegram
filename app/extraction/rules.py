"""Extração por regex: usada sem chave do Gemini ou quando ele falha."""

import re
from decimal import Decimal
from urllib.parse import urlsplit

from app.extraction.schema import ExtractedOffer
from app.matching import (
    URL,
    find_block,
    fold,
    matches,
    normalize,
    strip_urls,
    token_pattern,
)

NUMBER = r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?(?![\d])"
# Sem "R$", um número só é preço quando o contexto deixa claro ("3899 no pix").
PRICE = re.compile(
    rf"r\$\s*(?P<a>{NUMBER})|(?<![\w.,])(?P<b>{NUMBER})(?=[ \t]*(?:reais|a vista|avista|no pix)\b)"
)
INSTALLMENTS = re.compile(rf"\b(?P<n>[2-9]|[1-9]\d)\s*x\s*(?:de\s*)?(?:r\$\s*)?(?P<value>{NUMBER})")
TOTAL_IN_INSTALLMENTS = re.compile(
    rf"r\$\s*(?P<total>{NUMBER})\s*(?:no cartao\s*)?(?:em\s*)?(?:ate\s*)?(?P<n>[2-9]|[1-9]\d)\s*x"
    r"(?!\s*(?:de\s*)?(?:r\$\s*)?\d)"
)
INTEREST_FREE = re.compile(r"\b(?:sem|s/)\s*juros")
WITH_INTEREST = re.compile(r"\b(?:com|c/)\s*juros")

PIX_BEFORE = re.compile(r"\bpix\b[^\w]{0,5}(?:(?:por|a|sai por)\b)?[^\w]{0,5}$")
PIX_AFTER = re.compile(
    r"^\W*(?:a vista|avista|pagando|(?:em\s*)?1\s*x)?\W*(?:no|via|em|com|pelo|por)?\W*pix\b"
)
# Valores que não são o preço: "cupom de R$ 50", "R$ 100 OFF", "frete R$ 20"...
NOT_PRICE_BEFORE = re.compile(
    r"\b(?:cupom|desconto|off|cashback|frete|economize|economia|acima|minimo|partir|ganhe|menos)\b"
    r"[^\d\n]{0,20}$"
)
NOT_PRICE_AFTER = re.compile(r"^\W*(?:reais\W*)?(?:de\s+)?(?:off|desconto|cashback|frete)\b")
OLD_PRICE_BEFORE = re.compile(r"(?:^|\W)de\W{0,4}$")

# Palavras que aparecem em linhas de preço e não indicam o título de outro produto.
FILLER_WORDS = frozenset(
    """a agora apenas app avista boleto cada cartao com compra compre conta corre credito de
    desconto do em final frete gratis hoje juros link loja melhor na no oferta ou parcelado
    parcelas pela pelo pix por preco promocao reais sai sem so somente total valor via vista vezes
    ate ta esta saindo caiu baixou aproveita corram que acaba gente pessoal""".split()
)
COUPON = re.compile(
    r"\bcupom\b[ \t]*(?:de desconto|(?:de )?r\$ ?[\d.,]+(?: off)?|\d+% ?(?:off)?)?"
    r"[ \t]*[:\-–➡>]*[ \t]*[`\"'*]*([A-Za-z0-9]{4,20})",
    re.I,
)

ACCESSORIES = ("capinha", "capa", "pelicula", "case")
ACCESSORIES_BEFORE_NAME = ("carregador", "cabo", "suporte", "pulseira", "adaptador", "bateria")
VARIANTS = ("pro", "max", "plus", "ultra", "mini", "lite", "fe", "ti", "super", "air")

STORES = {
    "amazon": "Amazon",
    "amzn": "Amazon",
    "mercadolivre": "Mercado Livre",
    "mercadolibre": "Mercado Livre",
    "magazineluiza": "Magalu",
    "magazinevoce": "Magalu",
    "magalu": "Magalu",
    "shopee": "Shopee",
    "shp": "Shopee",
    "kabum": "KaBuM!",
    "americanas": "Americanas",
    "casasbahia": "Casas Bahia",
    "pontofrio": "Ponto",
    "aliexpress": "AliExpress",
    "carrefour": "Carrefour",
    "terabyteshop": "Terabyte",
    "pichau": "Pichau",
    "fastshop": "Fast Shop",
    "samsung": "Samsung",
    "netshoes": "Netshoes",
    "submarino": "Submarino",
}
STORE_NAMES = {fold(name): name for name in STORES.values()} | {"magazine luiza": "Magalu"}


def parse_amount(raw: str) -> Decimal:
    """Converte `3.899,90`, `3899,90`, `3.899` e `3899.90`."""
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        raw = raw.replace(".", "")
    return Decimal(raw).quantize(Decimal("0.01"))


def find_numbers(text: str) -> set[Decimal]:
    """Todos os valores escritos no texto, para conferir o que a IA devolveu."""
    return {parse_amount(n) for n in re.findall(NUMBER, strip_urls(text))}


def find_urls(text: str) -> list[str]:
    return [url.rstrip(".,;!") for url in URL.findall(text)]


def is_telegram_url(url: str) -> bool:
    host = urlsplit(url if "://" in url else f"https://{url}").hostname or ""
    return host in {"t.me", "telegram.me", "www.t.me"} or host.endswith("whatsapp.com")


def find_store(text: str, url: str | None) -> str | None:
    if url:
        host = urlsplit(url if "://" in url else f"https://{url}").hostname or ""
        for label in host.split("."):
            if label in STORES:
                return STORES[label]
    folded = fold(strip_urls(text))
    for name, label in STORE_NAMES.items():
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", folded):
            return label
    return None


def find_coupon(text: str) -> str | None:
    for match in COUPON.finditer(strip_urls(text)):
        code = match.group(1)
        # Códigos têm números ou vêm em maiúsculas; evita capturar "cupom disponível".
        if code.isupper() or any(c.isdigit() for c in code):
            return code
    return None


def clean_description(text: str) -> str:
    lines = (
        " ".join(re.sub(r"\(\s*\)", "", strip_urls(line)).split()) for line in text.splitlines()
    )
    return "\n".join(line for line in lines if line)[:1000]


def _is_title_like(line: str) -> bool:
    """A linha nomeia um produto, e não só preço, pagamento ou chamada?"""
    folded = fold(strip_urls(line))
    if "cupom" in folded:
        return False
    words = re.findall(r"[a-z0-9]{2,}", PRICE.sub(" ", folded))
    names = [w for w in words if re.search(r"[a-z]", w) and not re.fullmatch(r"\d+x", w)]
    return sum(w not in FILLER_WORDS for w in names) >= 2


def _segment(product_name: str, text: str) -> tuple[str, str] | None:
    """Recorta a parte do post sobre o produto e devolve (título, trecho).

    Posts podem listar vários produtos; o trecho termina quando começa o próximo, que é um
    título seguido de preço, ou uma linha com título e preço.
    """
    start = find_block(product_name, text)
    if start is None:
        return None
    lines = text.splitlines()
    title = lines[start]
    kept: list[str] = []
    pending: list[str] = []
    has_price = False

    for index in range(start, len(lines)):
        line = lines[index]
        folded = fold(strip_urls(line))
        if PRICE.search(folded) or INSTALLMENTS.search(folded):
            if has_price and any(_is_title_like(candidate) for candidate in [*pending, line]):
                break
            kept += [*pending, line]
            pending = []
            has_price = True
        elif not has_price or URL.search(line):
            kept += [*pending, line]
            pending = []
        else:
            pending.append(line)
    else:
        kept += pending

    # Preço antes do nome: sem como separar produtos, usa o post inteiro.
    return title, "\n".join(kept) if has_price else text


def _is_other_product(product_name: str, title: str) -> bool:
    """Descarta acessórios e variantes (`iPhone 15 Pro` para quem busca `iPhone 15`)."""
    wanted = normalize(product_name)
    wanted_tokens = wanted.split()
    found = normalize(title)

    def unexpected(words: tuple[str, ...], text: str) -> bool:
        return any(w not in wanted_tokens and re.search(rf"\b{w}s?\b", text) for w in words)

    if "compativel" in found or unexpected(ACCESSORIES, found):
        return True

    positions = [m for t in wanted_tokens if (m := token_pattern(t).search(found))]
    if not positions:
        return False
    if unexpected(ACCESSORIES_BEFORE_NAME, found[: min(m.start() for m in positions)]):
        return True
    for token in wanted_tokens:
        if not any(c.isdigit() for c in token):
            continue
        for match in token_pattern(token).finditer(found):
            following = re.match(rf"\s?({'|'.join(VARIANTS)})\b", found[match.end() :])
            if following and following.group(1) not in wanted_tokens:
                return True
    return False


def _clean_title(line: str) -> str:
    title = strip_urls(line)
    title = re.split(r"\s*[-–|:]?\s*(?:por\s+)?R\$", title, maxsplit=1, flags=re.I)[0]
    title = re.sub(r"\(\s*\)|[\s\-–|:]*\b\d{1,2}x(?: de)?\s*$", "", title)
    return " ".join(title.strip(" \t*_-–|:•🔥🚨").split())[:200]


def _find_installments(folded: str) -> tuple[Decimal, int] | None:
    """(total, parcelas) da melhor condição sem juros."""
    found: list[tuple[Decimal, int]] = []
    for pattern in (TOTAL_IN_INSTALLMENTS, INSTALLMENTS):
        for match in pattern.finditer(folded):
            count = int(match["n"])
            rest_of_line = folded[match.end() :].split("\n", 1)[0][:40]
            free = INTEREST_FREE.search(rest_of_line)
            interest = WITH_INTEREST.search(rest_of_line)
            if interest and (not free or interest.start() < free.start()):
                continue
            # "sem juros" pode estar em outra linha do mesmo trecho.
            if not free and (not INTEREST_FREE.search(folded) or WITH_INTEREST.search(folded)):
                continue
            if pattern is INSTALLMENTS:
                found.append((parse_amount(match["value"]) * count, count))
            else:
                found.append((parse_amount(match["total"]), count))
    if not found:
        return None
    return min(found, key=lambda item: (item[0], -item[1]))


def _find_prices(folded: str, product_name: str) -> tuple[Decimal | None, Decimal | None]:
    """(preço no Pix, preço sem método informado)."""
    # Parcelas e totais parcelados já foram tratados; apagá-los evita lê-los como preço cheio.
    masked = folded
    for pattern in (TOTAL_IN_INSTALLMENTS, INSTALLMENTS):
        masked = pattern.sub(lambda m: "¤" * (m.end() - m.start()), masked)

    found = list(PRICE.finditer(masked))
    explicit = [m for m in found if m["a"]]
    # "RTX 4060 no Pix por R$ 1.899": o número do modelo não é preço.
    found = explicit or [m for m in found if m["b"] not in normalize(product_name).split()]
    pix: list[Decimal] = []
    other: list[Decimal] = []
    for index, match in enumerate(found):
        previous_end = found[index - 1].end() if index else 0
        next_start = found[index + 1].start() if index + 1 < len(found) else len(masked)
        before = masked[previous_end : match.start()]
        after = masked[match.end() : next_start]
        same_line = before.rsplit("\n", 1)[-1]

        if NOT_PRICE_BEFORE.search(same_line) or NOT_PRICE_AFTER.match(after):
            continue
        is_last = index + 1 == len(found)
        if OLD_PRICE_BEFORE.search(same_line) and not is_last:
            continue
        amount = parse_amount(match["a"] or match["b"])
        if amount <= 0:
            continue
        if PIX_BEFORE.search(before) or PIX_AFTER.match(after):
            pix.append(amount)
        else:
            other.append(amount)
    return min(pix, default=None), min(other, default=None)


def extract(product_name: str, text: str) -> ExtractedOffer | None:
    """Extrai a oferta do produto, ou None se for outro produto ou não houver preço."""
    segment = _segment(product_name, text)
    if segment is None:
        return None
    title, body = segment
    name_source = title if matches(product_name, title) else body
    if _is_other_product(product_name, name_source):
        return None

    folded = fold(strip_urls(body))
    installments = _find_installments(folded)
    price_pix, price_other = _find_prices(folded, product_name)
    total, count = installments or (None, None)
    if price_other in (price_pix, total):
        price_other = None
    if not (price_pix or price_other or total):
        return None

    urls = [u for u in find_urls(body) if not is_telegram_url(u)]
    if not urls:
        # Um único link no post inteiro só pode ser o da oferta.
        everywhere = {u for u in find_urls(text) if not is_telegram_url(u)}
        urls = list(everywhere) if len(everywhere) == 1 else []
    store_url = urls[0] if urls else None

    return ExtractedOffer(
        title=_clean_title(title) or product_name,
        description=clean_description(body),
        extracted_by="regex",
        store=find_store(body, store_url),
        store_url=store_url,
        coupon=find_coupon(body),
        price_pix=price_pix,
        installment_total=total,
        installments=count,
        price_other=price_other,
    )
