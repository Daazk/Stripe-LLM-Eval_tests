"""Чат-ассистент магазина. Только для вошедших пользователей."""

import logging

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from langsmith import Client
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.ratelimit import SlidingWindowLimiter
from app.models import ChatMessage, Conversation, User
from app.routers.llm_errors import llm_http_errors
from app.schemas import ChatHistoryOut, ChatIn, ChatOut, FeedbackIn, HistoryMessage
from app.services.chat import PROMPT_VERSION, run_turn
from app.services.chat_tools import ToolContext

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/chat", tags=["chat"])

# Каждое сообщение стоит денег (несколько вызовов модели): лимит на пользователя
chat_limiter = SlidingWindowLimiter(limit=settings.chat_requests_per_hour, window_seconds=3600)

_langsmith: Client | None = None


def _visible_messages(rows: list[ChatMessage]) -> list[HistoryMessage]:
    """Из полной истории (с thinking, tool_use, tool_result) оставляет то, что человек видел в окне чата:
    его реплики и финальные текстовые ответы ассистента."""
    out = []
    for row in rows:
        if row.role == "user" and isinstance(row.content, str):
            out.append(HistoryMessage(role="user", text=row.content))
        elif row.role == "assistant" and isinstance(row.content, list):
            if any(b.get("type") == "tool_use" for b in row.content):
                continue  # промежуточный шаг перед вызовом инструмента
            text = "".join(b.get("text", "") for b in row.content if b.get("type") == "text").strip()
            if text:
                out.append(HistoryMessage(role="assistant", text=text))
    return out


@router.get("/current", response_model=ChatHistoryOut)
def current_conversation(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Последний диалог пользователя: страница показывает его после перезагрузки."""
    # Старше срока хранения не отдаём, даже если плановая очистка ещё не успела их удалить
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.chat_retention_days)
    recent = exists(select(1).where(ChatMessage.conversation_id == Conversation.id, ChatMessage.created_at >= cutoff))
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.user_id == user.id, recent)
        .order_by(Conversation.id.desc())
        .limit(1)
    )
    if not conversation:
        return ChatHistoryOut()
    rows = db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id)).all()
    full = len(rows) >= settings.chat_max_messages
    return ChatHistoryOut(conversation_id=conversation.id, messages=_visible_messages(rows), full=full)


@router.post("", response_model=ChatOut)
def chat(data: ChatIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not chat_limiter.hit(f"user:{user.id}"):
        raise HTTPException(429, "Слишком много сообщений, попробуйте позже")

    if data.conversation_id is None:
        conversation = Conversation(user_id=user.id)
        db.add(conversation)
        db.flush()  # получить id; в БД попадёт только после commit в конце
    else:
        # Фильтр по user_id: чужой диалог недоступен (404, а не 403).
        # FOR UPDATE: два одновременных сообщения в один диалог выстроятся в очередь,
        # иначе история перемешалась бы.
        conversation = db.scalar(
            select(Conversation)
            .where(Conversation.id == data.conversation_id, Conversation.user_id == user.id)
            .with_for_update()
        )
        if not conversation:
            raise HTTPException(404, "Диалог не найден")

    rows = db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id)).all()
    if len(rows) >= settings.chat_max_messages:
        raise HTTPException(409, "Диалог слишком длинный, начните новый")
    history = [{"role": r.role, "content": r.content} for r in rows]

    with llm_http_errors():
        result = run_turn(
            ctx=ToolContext(db=db, user_id=user.id),
            history=history,
            message=data.message,
            langsmith_extra={
                # thread_id: LangSmith сам склеивает трейсы одного диалога во вкладке Threads.
                # Только id, без email и имён.
                "metadata": {
                    "thread_id": str(conversation.id),
                    "user_id": user.id,
                    "prompt_version": PROMPT_VERSION,
                    "model": settings.llm_model,
                }
            },
        )

    # В БД пишем только после успешного хода целиком: не останется tool_use без tool_result,
    # который сломал бы следующий запрос к модели.
    for message in result.new_messages:
        db.add(ChatMessage(conversation_id=conversation.id, role=message["role"], content=message["content"]))
    db.flush()
    if result.run_id:
        last = db.scalar(
            select(ChatMessage).where(ChatMessage.conversation_id == conversation.id, ChatMessage.role == "assistant").order_by(ChatMessage.id.desc()).limit(1)
        )
        last.run_id = result.run_id
    db.commit()

    return ChatOut(conversation_id=conversation.id, reply=result.reply, actions=result.actions, run_id=result.run_id)


@router.post("/feedback", status_code=204)
def feedback(data: FeedbackIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Оценка ответа 👍/👎: сохраняется в LangSmith как feedback к трейсу."""
    # Оценить можно только ответ из СВОЕГО диалога: иначе любой мог бы портить чужую статистику
    owned = db.scalar(
        select(ChatMessage.id)
        .join(Conversation, Conversation.id == ChatMessage.conversation_id)
        .where(ChatMessage.run_id == data.run_id, Conversation.user_id == user.id)
    )
    if not owned:
        raise HTTPException(404, "Ответ не найден")

    global _langsmith
    try:
        _langsmith = _langsmith or Client()
        _langsmith.create_feedback(data.run_id, "user_score", score=data.score, comment=data.comment)
    except Exception as e:  # оценка вспомогательная: сбой LangSmith не должен ломать магазин
        log.error("LangSmith feedback: %s", e)
        raise HTTPException(502, "Не удалось сохранить оценку")
