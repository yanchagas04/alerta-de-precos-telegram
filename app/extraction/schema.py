from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


@dataclass(frozen=True)
class Post:
    """Mensagem de um grupo, já com os links ocultos escritos no texto."""

    message_id: int
    text: str
    posted_at: datetime
    link: str | None = None


class PaymentMethod(StrEnum):
    PIX = "pix"
    INSTALLMENTS = "installments"
    OTHER = "other"


@dataclass(frozen=True)
class ExtractedOffer:
    title: str
    description: str
    extracted_by: str
    store: str | None = None
    store_url: str | None = None
    coupon: str | None = None
    price_pix: Decimal | None = None
    installment_total: Decimal | None = None
    installments: int | None = None
    price_other: Decimal | None = None

    @property
    def reference_price(self) -> Decimal | None:
        prices = [p for p in (self.price_pix, self.installment_total, self.price_other) if p]
        return min(prices, default=None)
