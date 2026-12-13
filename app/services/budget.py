"""Дневной бюджет LLM: потолок расходов на пользователя и на весь магазин.

Зачем: лимит «сообщений в час» не ограничивает деньги. Один ход может стоить в десятки раз больше другого
(длинная история, много вызовов инструментов), а регистрация открыта, так что аккаунтов можно наделать много.
Поэтому считаем расход и останавливаем чат, когда исчерпан дневной бюджет.

Единица учёта: «условный токен» ~ один входной токен без кеша. Остальное пересчитывается по соотношению
цен Anthropic: запись в кеш дороже входа, чтение из кеша заметно дешевле, выходной токен дороже входного.
Это оценка, а не счёт: точные суммы смотрите в LangSmith и консоли Anthropic.

Расход хранится в БД (таблица llm_usage), поэтому переживает перезапуск и общий для всех процессов.
Проверка идёт ДО хода, поэтому ход, начатый при остатке бюджета, может его слегка превысить.
"""

import logging
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models import LlmUsage

log = logging.getLogger("uvicorn.error")

# Веса относительно входного токена без кеша
W_INPUT, W_CACHE_WRITE, W_CACHE_READ, W_OUTPUT = 1.0, 1.25, 0.1, 5.0


class BudgetExceeded(Exception):
    def __init__(self, scope: Literal["user", "global"]):
        super().__init__(scope)
        self.scope = scope


def units(usage) -> float:
    """Условные токены одного ответа модели (usage из ответа Anthropic API)."""
    return (
        (usage.input_tokens or 0) * W_INPUT
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * W_CACHE_WRITE
        + (getattr(usage, "cache_read_input_tokens", 0) or 0) * W_CACHE_READ
        + (usage.output_tokens or 0) * W_OUTPUT
    )


async def check_budget(db: AsyncSession, user_id: int) -> None:
    """Бросает BudgetExceeded, если дневной бюджет (пользователя или магазина) исчерпан."""
    today = func.current_date()
    total = await db.scalar(select(func.coalesce(func.sum(LlmUsage.units), 0)).where(LlmUsage.day == today))
    if total >= settings.chat_global_daily_units:
        log.error("Дневной бюджет магазина исчерпан: %s из %s", total, settings.chat_global_daily_units)
        raise BudgetExceeded("global")
    mine = await db.scalar(select(func.coalesce(func.sum(LlmUsage.units), 0)).where(LlmUsage.day == today, LlmUsage.user_id == user_id))
    if mine >= settings.chat_user_daily_units:
        raise BudgetExceeded("user")


async def record_usage(user_id: int, spent: float) -> None:
    """Прибавляет расход хода к сегодняшней строке пользователя. Вызывается и после неудачных ходов:
    деньги за вызовы модели потрачены, даже если ответ не получился. Сбой учёта не должен ломать чат."""
    if spent <= 0:
        return
    try:
        async with AsyncSessionLocal() as db:
            stmt = insert(LlmUsage).values(user_id=user_id, day=func.current_date(), units=round(spent), turns=1)
            await db.execute(stmt.on_conflict_do_update(
                index_elements=[LlmUsage.day, LlmUsage.user_id],
                set_={"units": LlmUsage.units + stmt.excluded.units, "turns": LlmUsage.turns + 1},
            ))
            await db.commit()
    except Exception:
        log.exception("Не удалось записать расход LLM (user_id=%s, units=%s)", user_id, spent)
