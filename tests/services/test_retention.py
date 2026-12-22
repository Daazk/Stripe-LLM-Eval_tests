"""Очистка: старые диалоги, просроченные сессии, старый учёт расхода."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from app.core.database import SessionLocal
from app.models import ChatMessage, Conversation, LlmUsage, UserSession
from app.services import retention
from tests.fakes.auth import make_user


def old(days):
    return datetime.now(timezone.utc) - timedelta(days=days)


def test_conversations_deleted_by_last_message_not_creation_date():
    uid, _ = make_user()
    with SessionLocal() as db:
        stale = Conversation(user_id=uid, created_at=old(40))
        active = Conversation(user_id=uid, created_at=old(40))  # создан давно, но писали вчера
        fresh = Conversation(user_id=uid)
        empty_old = Conversation(user_id=uid, created_at=old(40))
        db.add_all([stale, active, fresh, empty_old])
        db.flush()
        db.add_all([ChatMessage(conversation_id=stale.id, role="user", content="a", created_at=old(35)),
                    ChatMessage(conversation_id=active.id, role="user", content="b", created_at=old(1))])
        db.commit()
        ids = {"stale": stale.id, "active": active.id, "fresh": fresh.id, "empty_old": empty_old.id}
        assert retention.purge_old_conversations(db, 30) == 2
        db.commit()
        left = set(db.scalars(select(Conversation.id)))
        assert left == {ids["active"], ids["fresh"]}
        assert db.scalar(select(ChatMessage.id).where(ChatMessage.conversation_id == ids["stale"])) is None  # каскадом


def test_expired_sessions_deleted_valid_kept():
    uid, _ = make_user()
    with SessionLocal() as db:
        db.add(UserSession(user_id=uid, token_hash="e" * 64, expires_at=old(1)))
        db.commit()
        assert retention.purge_expired_sessions(db) == 1
        db.commit()
        assert len(db.scalars(select(UserSession)).all()) == 1  # живая сессия из make_user


def test_old_usage_rows_deleted():
    uid, _ = make_user()
    with SessionLocal() as db:
        db.execute(text("INSERT INTO llm_usage (day, user_id, units, turns) VALUES (current_date - 100, :u, 5, 1), (current_date, :u, 5, 1)"), {"u": uid})
        db.commit()
        assert retention.purge_old_usage(db) == 1
        db.commit()
        assert len(db.scalars(select(LlmUsage)).all()) == 1


def test_run_cleanup_reports_counts():
    stats = retention.run_cleanup()
    assert set(stats) == {"conversations", "sessions", "usage"}
