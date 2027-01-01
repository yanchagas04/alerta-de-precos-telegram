from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

SessionFactory = async_sessionmaker[AsyncSession]


def create_engine(database_url: str) -> AsyncEngine:
    # O Render pode derrubar conexões longas; pre_ping e recycle evitam usar uma já morta.
    return create_async_engine(
        database_url, pool_size=3, max_overflow=2, pool_pre_ping=True, pool_recycle=300
    )


def create_session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False)
