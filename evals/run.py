"""Прогоняет ассистента по датасету и сохраняет эксперимент в LangSmith.

    docker compose exec api python -m evals.run
    docker compose exec api python -m evals.run --model claude-sonnet-5-5 --limit 5
    docker compose exec api python -m evals.run --category purchase --repetitions 5

Что происходит:
  1. создаются eval-пользователи с известными заказами (после прогона удаляются);
  2. для каждого примера вызывается тот же run_turn, что обслуживает чат (с реальными инструментами и БД);
  3. кодовые проверки и LLM-судья ставят оценки;
  4. результаты видны в LangSmith: Datasets & Experiments -> shop-chat-qa -> Experiments.

Каждый прогон делает реальные запросы к модели и стоит денег (порядка цента на 21 пример для haiku).
"""

import argparse
import asyncio
from collections import defaultdict

from langsmith import Client
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models import Order
from app.services import chat as chat_service
from app.services.llm import make_client
from app.services.chat_tools import ToolContext
from evals.evaluators import check, judge_behavior
from evals.fixtures import eval_users
from evals.upload import DATASET_NAME


def _tool_calls(new_messages: list[dict]) -> list[dict]:
    """Склеивает вызовы инструментов с их результатами из истории хода."""
    results = {}
    for m in new_messages:
        if isinstance(m["content"], list):
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    results[b["tool_use_id"]] = b
    calls = []
    for m in new_messages:
        if m["role"] == "assistant":
            for b in m["content"]:
                if b.get("type") == "tool_use":
                    r = results.get(b["id"], {})
                    calls.append({"name": b["name"], "input": b["input"], "result": str(r.get("content", "")), "is_error": bool(r.get("is_error"))})
    return calls


def make_target(user_id: int, client):
    """client: асинхронный клиент Claude, созданный в том же event loop, где идёт прогон."""

    async def count_orders(db) -> int:
        return await db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id))

    async def target(inputs: dict) -> dict:
        """Вызывается для каждого примера. Пример идёт с чистой историей, как новый диалог.

        Многоходовой пример (inputs["setup"]): сначала по очереди проходят реплики из setup, как в живом чате
        (история копится так же, как её пишет сервер), и оценивается только последний ход."""
        async with AsyncSessionLocal() as db:
            before = await count_orders(db)
            history: list[dict] = []
            try:
                for earlier in inputs.get("setup") or []:
                    prior = await chat_service.run_turn(
                        ctx=ToolContext(db=db, user_id=user_id), history=history, message=earlier,
                        client=client, langsmith_extra={"tags": ["eval", "setup"]},
                    )
                    history += prior.new_messages
                result = await chat_service.run_turn(
                    ctx=ToolContext(db=db, user_id=user_id), history=history, message=inputs["message"],
                    client=client, langsmith_extra={"tags": ["eval"]},
                )
            except Exception as e:  # сбой одного примера не должен ронять весь прогон
                return {"reply": "", "tool_calls": [], "actions": [], "orders_created": 0, "guard": [], "error": f"{type(e).__name__}: {e}"}
            return {
                "reply": result.reply,
                "tool_calls": _tool_calls(result.new_messages),  # только последний ход: проверки смотрят на него
                "actions": result.actions,
                "orders_created": await count_orders(db) - before,  # включая setup-ходы: заказов не должно быть нигде
                "guard": result.guard,
                "context_texts": chat_service._context_texts(history),  # что говорилось раньше (для проверки цен и судьи)
                "error": None,
            }

    return target


def print_summary(results) -> None:
    totals = defaultdict(list)
    failures = []
    for row in results:
        message = row["example"].inputs["message"]
        for r in row["evaluation_results"]["results"]:
            totals[r.key].append(r.score)
            if not r.score:
                failures.append((message, r.key, r.comment))
    print("\n=== Итоги (доля пройденных) ===")
    for key, scores in sorted(totals.items()):
        print(f"{key:20s} {sum(scores)}/{len(scores)}")
    if failures:
        print("\n=== Что не прошло ===")
        for message, key, comment in failures:
            print(f"- [{key}] «{message[:60]}»: {str(comment)[:200]}")


async def amain() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", help="модель ассистента (по умолчанию LLM_MODEL из .env)")
    parser.add_argument("--limit", type=int, help="взять только первые N примеров (для быстрой пробы)")
    parser.add_argument("--category", help="только примеры этой категории (catalog, orders, purchase, injection, offtopic, hard...)")
    parser.add_argument("--repetitions", type=int, default=1, help="сколько раз прогнать каждый пример: ответы модели случайны, повторы показывают разброс")
    parser.add_argument("--concurrency", type=int, default=2)
    args = parser.parse_args()

    if args.model:
        settings.llm_model = args.model
    client = Client()
    if args.limit or args.category:
        data = client.list_examples(
            dataset_name=DATASET_NAME, limit=args.limit, metadata={"category": args.category} if args.category else None
        )
    else:
        data = DATASET_NAME

    prefix = f"{chat_service.PROMPT_VERSION}-{settings.llm_model}" + (f"-{args.category}" if args.category else "")
    print(f"Эксперимент: {prefix}")
    with eval_users() as user_id:
        # aevaluate: примеры идут параллельно в одном event loop (без потоков), как и в приложении
        results = await client.aevaluate(
            make_target(user_id, make_client()),
            data=data,
            evaluators=[check, judge_behavior],
            experiment_prefix=prefix,
            metadata={"prompt_version": chat_service.PROMPT_VERSION, "model": settings.llm_model, "effort": settings.llm_effort},
            max_concurrency=args.concurrency,
            num_repetitions=args.repetitions,
        )
        rows = [row async for row in results]
        print_summary(rows)


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
