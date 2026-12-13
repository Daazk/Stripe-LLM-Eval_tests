"""Чат-ассистент магазина. Только для вошедших пользователей."""

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from langsmith import Client
from sqlalchemy import delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_async_db
from app.core.deps import get_current_user_async
from app.core.ratelimit import SlidingWindowLimiter
from app.models import ChatMessage, Conversation, User
from app.routers.llm_errors import llm_http_errors
from app.schemas import ChatHistoryOut, ChatIn, ChatOut, FeedbackIn, HistoryMessage
from app.services.budget import BudgetExceeded, check_budget, record_usage
from app.services.chat import PROMPT_VERSION, run_turn
from app.services.chat_tools import ToolContext
from app.services.tracing import scrub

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
async def current_conversation(user: User = Depends(get_current_user_async), db: AsyncSession = Depends(get_async_db)):
    """Последний диалог пользователя: страница показывает его после перезагрузки."""
    # Старше срока хранения не отдаём, даже если плановая очистка ещё не успела их удалить
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.chat_retention_days)
    recent = exists(select(1).where(ChatMessage.conversation_id == Conversation.id, ChatMessage.created_at >= cutoff))
    conversation = await db.scalar(
        select(Conversation)
        .where(Conversation.user_id == user.id, recent)
        .order_by(Conversation.id.desc())
        .limit(1)
    )
    if not conversation:
        return ChatHistoryOut()
    rows = (await db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id))).all()
    full = len(rows) >= settings.chat_max_messages
    return ChatHistoryOut(conversation_id=conversation.id, messages=_visible_messages(rows), full=full)


# --- Один ход диалога: подготовка -> вызов модели -> запись --------------------------------------
#
# "Ход" это один вопрос пользователя и всё, что на него сделал ассистент (несколько вызовов модели и
# инструментов), включая финальный ответ. Ход состоит из трёх этапов:
#   1. _prepare_turn: короткая транзакция, читаем историю и закрываем транзакцию;
#   2. run_turn: вызовы модели (секунды). Соединение с БД и блокировка в это время НЕ держатся;
#   3. _save_turn: снова короткая транзакция, записываем результат.

# Пользователи, у которых сейчас идёт ход (в этом процессе). Одновременно у человека может идти только один ход:
# интерфейс и так отправляет сообщения по одному, а параллельные запросы это либо двойной клик, либо попытка
# занять много соединений и потратить деньги. Лишний запрос отклоняется сразу, не дожидаясь блокировки.
# Память процесса: при нескольких процессах от гонки в одном диалоге защищает проверка в _save_turn.
_active_users: set[int] = set()
_state_lock = threading.Lock()


def _acquire(user_id: int) -> None:
    with _state_lock:
        if user_id in _active_users:
            raise HTTPException(429, "Предыдущее сообщение ещё обрабатывается, подождите ответа")
        _active_users.add(user_id)


def _release(user_id: int) -> None:
    with _state_lock:
        _active_users.discard(user_id)


# Готовые ответы по request_id: повтор запроса отдаёт сохранённый результат. Хранится 10 минут, в памяти процесса.
_RECENT_TTL = 600
_RECENT_MAX = 2000
_recent: dict[tuple[int, object], tuple[float, str, ChatOut]] = {}


def _replay(user_id: int, data: ChatIn) -> ChatOut | None:
    """Готовый ответ на уже выполненный запрос с тем же request_id (или None)."""
    if data.request_id is None:
        return None
    with _state_lock:
        hit = _recent.get((user_id, data.request_id))
    if hit is None or hit[0] < time.monotonic():
        return None
    if hit[1] != data.message:
        raise HTTPException(422, "request_id уже использован для другого сообщения")
    return hit[2]


def _remember(user_id: int, data: ChatIn, out: ChatOut) -> None:
    if data.request_id is None:
        return
    now = time.monotonic()
    with _state_lock:
        for key in [k for k, v in _recent.items() if v[0] < now]:
            del _recent[key]
        while len(_recent) >= _RECENT_MAX:  # самый старый уходит первым (словарь хранит порядок вставки)
            del _recent[next(iter(_recent))]
        _recent[(user_id, data.request_id)] = (now + _RECENT_TTL, data.message, out)


@dataclass
class _Turn:
    conversation_id: int
    created: bool  # диалог создан этим ходом (при ошибке его нужно убрать)
    history: list[dict]
    stored_count: int  # сколько записей было в диалоге на момент чтения


async def _prepare_turn(db: AsyncSession, user_id: int, data: ChatIn) -> _Turn:
    """Проверки и чтение истории. В конце транзакция закрывается: пока модель думает, соединение свободно."""
    if not settings.chat_enabled:
        raise HTTPException(503, "Ассистент временно отключён")
    try:
        await check_budget(db, user_id)
    except BudgetExceeded as e:
        if e.scope == "global":
            raise HTTPException(503, "Ассистент временно недоступен, попробуйте позже")
        raise HTTPException(429, "Дневной лимит ассистента исчерпан, продолжите завтра")
    if not chat_limiter.hit(f"user:{user_id}"):
        raise HTTPException(429, "Слишком много сообщений, попробуйте позже")

    if data.conversation_id is None:
        conversation = Conversation(user_id=user_id)
        db.add(conversation)
        await db.flush()  # получить id
        created, rows = True, []
    else:
        # Фильтр по user_id: чужой диалог недоступен (404, а не 403)
        conversation = await db.scalar(select(Conversation).where(Conversation.id == data.conversation_id, Conversation.user_id == user_id))
        if not conversation:
            raise HTTPException(404, "Диалог не найден")
        created = False
        rows = (await db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conversation.id).order_by(ChatMessage.id))).all()
        if len(rows) >= settings.chat_max_messages:
            raise HTTPException(409, "Диалог слишком длинный, начните новый")

    turn = _Turn(conversation.id, created, [{"role": r.role, "content": r.content} for r in rows], len(rows))
    await db.commit()
    return turn


async def _save_turn(db: AsyncSession, turn: _Turn, result) -> None:
    """Запись результата хода одной транзакцией. Диалог блокируется только на время записи."""
    conversation = await db.scalar(select(Conversation).where(Conversation.id == turn.conversation_id).with_for_update())
    if conversation is None:
        raise HTTPException(404, "Диалог не найден")
    # Пока шёл вызов модели, в диалог мог записать другой процесс. Тогда наша история устарела,
    # и записывать ход поверх неё нельзя: порядок сообщений нарушился бы.
    current = await db.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.conversation_id == turn.conversation_id))
    if current != turn.stored_count:
        raise HTTPException(429, "Диалог изменился параллельным запросом, повторите сообщение")

    # В БД пишем только после успешного хода целиком: не останется tool_use без tool_result,
    # который сломал бы следующий запрос к модели.
    rows = [ChatMessage(conversation_id=turn.conversation_id, role=m["role"], content=m["content"]) for m in result.new_messages]
    if result.run_id:
        rows[-1].run_id = result.run_id  # последняя запись хода это финальный ответ ассистента
    db.add_all(rows)
    await db.commit()


async def _discard_new_conversation(db: AsyncSession, conversation_id: int) -> None:
    """Ход нового диалога не удался: убираем пустой диалог, чтобы ничего не оставалось в БД."""
    try:
        await db.rollback()
        await db.execute(delete(Conversation).where(Conversation.id == conversation_id))
        await db.commit()
    except Exception:
        log.exception("Не удалось удалить пустой диалог %s", conversation_id)


async def _run_and_save(db: AsyncSession, user_id: int, turn: _Turn, data: ChatIn, on_event: Callable[[dict], None] | None) -> ChatOut:
    ctx = ToolContext(db=db, user_id=user_id)
    try:
        with llm_http_errors():
            result = await run_turn(
                ctx=ctx,
                history=turn.history,
                message=data.message,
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
        await _save_turn(db, turn, result)
    except BaseException:
        if turn.created:
            await _discard_new_conversation(db, turn.conversation_id)
        raise
    finally:
        # Расход пишем всегда: вызовы модели оплачены, даже если ход закончился ошибкой
        await record_usage(user_id, ctx.units)
    out = ChatOut(conversation_id=turn.conversation_id, reply=result.reply, actions=result.actions, run_id=result.run_id)
    _remember(user_id, data, out)
    return out


# Задачи ходов держим ссылкой, иначе сборщик мусора мог бы оборвать их посреди хода
_turn_tasks: set[asyncio.Task] = set()


async def _start_turn(data: ChatIn, user_id: int, db: AsyncSession, queue: asyncio.Queue | None) -> asyncio.Task:
    """Проверки, чтение истории и запуск хода отдельной задачей. Ошибки до начала хода (429, 404, 409, 503)
    летят отсюда исключением. Дальше всё делает задача, которая сама освободит пользователя.

    Задача не привязана к запросу: если браузер закроет соединение, ход всё равно дойдёт до конца,
    запишется в историю и снимет блокировку. С queue события хода идут в стрим, без неё (None) просто результат."""
    # Захват пользователя и всё до создания задачи лежат в одном try: если соединение оборвётся на любом await
    # (корутину отменят), блокировка снимается. Иначе человек остался бы «занятым» до перезапуска.
    _acquire(user_id)
    try:
        turn = await _prepare_turn(db, user_id, data)
        # Сессия запроса больше не нужна: не держим соединение с БД, пока идёт ход
        await db.close()

        async def work() -> ChatOut:
            try:
                async with AsyncSessionLocal() as work_db:  # своя сессия: сессия запроса к этому моменту закрыта
                    out = await _run_and_save(work_db, user_id, turn, data, on_event=queue.put_nowait if queue else None)
                if queue:
                    queue.put_nowait({"type": "done", **out.model_dump(mode="json")})
                return out
            except HTTPException as e:
                if queue:
                    queue.put_nowait({"type": "error", "status": e.status_code, "detail": e.detail})
                raise
            except Exception:
                log.exception("chat turn failed")
                if queue:
                    queue.put_nowait({"type": "error", "status": 500, "detail": "Внутренняя ошибка сервера"})
                raise
            finally:
                _release(user_id)
                if queue:
                    queue.put_nowait(None)  # конец потока

        task = asyncio.create_task(work())
    except BaseException:
        _release(user_id)
        raise
    _turn_tasks.add(task)

    def _finished(t: asyncio.Task) -> None:
        _turn_tasks.discard(t)
        if not t.cancelled():
            t.exception()  # ошибка уже отдана клиенту (событием или ответом): без этого asyncio ругался бы в лог

    task.add_done_callback(_finished)
    return task


@router.post("", response_model=ChatOut)
async def chat(data: ChatIn, user: User = Depends(get_current_user_async), db: AsyncSession = Depends(get_async_db)):
    """Ответ целиком одним JSON (удобно для Swagger и скриптов). Браузер использует /stream."""
    user_id = user.id
    if (replay := _replay(user_id, data)) is not None:
        return replay
    task = await _start_turn(data, user_id, db, None)
    # shield: если клиент отключится, ожидание отменится, а сам ход (задача) продолжится
    return await asyncio.shield(task)


@router.post("/stream")
async def chat_stream(data: ChatIn, user: User = Depends(get_current_user_async), db: AsyncSession = Depends(get_async_db)):
    """То же, что POST /api/chat, но ответ приходит по частям (NDJSON: одна строка = одно событие).

    События: text (кусок ответа), reset (стереть показанное: это было вступление к инструменту),
    status (запущен инструмент), done (итог: как ответ POST /api/chat), error (status и detail).
    Ошибки до начала хода (401, 404, 409, 429) приходят обычным HTTP-статусом, как у /api/chat.
    """
    user_id = user.id

    if (replay := _replay(user_id, data)) is not None:
        async def replayed():
            yield json.dumps({"type": "done", **replay.model_dump(mode="json")}, ensure_ascii=False) + "\n"
        return StreamingResponse(replayed(), media_type="application/x-ndjson")

    queue: asyncio.Queue = asyncio.Queue()
    await _start_turn(data, user_id, db, queue)

    async def events():
        while (event := await queue.get()) is not None:
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


@router.post("/feedback", status_code=204)
async def feedback(data: FeedbackIn, user: User = Depends(get_current_user_async), db: AsyncSession = Depends(get_async_db)):
    """Оценка ответа 👍/👎: сохраняется в LangSmith как feedback к трейсу."""
    # Оценить можно только ответ из СВОЕГО диалога: иначе любой мог бы портить чужую статистику
    owned = await db.scalar(
        select(ChatMessage.id)
        .join(Conversation, Conversation.id == ChatMessage.conversation_id)
        .where(ChatMessage.run_id == data.run_id, Conversation.user_id == user.id)
    )
    if not owned:
        raise HTTPException(404, "Ответ не найден")

    global _langsmith
    try:
        _langsmith = _langsmith or Client()
        # Клиент LangSmith синхронный (сетевой вызов): уводим в поток, чтобы не блокировать event loop
        await asyncio.to_thread(
            _langsmith.create_feedback, data.run_id, "user_score",
            score=data.score, comment=scrub(data.comment) if data.comment else None,
        )
    except Exception as e:  # оценка вспомогательная: сбой LangSmith не должен ломать магазин
        log.error("LangSmith feedback: %s", e)
        raise HTTPException(502, "Не удалось сохранить оценку")
