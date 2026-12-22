# LLM (Claude) и чат

**Зачем:** два места, где магазин использует модель Anthropic: описания товаров (админка) и чат-ассистент (покупатель).

| Что | Код | Как работает |
|---|---|---|
| Описание товара | `app/llm/client.py`, `app/api/admin.py` | `POST /api/admin/products/{id}/description-draft` — модель предлагает текст, **в БД ничего не пишет**. Сохраняет человек: `PATCH /api/admin/products/{id}` |
| Чат | `app/chat/service.py`, `app/api/chat.py` | Цикл: модель → инструмент → модель (до `CHAT_MAX_STEPS`). Ответ идёт по частям `POST /api/chat/stream` |
| Инструменты чата | `app/llm/tools.py` | `search_products`, `get_product`, `get_my_orders`, `propose_purchase` |
| Трейсы | `app/llm/tracing.py` | LangSmith: промпт, ответ, токены, цена. Email и имена не отправляются |
| Состояние чата | `app/chat/state.py` | Redis: метка «ход идёт», готовые ответы (защита от двойной оплаты модели), см. [redis.md](redis.md) |
| Защита вывода | `app/chat/guard.py` | Проверка ответа перед показом |
| Бюджет | `app/chat/budget.py` | Дневные лимиты в «условных токенах» (таблица `llm_usage`): `CHAT_USER_DAILY_UNITS` на человека (300 000, около 43 ходов) и `CHAT_GLOBAL_DAILY_UNITS` на весь магазин (5 000 000). Единица ≈ один входной токен, выходной = 5, чтение кеша = 0,1. Расход пишется и после неудачных ходов |

## Правила безопасности (не нарушать)
- В аргументах инструментов **нет `user_id`**: его берёт сервер из сессии. Модель не может смотреть чужие заказы.
- Модель **не создаёт заказ**: `propose_purchase` лишь показывает кнопку, цена берётся из БД при клике.
- Ответ выводится через `textContent` (HTML не выполняется).
- Лимиты: 1000 символов, `CHAT_REQUESTS_PER_HOUR` сообщений в час, `CHAT_MAX_MESSAGES` в диалоге. Старые диалоги чистятся (`CHAT_RETENTION_DAYS`, `python -m app.services.retention`).

## Стоимость
Дешевле за счёт prompt caching (метки `cache_control` на системном промпте и последнем сообщении) и сжатия истории (`compact_history`: из старых ходов убираются `thinking` и тела `tool_result`). В логе: `chat step=… cache_read=… cache_write=…`.

## Настройки `.env`
`ANTHROPIC_API_KEY`, `LLM_MODEL`, `LLM_EFFORT`, `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`. Без ключа чат и описания вернут понятную ошибку (`app/api/llm_errors.py`), остальной магазин работает.

## Добавить инструмент
Опишите Pydantic-схему аргументов с границами в `app/llm/tools.py`, добавьте инструмент в список, учтите: **никакого `user_id` в аргументах**; для проверки качества добавьте пример в `evals/examples.py` (см. [evals.md](evals.md)).
