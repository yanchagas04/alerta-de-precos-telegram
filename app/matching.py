"""Filtro local por nome: decide quais posts valem uma extração (e uma chamada de IA)."""

import re
import unicodedata
from functools import lru_cache

URL = re.compile(r"(?:https?://|www\.)[^\s)\]>]+", re.IGNORECASE)


def fold(text: str) -> str:
    """Minúsculas e sem acentos, preservando pontuação e quebras de linha."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def strip_urls(text: str) -> str:
    return URL.sub(" ", text)


def normalize(text: str) -> str:
    """Forma canônica para comparar nomes: `Galaxy S24+ 256 GB` -> `galaxy s24 plus 256 gb`."""
    text = fold(strip_urls(text))
    text = re.sub(r"(?<=[a-z0-9])\+(?!\w)", " plus", text)
    text = re.sub(r"(?<=\d)[.,](?=\d)", ".", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)|[^a-z0-9.\s]|_", " ", text)
    return " ".join(text.split())


@lru_cache(maxsize=512)
def token_pattern(token: str) -> re.Pattern[str]:
    """Casa o token inteiro, aceitando espaço entre letras e números (`256gb` = `256 gb`).

    Uma letra pode encostar em um número (`RTX4060` contém `4060`), mas `15` não casa com
    `150` nem com `15.6`, e `pro` não casa com `produto`.
    """
    parts = re.findall(r"[a-z]+|[0-9]+(?:\.[0-9]+)*", token)
    body = r"\s?".join(re.escape(part) for part in parts)
    if len(token) == 1:
        return re.compile(rf"(?<![a-z0-9.]){body}(?![a-z0-9.])")
    start = r"(?<![a-z])" if token[0].isalpha() else r"(?<!\d)(?<!\d\.)"
    end = r"(?![a-z])" if token[-1].isalpha() else r"(?!\.?\d)"
    return re.compile(start + body + end)


def matches(product_name: str, text: str) -> bool:
    """Todas as palavras do produto aparecem no texto, em qualquer ordem."""
    tokens = normalize(product_name).split()
    normalized = normalize(text)
    return bool(tokens) and all(token_pattern(t).search(normalized) for t in tokens)


def find_block(product_name: str, text: str) -> int | None:
    """Índice da linha onde o produto aparece.

    Procura primeiro em uma única linha; depois em um parágrafo, para nomes quebrados em
    várias linhas. Palavras espalhadas por parágrafos diferentes não contam.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if matches(product_name, line):
            return index

    start = 0
    for index in range(len(lines) + 1):
        if index == len(lines) or not lines[index].strip():
            if matches(product_name, "\n".join(lines[start:index])):
                return start
            start = index + 1
    return None
