"""Regras de negócio sobre preços. Funções puras, sem banco nem Telegram."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum

CENT = Decimal("0.01")


@dataclass(frozen=True)
class PricePoint:
    price: Decimal
    date: datetime


@dataclass(frozen=True)
class PriceStats:
    lowest: PricePoint
    highest: PricePoint
    latest: PricePoint
    average: Decimal


class Verdict(Enum):
    FIRST_RECORD = "Primeiro registro, ainda sem comparação"
    WORTH_IT = "Vale a pena"
    CONSIDER = "Melhor avaliar antes"
    AVOID = "Vá não, irmão"


def compute_stats(points: Sequence[PricePoint]) -> PriceStats | None:
    """Em empates de preço, vale a data mais recente."""
    if not points:
        return None
    return PriceStats(
        lowest=min(points, key=lambda p: (p.price, -p.date.timestamp())),
        highest=max(points, key=lambda p: (p.price, p.date)),
        latest=max(points, key=lambda p: p.date),
        average=(sum((p.price for p in points), Decimal(0)) / len(points)).quantize(CENT),
    )


def judge(price: Decimal, history: PriceStats | None) -> Verdict:
    """Compara com o histórico anterior à oferta. A ordem dos testes resolve os empates."""
    if history is None:
        return Verdict.FIRST_RECORD
    if price <= history.lowest.price:
        return Verdict.WORTH_IT
    if price >= history.highest.price:
        return Verdict.AVOID
    return Verdict.CONSIDER


def percent_diff(price: Decimal, base: Decimal) -> Decimal:
    return ((price - base) / base * 100).quantize(Decimal("0.1"))


def compute_savings(amount_paid: Decimal, history: PriceStats | None) -> Decimal | None:
    """Negativa quando se pagou acima da média; None sem histórico para comparar."""
    return None if history is None else history.average - amount_paid
