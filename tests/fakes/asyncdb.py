"""Асинхронная сессия БД для тестов async-кода (чат, инструменты). Свой движок на каждый вызов:
пул движка приложения привязан к event loop, а asyncio.run создаёт новый loop на каждый тест."""

import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings


def run_async(fn):
    """fn(db) -> корутина. Возвращает её результат."""
    async def go():
        engine = create_async_engine(settings.database_url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                return await fn(db)
        finally:
            await engine.dispose()

    return asyncio.run(go())
