"""Замер: сколько стоит каждый следующий ход одного длинного диалога (БД только читается, заказов не создаётся).

    docker compose run --rm --no-deps -e PYTHONPATH=/srv api python -m evals.measure_cost

Делает ~30 реальных вызовов модели (несколько центов). Результаты и выводы: docs/chat-cost.md.
"""
import asyncio, logging, re, time
from sqlalchemy import select
from app.core.database import AsyncSessionLocal
from app.models import User
from app.services import chat as chat_service
from app.services.chat_tools import ToolContext
from app.services.llm import make_client

LINES = []
class H(logging.Handler):
    def emit(self, r):
        m = re.search(r"chat step=(\d+) in=(\d+) out=(\d+) cache_read=(\d+) cache_write=(\d+)", r.getMessage())
        if m: LINES.append(tuple(map(int, m.groups())))
logging.getLogger("uvicorn.error").addHandler(H()); logging.getLogger("uvicorn.error").setLevel(logging.INFO)

QUESTIONS = ["Покажи футболки", "А какая из них самая дешёвая?", "Покажи кружки", "Сравни кружки по цене",
 "Что есть из электроники?", "Покажи клавиатуры", "Какая самая дорогая вещь из одежды?", "Покажи курсы",
 "А что-нибудь до 10 долларов?", "Покажи наушники", "Какие у вас сертификаты?", "Что посоветуешь программисту в подарок?",
 "Покажи рюкзаки", "А сумки для ноутбука?", "Что у вас из канцелярии?", "Спасибо, а что ещё есть для дома?"]

async def main():
    client = make_client()
    async with AsyncSessionLocal() as db:
        uid = await db.scalar(select(User.id).limit(1))
        history = []
        print("ход | записей в истории | шагов | вход(новый) | чтение кеша | запись кеша | выход | units | сек")
        for i, q in enumerate(QUESTIONS, 1):
            LINES.clear(); t = time.monotonic()
            ctx = ToolContext(db=db, user_id=uid)
            r = await chat_service.run_turn(ctx=ctx, history=history, message=q, client=client)
            dt = time.monotonic() - t
            n = len(history); history += r.new_messages
            inp = sum(l[1] for l in LINES); out = sum(l[2] for l in LINES); cr = sum(l[3] for l in LINES); cw = sum(l[4] for l in LINES)
            print(f"{i:2d} | {n:3d} | {len(LINES)} | {inp:6d} | {cr:6d} | {cw:6d} | {out:5d} | {round(ctx.units):6d} | {dt:.1f}")
if __name__ == "__main__":
    asyncio.run(main())
