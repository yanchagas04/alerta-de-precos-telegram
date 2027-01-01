from datetime import UTC, datetime
from decimal import Decimal as D

import pytest
from google import genai
from google.genai import _transformers

from app.extraction.gemini import Extractor, GeminiOffer, InvalidExtraction, to_offer
from app.extraction.schema import Post

TEXT = "iPhone 15\nR$ 3.899 no pix ou 10x de R$ 429,90 sem juros\nhttps://amzn.to/b"


def answer(**changes):
    data = dict(
        is_target_product=True, title="iPhone 15", store="Amazon", store_url="https://amzn.to/b",
        coupon=None, price_pix=3899.0, price_other=None, installments=10,
        installment_value=429.9, installment_total=None,
    )  # fmt: skip
    return GeminiOffer(**data | changes)


def post():
    return Post(message_id=1, text=TEXT, posted_at=datetime.now(UTC))


def test_schema_is_accepted_by_the_sdk():
    schema = _transformers.t_schema(genai.Client(api_key="x")._api_client, GeminiOffer)
    assert schema.properties["price_pix"].nullable


def test_valid_answer():
    offer = to_offer(answer(), TEXT)
    assert (offer.price_pix, offer.installment_total, offer.installments) == (
        D("3899"),
        D("4299"),
        10,
    )
    assert offer.store == "Amazon"


def test_invented_data_is_rejected():
    with pytest.raises(InvalidExtraction):
        to_offer(answer(price_pix=1999.0), TEXT)
    assert to_offer(answer(store_url="https://golpe.com"), TEXT).store_url is None


@pytest.mark.parametrize("failure", [TimeoutError(), answer(price_pix=1.0), None])
async def test_falls_back_to_rules(monkeypatch, failure):
    extractor = Extractor("chave", "modelo")

    async def ask(*_):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(extractor, "_ask", ask)
    offer = await extractor.extract("iphone 15", post())
    assert (offer.extracted_by, offer.price_pix) == ("regex", D("3899"))


async def test_gemini_can_rule_out_the_product(monkeypatch):
    extractor = Extractor("chave", "modelo")

    async def ask(*_):
        return answer(is_target_product=False)

    monkeypatch.setattr(extractor, "_ask", ask)
    assert await extractor.extract("iphone 15", post()) is None


async def test_without_key_uses_rules():
    assert (await Extractor(None, "modelo").extract("iphone 15", post())).extracted_by == "regex"
