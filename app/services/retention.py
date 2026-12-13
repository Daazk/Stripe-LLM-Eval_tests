"""Очистка устаревших данных: старые диалоги чата и просроченные сессии.

Запускается фоном при старте приложения (см. app/main.py) и вручную:
    docker compose exec api python -m app.services.retention
Удаление идемпотентно, поэтому несколько процессов, делающих его одновременно, не мешают друг другу.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models import ChatMessage, Conversation, LlmUsage, UserSession

log = logging.getLogger("uvicorn.error")


def purge_old_conversations(db: Session, days: int) -> int:
    """Удаляет диалоги, в которых не было новых сообщений `days` дней.

    Сообщения удаляются каскадом (ON DELETE CASCADE). Диалог без единого сообщения
    считается по дате создания.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    has_recent = exists(select(1).where(ChatMessage.conversation_id == Conversation.id, ChatMessage.created_at >= cutoff))
    result = db.execute(delete(Conversation).where(Conversation.created_at < cutoff, ~has_recent))
    return result.rowcount


def purge_expired_sessions(db: Session) -> int:
    """Просроченные сессии входа бесполезны (get_current_user их и так не принимает), но копятся в таблице."""
    result = db.execute(delete(UserSession).where(UserSession.expires_at < datetime.now(timezone.utc)))
    return result.rowcount


def purge_old_usage(db: Session, days: int = 90) -> int:
    """Дневной расход LLM нужен только для текущих бюджетов; за последние три месяца оставляем для разбора трат."""
    return db.execute(delete(LlmUsage).where(LlmUsage.day < func.current_date() - days)).rowcount


def run_cleanup() -> dict[str, int]:
    with SessionLocal() as db:
        stats = {
            "conversations": purge_old_conversations(db, settings.chat_retention_days),
            "sessions": purge_expired_sessions(db),
            "usage": purge_old_usage(db),
        }
        db.commit()
    log.info("cleanup: удалено диалогов=%s, сессий=%s, строк расхода=%s", stats["conversations"], stats["sessions"], stats["usage"])
    return stats


if __name__ == "__main__":
    print(run_cleanup())
