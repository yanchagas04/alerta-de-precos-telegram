FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /usr/local/bin/uv

WORKDIR /srv
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/srv/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app

RUN useradd --system app
USER app

# Um único worker: a sessão do Telegram não pode ser usada por dois processos.
# O `exec` faz o SIGTERM chegar ao uvicorn, que desconecta o leitor antes de sair.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
