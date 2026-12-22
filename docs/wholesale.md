# Оптовые заявки: форма на сайте → Odoo CRM + черновик предложения

Кнопка «Купить оптом» (карточка товара и корзина) открывает форму без оплаты. Заявка сохраняется в нашей БД и
в фоне (Celery) уходит в Odoo 18: **контакт → opportunity (CRM) → quotation в статусе draft (Sales) → активность менеджеру**.

## Как это устроено

```
Браузер -> POST /api/wholesale -> валидация, цены из БД -> INSERT wholesale_request (pending) -> COMMIT -> ответ «WS-00042»
                                                                                      \-> (после ответа) send_to_odoo.delay(id)
Celery worker: send_to_odoo(id) -> захват заявки -> контакт -> сделка -> товары -> предложение -> активность -> done
Celery beat (каждые 30 с): requeue_stuck -> ставит в очередь забытые pending и «осиротевшие» processing
```

| Файл | Что делает |
|---|---|
| `app/api/wholesale.py` | эндпоинт, лимиты, защита от дублей; админские `GET /api/admin/wholesale`, `POST /api/admin/wholesale/{id}/retry` (Swagger) |
| `app/services/wholesale.py` | захват заявки, повторы, пауза с jitter, финальные статусы |
| `app/integrations/odoo/wholesale.py` | шаги в Odoo и деление ошибок на временные/постоянные; `python -m app.integrations.odoo.wholesale` создаёт в Odoo все товары каталога |
| `app/tasks/` | настройки Celery и две задачи |
| `alembic/versions/0005_wholesale.py` | `product.sku`, таблицы `wholesale_request`, `wholesale_request_item` |
| `static/js/wholesale.js` | форма |

## Надёжность

- Покупателю отвечаем сразу после коммита; Celery получает только `id`. Недоступный брокер не ломает ответ: заявка уже в БД, её подберёт beat.
- **Повторы:** сеть, таймаут, HTTP 429 и 5xx, блокировки БД Odoo. Пауза `15 с × 2^(n-1)` с разбросом ±50%, потолок 15 минут, не более `WHOLESALE_MAX_ATTEMPTS` (10) попыток. Не повторяются: неизвестный или архивный артикул, 4xx, ошибки Odoo (права, валидация), непредвиденные исключения: сразу `failed`.
- **Продолжение с места сбоя:** ID контакта, сделки, товаров, предложения и активности сохраняются и коммитятся после каждого шага. Дополнительно каждый шаг сначала ищет свою запись в Odoo (по email, названию «Опт WS-…», `client_order_ref`, заголовку активности, артикулу), поэтому обрыв между «создали в Odoo» и «записали id» дублей не даёт.
- **Параллельный запуск:** заявка захватывается одним `UPDATE … RETURNING` с арендой на 5 минут. Умерший воркер теряет заявку по истечении аренды; каждый захват тратит попытку, поэтому «ядовитая» заявка не крутится вечно.
- `acks_late` и `reject_on_worker_lost`, `prefetch=1`.
- **failed:** запись в лог (`ERROR`) и поле `last_error`. Повторить: `POST /api/admin/wholesale/{id}/retry` (только для администратора; созданные в Odoo записи не дублируются). Статусы видно в `GET /api/admin/wholesale?status=failed`.
- Выключенная интеграция (`ODOO_URL` пуст): заявки ждут в `pending`, попытки не тратятся.
- Дубли: тот же `idempotency_key` (двойной клик, обрыв связи) или тот же email с тем же составом в течение 10 минут отдают уже принятую заявку.

## Переменные окружения

| Переменная | По умолчанию | Смысл |
|---|---|---|
| `CELERY_BROKER_URL` | в Docker задаётся сама (`redis-broker`) | без неё заявки остаются pending до запуска worker/beat |
| `WHOLESALE_MIN_TOTAL_QUANTITY` | 20 | минимальный объём, штук всего |
| `WHOLESALE_MAX_LINE_QUANTITY` / `WHOLESALE_MAX_LINES` | 10000 / 50 | потолки по строке и числу позиций |
| `WHOLESALE_REQUESTS_PER_HOUR_PER_IP` | 5 | лимит формы |
| `WHOLESALE_MAX_ATTEMPTS`, `WHOLESALE_BACKOFF_BASE_SECONDS`, `WHOLESALE_BACKOFF_CAP_SECONDS` | 10, 15, 900 | повторы |
| `WHOLESALE_AUTOCREATE_PRODUCTS` | true | нет товара с таким артикулом в Odoo: создать из каталога; false: заявка получит failed |

Новых секретов нет: брокер использует `REDIS_PASSWORD`, Odoo, как и раньше, `ODOO_ADMIN_PASSWORD`.

## Что настроить в Odoo вручную

1. Модули `sale_management` и `sale_crm` (они поставлены на текущей базе; для новой базы добавлены в `odoo-init`).
2. `docker compose exec api python -m app.integrations.odoo.setup`: создаёт тег «Опт».
3. **Налоги:** у товаров Odoo ставит налог продаж по умолчанию (в тестовой базе итог предложения оказался на 15% выше суммы заявки). Цены в заявке без налога. Решите, нужен ли налог, и настройте налоги по умолчанию в Бухгалтерии/Продажах.
4. Менеджер активности: сейчас это пользователь, под которым магазин ходит в Odoo (admin). Назначьте ответственных правилами CRM или командой продаж.
5. Валюта компании должна совпадать с `CURRENCY` магазина (в тестовой базе обе USD).
6. Для продакшена создайте отдельного пользователя Odoo с правами «Продажи: пользователь» и CRM и выпустите API-ключ вместо пароля admin.

## Тесты

Нужна отдельная пустая БД с именем на `_test` (конфтест откажется работать иначе); Odoo подменена в памяти.

```bash
pip install -r requirements-dev.txt
docker run -d --rm --name ws-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=shop_test -p 127.0.0.1:55432:5432 postgres:16-alpine
TEST_DATABASE_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/shop_test pytest
docker stop ws-test-pg
```

## Запуск и сопровождение

```bash
docker compose up -d --build                 # поднимет redis-broker, worker, beat; migrate применит 0005
docker compose logs -f worker beat
docker compose exec api python -m app.integrations.odoo.wholesale   # (необязательно) заранее создать товары в Odoo
```

Beat должен быть **ровно один**. Worker можно масштабировать: `docker compose up -d --scale worker=3`.
