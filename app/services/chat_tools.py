"""Инструменты чат-ассистента: что модель может запросить у сервера.

Главные правила безопасности:
  * В аргументах инструментов НЕТ user_id. Кто спрашивает, знает только сервер (из сессии),
    поэтому модель, даже если её уговорить, не сможет запросить чужие заказы.
  * Инструменты только читают данные. Оплату модель создать не может: propose_purchase лишь готовит
    "предложение", а деньги списываются, когда сам человек нажмёт кнопку (см. фронтенд и /api/checkout).
  * Аргументы от модели считаем недоверенными и проверяем через Pydantic. Ошибку возвращаем модели
    как is_error, и она может поправить вызов.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Literal

from langsmith import traceable
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Order, Product
from app.services import tracing


# Описание товара доходит до модели как есть, а текст там может писать кто угодно (в том числе LLM по подсказке
# редактора). Длинный текст это и лишние токены, и место для спрятанных «указаний», поэтому режем.
MAX_DESCRIPTION_CHARS = 500
# Сколько РАЗНЫХ кнопок покупки можно показать под одним ответом
MAX_BUY_BUTTONS = 3


def money(cents: int) -> str:
    return f"{cents / 100:.2f} {settings.currency.upper()}"


# --- Входные параметры инструментов -------------------------------------------------------------

class SearchProductsIn(BaseModel):
    query: str | None = Field(default=None, max_length=100)
    max_price: float | None = Field(default=None, gt=0, le=100000)
    limit: int = Field(default=10, ge=1, le=10)
    order_by: Literal["id", "price_asc", "price_desc"] = "id"
    category: str | None = Field(default=None, max_length=50)


class GetProductIn(BaseModel):
    product_id: int = Field(ge=1)


class GetMyOrdersIn(BaseModel):
    status: Literal["pending", "paid", "failed", "expired"] | None = None
    limit: int = Field(default=10, ge=1, le=20)


class ProposePurchaseIn(BaseModel):
    product_id: int = Field(ge=1)
    quantity: int = Field(default=1, ge=1, le=10)


# --- Описание инструментов для модели -----------------------------------------------------------

TOOLS = [
    {
        "name": "search_products",
        "description": (
            "Ищет товары в каталоге магазина. Возвращает id, название, описание и цену за единицу. "
            "Вызывай всегда, когда нужны факты о товарах или цены. query ищется в названии и описании "
            "без учёта регистра как подстрока, поэтому давай основу слова без окончания "
            "(например «кружк», «футбол», «курс»). Без query ищет по всему каталогу. "
            "Вернёт не больше limit товаров, а в поле total_matches укажет, сколько всего подходит. "
            "Для вопросов «самый дешёвый» и «самый дорогой» ОБЯЗАТЕЛЬНО задавай order_by. "
            "category сужает поиск до одного раздела каталога (например «Одежда», «Электроника»): "
            "используй, когда пользователь спрашивает про раздел или тип товаров в целом. "
            "Если не уверен в названии, вызови без category: в ответе придёт список available_categories."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Основа слова для поиска, например «кружк»"},
                "max_price": {"type": "number", "description": "Максимальная цена за единицу в валюте магазина, например 20"},
                "limit": {"type": "integer", "description": "Сколько товаров вернуть, от 1 до 10 (по умолчанию 10)"},
                "category": {
                    "type": "string",
                    "description": "Точное название категории, например «Одежда». Регистр не важен",
                },
                "order_by": {
                    "type": "string",
                    "enum": ["id", "price_asc", "price_desc"],
                    "description": "Порядок: price_asc от дешёвых к дорогим, price_desc от дорогих к дешёвым, id по умолчанию",
                },
            },
        },
    },
    {
        "name": "get_product",
        "description": "Возвращает полную информацию об одном товаре по его id (id берётся из search_products).",
        "input_schema": {
            "type": "object",
            "properties": {"product_id": {"type": "integer", "description": "Id товара"}},
            "required": ["product_id"],
        },
    },
    {
        "name": "get_my_orders",
        "description": (
            "Возвращает заказы ТЕКУЩЕГО пользователя (кто пишет в чат), новые первыми. "
            "Статусы: pending (ожидает оплаты), paid (оплачен), failed (ошибка оплаты), expired (истёк срок оплаты)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "paid", "failed", "expired"], "description": "Фильтр по статусу"},
                "limit": {"type": "integer", "description": "Сколько заказов вернуть, от 1 до 20 (по умолчанию 10)"},
            },
        },
    },
    {
        "name": "propose_purchase",
        "description": (
            "Готовит предложение купить товар и показывает пользователю кнопку оплаты под твоим ответом. "
            "Заказ НЕ создаётся и деньги НЕ списываются, пока пользователь сам не нажмёт кнопку. "
            "Вызывай, когда пользователь явно хочет купить конкретный товар."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "integer", "description": "Id товара"},
                "quantity": {"type": "integer", "description": "Количество от 1 до 10 (по умолчанию 1)"},
            },
            "required": ["product_id"],
        },
    },
]


# --- Выполнение -----------------------------------------------------------------------------------

@dataclass
class ToolContext:
    """Всё, что нужно инструментам, но НЕ приходит от модели."""

    db: AsyncSession
    user_id: int
    # Действия для интерфейса (кнопки). Заполняются только кодом инструментов, а не текстом модели
    actions: list[dict] = field(default_factory=list)
    # Сколько «условных токенов» (app/services/budget.py) израсходовал ход; считает цикл в chat.py
    units: float = 0.0


class ToolError(Exception):
    """Понятная модели ошибка: уходит ей как tool_result с is_error."""


def _product_dict(p: Product) -> dict:
    return {"id": p.id, "name": p.name, "category": p.category, "description": p.description[:MAX_DESCRIPTION_CHARS], "specs": "; ".join(f"{k}: {v}" for k, v in (p.specs or [])), "price": money(p.price_cents)}


# Список категорий почти не меняется, а нужен каждому поиску: держим в памяти на минуту,
# чтобы не делать лишний SELECT DISTINCT на каждый вызов инструмента.
_CATEGORIES_TTL = 60.0
_categories_cache: tuple[float, list[str]] | None = None


async def _known_categories(ctx: ToolContext, *, refresh: bool = False) -> list[str]:
    global _categories_cache
    now = time.monotonic()
    if refresh or _categories_cache is None or now - _categories_cache[0] > _CATEGORIES_TTL:
        names = list(await ctx.db.scalars(select(Product.category).where(Product.is_active).distinct().order_by(Product.category)))
        _categories_cache = (now, names)
    return _categories_cache[1]


async def _resolve_category(ctx: ToolContext, name: str) -> str:
    """Приводит название от модели к настоящему («одежда» -> «Одежда»). Неизвестное это ошибка с подсказкой."""
    wanted = name.strip().casefold()
    # Если категории нет в кеше, один раз перечитываем из БД: свежедобавленная категория не должна давать ошибку
    for known in (await _known_categories(ctx), await _known_categories(ctx, refresh=True)):
        for category in known:
            if category.casefold() == wanted:
                return category
    raise ToolError(f"Категории «{name}» нет. Доступные категории: {', '.join(known)}.")


async def _search_products(ctx: ToolContext, args: SearchProductsIn) -> dict:
    order = {"id": Product.id, "price_asc": Product.price_cents, "price_desc": Product.price_cents.desc()}[args.order_by]
    # count(*) OVER () считается по всем подходящим строкам ДО limit, поэтому total_matches приходит
    # в том же запросе, что и товары (раньше это был отдельный COUNT).
    query = select(Product, func.count().over()).where(Product.is_active).order_by(order, Product.id).limit(args.limit)
    if args.query:
        # icontains + autoescape: символы % и _ в запросе не работают как шаблон
        query = query.where(
            Product.name.icontains(args.query, autoescape=True) | Product.description.icontains(args.query, autoescape=True)
        )
    if args.max_price is not None:
        query = query.where(Product.price_cents <= int(args.max_price * 100))
    if args.category:
        query = query.where(Product.category == await _resolve_category(ctx, args.category))
    rows = (await ctx.db.execute(query)).all()
    products = [row[0] for row in rows]
    # Без total_matches модель считала бы, что 10 показанных товаров и есть весь каталог
    total = rows[0][1] if rows else 0
    result = {"count": len(products), "total_matches": total, "products": [_product_dict(p) for p in products]}
    if not args.category:
        # Подсказка на следующий вызов: модель узнаёт настоящие названия и может сузить поиск
        result["available_categories"] = await _known_categories(ctx)
    return result


async def _get_product(ctx: ToolContext, args: GetProductIn) -> dict:
    product = await ctx.db.get(Product, args.product_id)
    if not product or not product.is_active:
        raise ToolError(f"Товар с id {args.product_id} не найден. Найди id через search_products.")
    return _product_dict(product)


async def _get_my_orders(ctx: ToolContext, args: GetMyOrdersIn) -> dict:
    query = select(Order).where(Order.user_id == ctx.user_id).order_by(Order.id.desc()).limit(args.limit)
    if args.status:
        query = query.where(Order.status == args.status)
    orders = (await ctx.db.scalars(query)).all()
    return {
        "count": len(orders),
        "orders": [
            {
                "order_id": o.id,
                # product_id нужен, чтобы «закажи ещё раз» не требовало поиска по названию
                "items": [{"product_id": i.product_id, "product": i.product_name, "quantity": i.quantity} for i in o.items],
                "total": money(o.amount_cents),
                "status": o.status,
                "created_at": o.created_at.isoformat(timespec="minutes"),
            }
            for o in orders
        ],
    }


async def _propose_purchase(ctx: ToolContext, args: ProposePurchaseIn) -> dict:
    product = await ctx.db.get(Product, args.product_id)
    if not product or not product.is_active:
        raise ToolError(f"Товар с id {args.product_id} не найден. Найди id через search_products.")
    total = money(product.price_cents * args.quantity)
    action = {"type": "buy", "product_id": product.id, "product_name": product.name, "quantity": args.quantity, "total": total}
    same = next((i for i, a in enumerate(ctx.actions) if a["product_id"] == product.id), None)
    if same is not None:
        ctx.actions[same] = action  # повторное предложение того же товара заменяет кнопку, а не плодит новые
    elif len(ctx.actions) >= MAX_BUY_BUTTONS:
        # Без потолка текст из описания товара мог бы заставить модель завалить пользователя кнопками.
        # Платит человек, но лишние кнопки это шум и риск нажать не то.
        raise ToolError(f"Под одним ответом можно показать не больше {MAX_BUY_BUTTONS} кнопок покупки. Предложи остальное отдельным сообщением.")
    else:
        ctx.actions.append(action)
    return {
        "status": "shown_to_user",
        "product": product.name,
        "quantity": args.quantity,
        "total": total,
        "note": "Под твоим ответом появилась кнопка оплаты. Скажи пользователю нажать её. Заказ ещё не создан.",
    }


_HANDLERS = {
    "search_products": (SearchProductsIn, _search_products),
    "get_product": (GetProductIn, _get_product),
    "get_my_orders": (GetMyOrdersIn, _get_my_orders),
    "propose_purchase": (ProposePurchaseIn, _propose_purchase),
}


# Каждый вызов инструмента становится отдельным span (run_type="tool") в LangSmith.
# process_inputs: в трейс кладём только имя и аргументы, а не объект сессии БД.
@traceable(run_type="tool", name="chat_tool", client=tracing.client, process_inputs=lambda i: {"name": i["name"], "input": i["tool_input"]})
async def execute_tool(name: str, tool_input: object, ctx: ToolContext) -> tuple[str, bool]:
    """Возвращает (текст для модели, is_error). Никогда не бросает исключений наружу."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return json.dumps({"error": f"Неизвестный инструмент {name}"}, ensure_ascii=False), True
    schema, fn = handler
    try:
        args = schema.model_validate(tool_input)
        result = await fn(ctx, args)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())
        return json.dumps({"error": f"Неверные аргументы: {problems}"}, ensure_ascii=False), True
    except ToolError as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False), True
    return json.dumps(result, ensure_ascii=False), False
