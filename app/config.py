from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    """Só o necessário para o banco, para as migrações não exigirem os demais segredos."""

    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def _use_psycopg(cls, value: SecretStr) -> SecretStr:
        """O Supabase fornece `postgresql://`; o SQLAlchemy precisa do driver explícito."""
        url = value.get_secret_value()
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                url = "postgresql+psycopg://" + url.removeprefix(prefix)
        return SecretStr(url)


class Settings(DatabaseSettings):
    telegram_bot_token: SecretStr
    owner_telegram_id: int

    telegram_api_id: int
    telegram_api_hash: SecretStr
    telegram_session: SecretStr | None = None

    webhook_secret: SecretStr = Field(min_length=16)
    cron_secret: SecretStr = Field(min_length=16)

    # O Render define RENDER_EXTERNAL_URL sozinho. Sem nenhuma das duas, o bot usa polling.
    public_url: str | None = None
    render_external_url: str | None = None

    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"

    @property
    def base_url(self) -> str | None:
        url = self.public_url or self.render_external_url
        return url.rstrip("/") if url else None


@lru_cache
def get_settings() -> Settings:
    return Settings()
