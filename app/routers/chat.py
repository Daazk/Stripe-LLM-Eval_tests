"""Чат-ассистент магазина. Только для вошедших пользователей."""

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from langsmith import Client
from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, get_db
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


# --- Один ход диалога: подготовка -> вызов модели -> запись --------------------------------------
#
# "Ход" это один вопрос пользователя и всё, что на него сделал ассистент (несколько вызовов модели и
# инструментов), включая финальный ответ. Ход состоит из трёх этапов:
#   1. _prepare_turn: короткая транзакция, читаем историю и закрываем транзакцию;
#   2. run_turn: вызовы модели (секунды). Соединение с БД и блокировка в это время НЕ держатся;
#   3. _save_turn: снова короткая транзакция, записываем результат.

# Диалоги, по которым сейчас идёт ход (в этом процессе). Второе сообщение в тот же диалог, пока
# первое не закончилось, отклоняется сразу, а не ждёт блокировку в БД.
_busy: set[int] = set()
_busy_lock = threading.Lock()


def _acquire(conversation_id: int | None) -> None:
    if conversation_id is None:
        return
    with _busy_lock:
        if conversation_id in _busy:
            raise HTTPException(429, "Предыдущее сообщение ещё обрабатывается, подождите ответа")
        _busy.add(conversation_id)


def _release(conversation_id: int | None) -> None:
    if conversation_id is not None:
        with _busy_lock:
            _busy.discard(conversation_id)


@dataclass
class _Turn:
    conversation_id: int
    created: bool  # диалог создан этим ходом (при ошибке его нужно убрать)
    history: list[dict]
    stored_count: int  # сколько записей было в диалоге на момент чтения


def _prepare_turn(db: Session, user_id: int, data: ChatIn) -> _Turn:
    """Проверки и чтение истории. В конце транзакция закрывается: пока модель думает, соединение свободно."""
    if not chat_limiter.hit(f"user:{user_id}"):
        raise HTTPException(429, "Слишком много сообщений, попробуйте позже")

    if data.conversation_id is None:
        conversation = Conversation(user_id=user_id)
        db.add(conversation)
        db.flush()  # получить id
        created, rows = True, []
    else:
        # Фильтр по user_id: чужой диалог недоступен (404, а не 403)
        conversation = db.scalar(select(Conversation).where(Conversation.id == data.conversation_id, Conversation.user_id == user_id))
        if not conversation:
            raise HTTPException(404, "Диалог не найден")
        created = False
        rows = db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id)).all()
        if len(rows) >= settings.chat_max_messages:
            raise HTTPException(409, "Диалог слишком длинный, начните новый")

    turn = _Turn(conversation.id, created, [{"role": r.role, "content": r.content} for r in rows], len(rows))
    db.commit()
    return turn


def _save_turn(db: Session, turn: _Turn, result) -> None:
    """Запись результата хода одной транзакцией. Диалог блокируется только на время записи."""
    conversation = db.scalar(select(Conversation).where(Conversation.id == turn.conversation_id).with_for_update())
    if conversation is None:
        raise HTTPException(404, "Диалог не найден")
    # Пока шёл вызов модели, в диалог мог записать другой процесс. Тогда наша история устарела,
    # и записывать ход поверх неё нельзя: порядок сообщений нарушился бы.
    current = db.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.conversation_id == turn.conversation_id))
    if current != turn.stored_count:
        raise HTTPException(429, "Диалог изменился параллельным запросом, повторите сообщение")

    # В БД пишем только после успешного хода целиком: не останется tool_use без tool_result,
    # который сломал бы следующий запрос к модели.
    rows = [ChatMessage(conversation_id=turn.conversation_id, role=m["role"], content=m["content"]) for m in result.new_messages]
    if result.run_id:
        rows[-1].run_id = result.run_id  # последняя запись хода это финальный ответ ассистента
    db.add_all(rows)
    db.commit()


def _discard_new_conversation(db: Session, conversation_id: int) -> None:
    """Ход нового диалога не удался: убираем пустой диалог, чтобы ничего не оставалось в БД."""
    try:
        db.rollback()
        db.execute(delete(Conversation).where(Conversation.id == conversation_id))
        db.commit()
    except Exception:
        log.exception("Не удалось удалить пустой диалог %s", conversation_id)


def _run_and_save(db: Session, user_id: int, turn: _Turn, message: str, on_event: Callable[[dict], None] | None) -> ChatOut:
    try:
        with llm_http_errors():
            result = run_turn(
                ctx=ToolContext(db=db, user_id=user_id),
                history=turn.history,
                message=message,
                on_event=on_event,
                langsmith_extra={
                    # thread_id: LangSmith сам склеивает трейсы одного диалога во вкладке Threads.
                    # Только id, без email и имён.
                    "metadata": {
                        "thread_id": str(turn.conversation_id),
                        "user_id": user_id,
                        "prompt_version": PROMPT_VERSION,
                        "model": settings.llm_model,
                    }
                },
            )
        _save_turn(db, turn, result)
    except BaseException:
        if turn.created:
            _discard_new_conversation(db, turn.conversation_id)
        raise
    return ChatOut(conversation_id=turn.conversation_id, reply=result.reply, actions=result.actions, run_id=result.run_id)


@router.post("", response_model=ChatOut)
def chat(data: ChatIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Ответ целиком одним JSON (удобно для Swagger и скриптов). Браузер использует /stream."""
    user_id = user.id
    _acquire(data.conversation_id)
    try:
        turn = _prepare_turn(db, user_id, data)
        return _run_and_save(db, user_id, turn, data.message, on_event=None)
    finally:
        _release(data.conversation_id)


# Задачи стриминга держим ссылкой, иначе сборщик мусора мог бы оборвать их посреди хода
_stream_tasks: set[asyncio.Task] = set()


@router.post("/stream")
async def chat_stream(data: ChatIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """То же, что POST /api/chat, но ответ приходит по частям (NDJSON: одна строка = одно событие).

    События: text (кусок ответа), reset (стереть показанное: это было вступление к инструменту),
    status (запущен инструмент), done (итог: как ответ POST /api/chat), error (status и detail).
    Ошибки до начала хода (401, 404, 409, 429) приходят обычным HTTP-статусом, как у /api/chat.
    """
    user_id = user.id

    # Захват диалога и всё до создания задачи хода лежат в одном try: если браузер оборвёт соединение на
    # любом await (корутину отменят), блокировка снимается. Иначе диалог остался бы «занятым» до перезапуска.
    # После создания задачи освобождает блокировку она сама (finally в work).
    _acquire(data.conversation_id)
    try:
        turn = await run_in_threadpool(_prepare_turn, db, user_id, data)
        # Сессия запроса больше не нужна: не держим соединение с БД, пока идёт стрим
        await run_in_threadpool(db.close)

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def emit(event: dict | None) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event)

        def work() -> None:
            try:
                with SessionLocal() as work_db:  # своя сессия: сессия запроса к этому моменту закрыта
                    out = _run_and_save(work_db, user_id, turn, data.message, on_event=emit)
                emit({"type": "done", **out.model_dump(mode="json")})
            except HTTPException as e:
                emit({"type": "error", "status": e.status_code, "detail": e.detail})
            except Exception:
                log.exception("chat stream failed")
                emit({"type": "error", "status": 500, "detail": "Внутренняя ошибка сервера"})
            finally:
                _release(data.conversation_id)
                emit(None)  # конец потока

        # Задача создаётся сразу, а не при первом чтении ответа: даже если браузер закроет соединение,
        # ход дойдёт до конца, запишется в историю и освободит диалог.
        task = asyncio.create_task(run_in_threadpool(work))
        _stream_tasks.add(task)
        task.add_done_callback(_stream_tasks.discard)
    except BaseException:
        _release(data.conversation_id)
        raise

    async def events():
        while (event := await queue.get()) is not None:
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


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
