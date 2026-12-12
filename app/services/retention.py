"""Очистка устаревших данных: старые диалоги чата и просроченные сессии.

Запускается фоном при старте приложения (см. app/main.py) и вручную:
    docker compose exec api python -m app.services.retention
Удаление идемпотентно, поэтому несколько процессов, делающих его одновременно, не мешают друг другу.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models import ChatMessage, Conversation, UserSession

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


def run_cleanup() -> dict[str, int]:
    with SessionLocal() as db:
        stats = {
            "conversations": purge_old_conversations(db, settings.chat_retention_days),
            "sessions": purge_expired_sessions(db),
        }
        db.commit()
    log.info("cleanup: удалено диалогов=%s, сессий=%s", stats["conversations"], stats["sessions"])
    return stats


if __name__ == "__main__":
    print(run_cleanup())
