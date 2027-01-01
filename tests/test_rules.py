from decimal import Decimal as D

import pytest

from app.extraction.rules import extract, parse_amount
from app.matching import find_block, matches


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("iPhone 15 128GB", "Apple iPhone 15 (128 GB) – Preto", True),
        ("iphone 15", "iPhone 150", False),
        ("notebook 15", "Notebook 15.6 polegadas", False),
        ("rtx 4060", "Placa de vídeo RTX4060 8GB", True),
        ("rtx4060", "Placa de vídeo RTX 4060 8GB", True),
        ("cafeteira elétrica", "CAFETEIRA ELETRICA Mondial", True),
        ("galaxy s24+", "Samsung Galaxy S24 Plus", True),
        ("air fryer", "Ar condicionado", False),
        ("monitor pro", "Monitor produto novo", False),
        ("moto g", "Celular moto 5G", False),
        ("iphone 15", "Oferta https://loja.com/iphone-15", False),
        ("monitor 1500", "monitor por R$ 1.500", False),
    ],
)
def test_matches(name, text, expected):
    assert matches(name, text) is expected


def test_words_spread_over_paragraphs_do_not_match():
    assert find_block("fone jbl", "Fone Sony\nR$ 100\n\nCaixa JBL\nR$ 200") is None
    assert find_block("fone jbl", "Fone Bluetooth\nJBL Tune 510\nR$ 200") == 0


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("3.899,90", "3899.90"),
        ("3899,9", "3899.90"),
        ("3.899", "3899"),
        ("3899.90", "3899.90"),
        ("1.234.567,00", "1234567"),
        ("49", "49"),
    ],
)
def test_parse_amount(raw, value):
    assert parse_amount(raw) == D(value)


def prices(name, text):
    o = extract(name, text)
    return o and (o.price_pix, o.installment_total, o.installments, o.price_other)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "iPhone 15\nR$ 3.899,00 no Pix\nou 10x de R$ 429,90 sem juros",
            (D("3899"), D("4299"), 10, None),
        ),
        ("iPhone 15\n\nDe R$ 5.000 por R$ 3.899 à vista no PIX", (D("3899"), None, None, None)),
        ("iPhone 15\n❌ De: R$ 5.000\n✅ Por: R$ 3.899", (None, None, None, D("3899"))),
        (
            "iPhone 15\nno Pix: R$ 3.899\nR$ 4.299 em até 10x sem juros",
            (D("3899"), D("4299"), 10, None),
        ),
        ("iPhone 15\nR$ 4.299 no cartão ou no pix R$ 3.899", (D("3899"), None, None, D("4299"))),
        ("iPhone 15\nR$ 3.899\nCupom de R$ 100 OFF: VEM100", (None, None, None, D("3899"))),
        ("iPhone 15\n12x de R$ 400 com juros\nR$ 3.899 no pix", (D("3899"), None, None, None)),
        ("iPhone 15 por 3899 no pix", (D("3899"), None, None, None)),
        ("🔥 R$ 3.899 no pix\niPhone 15\nhttps://amzn.to/x", (D("3899"), None, None, None)),
        ("iPhone 15 no pix por R$ 3.899", (D("3899"), None, None, None)),
        ("iPhone 15 no pix", None),
        ("iPhone 15 esgotou!", None),
        ("Capinha iPhone 15\nR$ 29,90", None),
        ("iPhone 15 Pro Max\nR$ 7.000", None),
        ("Película compatível com iPhone 15 R$ 10", None),
        ("iPhone 15\nR$ 3.000,00 em 1x no pix", (D("3000"), None, None, None)),
    ],
)
def test_extract_prices(text, expected):
    assert prices("iphone 15", text) == expected


def test_variant_is_kept_when_requested():
    assert prices("iphone 15 pro", "iPhone 15 Pro\nR$ 6.000 no pix")[0] == D("6000")


def test_lists_keep_products_apart():
    one_line = (
        "Echo Dot R$ 299 https://amzn.to/a\niPhone 15 - R$ 3.899 https://amzn.to/b\nTV LG R$ 2.000"
    )
    offer = extract("iphone 15", one_line)
    assert (offer.price_other, offer.store_url, offer.title) == (
        D("3899"),
        "https://amzn.to/b",
        "iPhone 15",
    )

    with_pix = "iPhone 15 R$ 3.899 no pix\nTV LG R$ 2.000 no pix"
    assert extract("iphone 15", with_pix).price_pix == D("3899")

    blocks = (
        "iPhone 15\n\nR$ 3.899 no pix\n\nhttps://amzn.to/b\n\n"
        "TV LG 50 polegadas\n\nR$ 2.000 no pix\n\nhttps://amzn.to/c"
    )
    offer = extract("iphone 15", blocks)
    assert (offer.price_pix, offer.store_url) == (D("3899"), "https://amzn.to/b")
    assert extract("tv lg", blocks).price_pix == D("2000")


def test_store_coupon_and_description():
    offer = extract(
        "iphone 15",
        "🔥 iPhone 15 128GB\nR$ 3.899 no pix\nCupom: APPLE10\nCorre!\nComprar (https://www.kabum.com.br/p/1)"
        "\nhttps://t.me/grupo",
    )
    assert offer.store == "KaBuM!"
    assert offer.store_url == "https://www.kabum.com.br/p/1"
    assert offer.coupon == "APPLE10"
    assert offer.title == "iPhone 15 128GB"
    assert "http" not in offer.description
    assert offer.reference_price == D("3899")


@pytest.mark.parametrize(
    ("line", "coupon"),
    [
        ("Cupom R$ 30 OFF: ECHO30", "ECHO30"),
        ("Use o cupom `CASA20`", "CASA20"),
        ("Cupom 10% OFF: dez10", "dez10"),
        ("Cupom disponível na página", None),
        ("Cupom de R$ 30", None),
    ],
)
def test_coupon(line, coupon):
    assert extract("echo dot", f"Echo Dot\nR$ 284\n{line}").coupon == coupon


def test_title_drops_prices():
    title = extract("iphone 15", "iPhone 15 128GB - 12x R$ 375,00 sem juros").title
    assert title == "iPhone 15 128GB"
