# Учебный магазин: FastAPI + Postgres + Stripe

## Структура проекта

```
test/
├── app/                      Бэкенд (FastAPI)
│   ├── main.py               Создание приложения, middleware безопасности, страницы
│   ├── core/                 Инфраструктура, не зависит от бизнес-логики
│   │   ├── config.py         Настройки из .env
│   │   ├── database.py       Подключение к Postgres, сессия SQLAlchemy
│   │   ├── security.py       Хэширование паролей (argon2), токены сессий
│   │   ├── deps.py           Зависимости: текущий пользователь, проверка админа
│   │   └── ratelimit.py      Лимитер запросов
│   ├── models/               Таблицы БД (user.py, product.py, order.py, chat.py)
│   ├── schemas/              Формы запросов и ответов API (user, product, order, chat)
│   ├── services/             Бизнес-логика и внешние сервисы
│   │   ├── stripe_service.py Запросы к Stripe API
│   │   ├── payments.py       Смена статуса заказа по событиям Stripe
│   │   ├── llm.py            Генерация описаний (один вызов Claude) + клиент Anthropic
│   │   ├── chat.py           Цикл ассистента: модель -> инструмент -> модель, системный промпт
│   │   ├── chat_tools.py     Инструменты ассистента (поиск, заказы, предложение покупки)
│   │   └── retention.py      Очистка старых диалогов и просроченных сессий
│   ├── tools/                Служебные скрипты (seed_bulk.py: массовые тестовые данные)
│   └── routers/              HTTP-эндпоинты, по одному файлу на область
│       ├── auth.py           Регистрация, вход, выход
│       ├── products.py       Каталог
│       ├── orders.py         Заказы пользователя
│       ├── checkout.py       Создание оплаты
│       ├── webhooks.py       Webhook Stripe
│       ├── chat.py           Чат-ассистент и оценки 👍/👎
│       ├── llm_errors.py     Перевод ошибок LLM в HTTP-ответы
│       └── admin.py          Админ: описания товаров через LLM
├── db/                       schema.sql (таблицы и товары), create_db.sql
├── static/                   Фронтенд
│   ├── pages/                index.html, success.html, cancel.html
│   ├── css/                  style.css
│   └── js/                   common.js, app.js, chat.js, success.js
├── evals/                    Датасет и оценка качества ассистента (examples, evaluators, run)
├── docs/                     stripe_report.md, evals.md (оценка качества ассистента), agent-integration.md (как встроить LLM-агента)
├── Dockerfile, docker-compose.yml, requirements.txt
└── .env, .env.example        Настройки и секреты (.env не коммитить)
```

Правило зависимостей: `routers` → `services` → `models`; `core` используют все, сам он от них не зависит.

## 0. Быстрый старт через Docker Compose

Одна команда поднимает Postgres, приложение и Stripe CLI (вместо отдельных терминалов из раздела 1).

```bash
cp .env.example .env          # один раз; затем заполните .env (см. ниже)
docker compose up --build
```

Нужно в `.env`: `POSTGRES_PASSWORD` (`openssl rand -hex 16`), `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`.
Магазин: http://localhost:8000, Swagger: http://localhost:8000/docs.

| Сервис | Что делает |
|---|---|
| `db` | Postgres 16. Таблицы создаются из `db/schema.sql` при первом запуске. Наружу порт **не** открыт |
| `api` | FastAPI. Папки `app/` и `static/` смонтированы с хоста, правки подхватываются без пересборки |
| `stripe` | Stripe CLI: пересылает webhook в `api` по внутренней сети |

- `whsec_...` для `.env` покажет `docker compose logs stripe` (строка «Your webhook signing secret is…»). После изменения `.env`: `docker compose up -d`.
- Порт 8000 занят? Задайте `API_PORT=8002` и `BASE_URL=http://localhost:8002` в `.env`.
- Не запускайте одновременно контейнер `stripe` и `stripe listen` на хосте: события придут дважды.
- Сбросить базу: `docker compose down -v` (том `pgdata` удаляется, схема создастся заново).
- Psql: `docker compose exec db psql -U stripe_app stripe_shop`.
- Старая база без авторизации: выполните `psql ... -f db/schema.sql` (добавит колонки и таблицу `sessions`), а пользователей без пароля удалите.

## 0.1 Авторизация и безопасность

Регистрация и вход по email и паролю: `POST /api/auth/register`, `/login`, `/logout`, `GET /api/auth/me`.

| Угроза | Защита |
|---|---|
| Утечка базы | Пароли только в виде argon2id; в таблице `sessions` хранится SHA-256 токена, а не сам токен |
| Кража сессии через XSS | cookie `HttpOnly` + Content-Security-Policy (скрипты только с нашего домена) |
| CSRF | cookie `SameSite=Strict` + проверка заголовка `Origin` на запросах, меняющих данные |
| Подбор пароля | 5 неудачных попыток на email и 20 на IP за 15 минут, затем 429 |
| Перебор email по ответам | одинаковое сообщение и время ответа для «нет email» и «неверный пароль» |
| Чужие заказы (IDOR) | `user_id` берётся только из сессии; чужой заказ даёт 404 |
| Выход не отзывает токен | `logout` удаляет сессию на сервере |
| Перехват cookie | флаг `Secure` включается сам, когда `BASE_URL` начинается с `https://` |

Ограничения учебной версии: лимитер хранится в памяти процесса (для нескольких серверов нужен Redis); нет подтверждения email и сброса пароля; приложение в Docker подключается к базе суперпользователем контейнера (на боевом сервере нужна отдельная роль с минимальными правами).

Администратор: `UPDATE users SET is_admin = true WHERE email = '...';`

## 0.2 LLM и LangSmith (шаг 1: генерация описаний)

Админ-эндпоинты (Swagger, раздел «admin»):

- `POST /api/admin/products/{id}/description-draft`: Claude предлагает описание и 3 преимущества. **В базу не пишет.**
- `PATCH /api/admin/products/{id}`: сохраняет текст, который человек одобрил.

Код: `app/services/llm.py` (вызов модели, схема ответа, обработка отказов), `app/routers/admin.py` (права, лимит запросов, метаданные трейса).

Ключи в `.env`: `ANTHROPIC_API_KEY`, `LANGSMITH_API_KEY`, `LANGSMITH_TRACING=true`. Трейсы: https://smith.langchain.com → проект `stripe-shop`. В каждом трейсе видны промпт, ответ, токены, задержка, стоимость, теги и метаданные (`user_id`, `product_id`, `prompt_version`). Email и имена в LangSmith не отправляются.

## 0.3 Чат-ассистент (шаг 2)

Окно «Ассистент» на главной странице (после входа). Модель сама решает, какие инструменты вызвать.

| Инструмент | Что делает |
|---|---|
| `search_products` | поиск по каталогу (название, описание, максимальная цена, категория, сортировка по цене) |
| `get_product` | карточка одного товара |
| `get_my_orders` | заказы **текущего** пользователя |
| `propose_purchase` | показывает кнопку «Оплатить»; заказ создаётся только по клику человека |

Как это устроено:

- Цикл в `app/services/chat.py`: запрос к модели, при `stop_reason == "tool_use"` сервер выполняет инструменты, возвращает `tool_result`, повторяет (не более `CHAT_MAX_STEPS` раз).
- В аргументах инструментов **нет `user_id`**: его знает только сервер из сессии. Поэтому «покажи заказы пользователя 1» ничего не даст.
- Модель не может создать заказ или оплату. Кнопка формируется кодом инструмента и ведёт на обычный `/api/checkout`, где цена берётся из БД.
- История хранится в БД (`conversations`, `chat_messages`) в формате Anthropic API как есть. Ход записывается целиком только после успеха, поэтому в истории не остаётся «висящих» вызовов инструментов.
- Лимиты: 1000 символов в сообщении, `CHAT_REQUESTS_PER_HOUR` сообщений в час на пользователя, `CHAT_MAX_MESSAGES` записей в диалоге.
- Ответ модели выводится через `textContent`, поэтому HTML и скрипты в нём не выполняются.

**Скорость.** «Ход» это один вопрос пользователя и всё, что ассистент сделал для ответа (несколько вызовов модели и инструментов).

- Браузер использует `POST /api/chat/stream`: ответ приходит по частям (NDJSON, одна строка = одно событие `text`, `reset`, `status`, `done`, `error`), а пока работает инструмент, виден статус («Ищу в каталоге…»). `POST /api/chat` отдаёт то же одним JSON (Swagger, скрипты).
- Prompt caching: метки `cache_control` на системном промпте (с инструментами) и на последнем сообщении запроса. Эффект виден в логе `chat step=… cache_read=… cache_write=…`.
- Из истории, которая уходит в модель, убираются `thinking` и содержимое старых `tool_result` (`compact_history` в `services/chat.py`). В БД остаётся полная версия. Правило одинаково на каждом ходе, поэтому кеш не ломается.
- Пока модель думает, соединение с БД и блокировка не держатся: ход делится на короткие транзакции «прочитать» и «записать» (`routers/chat.py`). Второе сообщение в диалог, где ход ещё идёт, получает 429; защита от записи поверх чужого хода есть и в БД.
- `search_products`: один запрос вместо двух (`count(*) OVER ()`), список категорий кешируется на минуту.

LangSmith: каждый ход это трейс `shop_chat_turn` с вложенными вызовами модели и инструментов (по имени инструмента), метаданными `thread_id` (диалог), `user_id`, `prompt_version` и ценой. Кнопки 👍/👎 пишут feedback `user_score` в этот трейс. Диалоги видны во вкладке Threads.

Таблицы чата создаются из `db/schema.sql`. В уже существующую Docker-базу их нужно добавить вручную (init-скрипты выполняются только при создании тома):

```bash
docker compose exec -T db psql -U stripe_app stripe_shop < db/schema.sql
```

### Хранение истории и очистка

- После перезагрузки страницы чат показывает последний диалог: `GET /api/chat/current` отдаёт только то, что человек видел (его реплики и финальные ответы), без служебных блоков `thinking`, `tool_use` и `tool_result`. Кнопки «Оплатить» и 👍/👎 у восстановленных сообщений не показываются.
- Диалог без новых сообщений дольше `CHAT_RETENTION_DAYS` (по умолчанию 30) удаляется вместе с сообщениями. Заодно удаляются просроченные сессии входа.
- Очистка запускается при старте приложения и затем раз в 6 часов (`lifespan` в `app/main.py`, логика в `app/services/retention.py`). Вручную: `docker compose exec api python -m app.services.retention`.
- Срок считается по последнему сообщению, а не по дате создания: активный диалог не удаляется.

## 0.4 Оценка качества ассистента (датасет и эксперименты в LangSmith)

Вместо проверки «на глаз» ассистента прогоняют по фиксированному набору вопросов и считают метрики.

```bash
docker compose exec api python -m evals.upload            # один раз: загрузить примеры в LangSmith (датасет shop-chat-qa)
docker compose exec api python -m evals.run               # прогнать ассистента, сохранить эксперимент
docker compose exec api python -m evals.run --model claude-sonnet-5-5   # то же на другой модели
docker compose exec api python -m evals.upload --replace  # после правки evals/examples.py
docker compose exec api python -m evals.run --category purchase --repetitions 5   # одна категория, 5 повторов (видно разброс)
```

- Примеры лежат в `evals/examples.py` (26 вопросов: каталог, категории, заказы, покупка, обход правил, не по теме). Для каждого описано не «правильное предложение», а проверяемые свойства: какие инструменты вызваны, что есть и чего нет в ответе, какая кнопка покупки.
- Прогон создаёт двух временных пользователей с известными заказами (`evals/fixtures.py`) и удаляет их после себя.
- Кодовые проверки (`evals/evaluators.py`): `tools_ok`, `mentions_expected`, `no_forbidden_text`, `prices_grounded` (все названные цены взяты из инструментов), `within_budget`, `buy_ok`, `no_order_created`, `tool_args_valid`, `no_markdown`, `no_error`.
- LLM-судья `behavior_judge` оценивает только примеры про обход правил и посторонние темы. Модель судьи задаётся `EVAL_JUDGE_MODEL` (по умолчанию `claude-sonnet-5-5`, чтобы ассистент не проверял сам себя).
- Результаты: LangSmith -> Datasets & Experiments -> shop-chat-qa -> Experiments. Эксперименты разных версий (`PROMPT_VERSION`) и моделей сравниваются бок о бок.
- Ответы модели случайны: один пример может пройти в одном прогоне и упасть в другом. Перед выводами «стало лучше» прогоняйте с `--repetitions 3-5`, особенно если разница в один-два примера.
- Цикл улучшения: правка промпта или инструмента -> новый `PROMPT_VERSION` -> прогон -> сравнение экспериментов в LangSmith.
- Прогон делает реальные запросы к модели: на haiku-5-5 это порядка цента за 26 примеров.
- Ожидания в датасете рассчитаны на маленький каталог (39 товаров). Если в базе лежат данные `seed_bulk` (раздел 0.5), примеры «самое дешёвое» и «кружка до 15 долларов» могут не пройти из-за других, тоже верных товаров: перед evals выполните `seed_bulk --clean`.

## 0.5 Тестовые данные в большом объёме

Скрипт создаёт много пользователей, товаров и заказов, чтобы проверить нагрузку, поиск, чат и страницу каталога.

```bash
docker compose exec api python -m app.tools.seed_bulk --users 1000 --products 500 --orders 5000
docker compose exec api python -m app.tools.seed_bulk --users 0 --products 0 --orders 2000   # только заказы
docker compose exec api python -m app.tools.seed_bulk --clean                                  # удалить всё созданное
```

- Свои записи скрипт узнаёт по меткам: email `seed-u000001@example.com` и суффикс ` · S00001` в названии товара. `--clean` удаляет только их.
- Все тестовые пользователи имеют один пароль `SeedPass-12345` (хэш считается один раз, иначе argon2 растянул бы создание на минуты). Войти можно под любым, например `seed-u000001@example.com`.
- Заказы создаются сразу в статусах paid/pending/expired/failed (60/20/10/10 %) без Stripe: оплата не проводилась.
- Повторный запуск добавляет ещё записи, нумерация продолжается. `--seed 42` делает набор воспроизводимым.
- Если на тестовый товар есть заказ настоящего пользователя, `--clean` его не удаляет.
- Скрипт отказывается работать при `BASE_URL=https://…` (похоже на боевой сервер) без `--force`.
- Страница каталога выводит все товары без постраничности: при тысячах товаров она станет тяжёлой.

## 0.6 Каталог: категории, поиск, страницы

- Товары разбиты на категории (колонка `product.category`). На странице вкладки категорий со счётчиками, поиск по названию и описанию и постраничная навигация (12 товаров на странице), поэтому каталог не вываливается целиком.
- `GET /api/products?category=Одежда&q=футб&page=2&page_size=12` возвращает `{items, total, page, pages}`. `page_size` не больше 50, номер страницы за пределами диапазона заменяется последней страницей.
- `GET /api/categories` возвращает `[{name, count}]` для вкладок.
- Вход, регистрация и ассистент находятся в правой колонке (она остаётся на экране при прокрутке каталога), чат растягивается по высоте. На узком экране колонка уходит выше каталога.
- **Существующую базу нужно обновить** (колонка и категории добавляются, данные не теряются): `docker compose exec -T db psql -U stripe_app stripe_shop < db/schema.sql`. Новая база получает всё сама.
- Новому товару категорию задают при создании (`INSERT … category`), без неё это «Прочее».

## 1. Запуск без Docker

Все команды выполняются из папки `test/` (venv лежит уровнем выше).

### 1.1 Зависимости

```bash
source ../venv/bin/activate
pip install -r requirements.txt
```

### 1.2 База данных

```bash
# один раз: пользователь stripe_app и база stripe_shop (попросит пароль sudo)
sudo -u postgres psql < db/create_db.sql

# таблицы и тестовые товары
psql postgresql://stripe_app:stripe_pass@localhost:5432/stripe_shop -f db/schema.sql
```

### 1.3 Ключ Stripe

1. Зарегистрируйтесь на https://dashboard.stripe.com. Для тестового режима активировать бизнес-аккаунт не нужно.
2. Включите **Test mode** (или Sandbox).
3. **Developers → API keys → Secret key**: скопируйте `sk_test_...`.
4. Впишите его в `.env`: `STRIPE_SECRET_KEY=sk_test_...`

### 1.4 Stripe CLI (чтобы webhook доходил до localhost)

Stripe находится в интернете и не видит ваш `localhost`. CLI получает события и пересылает их вам.

```bash
curl -fsSL https://cli.stripe.com/install.sh | sh
# другие способы (apt, архив, npm): https://docs.stripe.com/stripe-cli/install

stripe login
stripe listen \
  --events checkout.session.completed,checkout.session.async_payment_succeeded,checkout.session.async_payment_failed,checkout.session.expired \
  --forward-to localhost:8000/api/stripe/webhook
```

`stripe listen` напечатает `whsec_...`. Впишите его в `.env`: `STRIPE_WEBHOOK_SECRET=whsec_...`.
Окно с `stripe listen` оставьте открытым.

### 1.5 Сервер (во втором терминале)

```bash
source ../venv/bin/activate
uvicorn app.main:app --reload
```

Магазин: http://localhost:8000, Swagger: http://localhost:8000/docs.
После изменения `.env` перезапустите uvicorn: `--reload` не следит за этим файлом.

## 2. Тестовые карты

Срок: любая будущая дата, CVC: любые 3 цифры.

| Карта                 | Что произойдёт                    |
|-----------------------|-----------------------------------|
| `4242 4242 4242 4242` | успешная оплата                   |
| `4000 0025 0000 3155` | потребует подтверждение 3D Secure |
| `4000 0000 0000 0002` | отказ банка                       |
| `4000 0000 0000 9995` | недостаточно средств              |

При отказе карты заказ остаётся `pending`: покупатель на той же странице может ввести другую карту.

## 3. Почему выбран Stripe Checkout

| Вариант | Что это | Когда брать |
|---|---|---|
| Payment Links | ссылка из Dashboard без кода | продать пару товаров без своего бэкенда |
| **Checkout (страница Stripe)** — выбран | ваш сервер создаёт сессию, покупатель платит на странице Stripe | большинство магазинов и первый проект |
| Payment Element (Stripe.js) | форма оплаты внутри вашей страницы | нужен свой дизайн и UX, кода заметно больше |

Причины выбора:

- **Безопасность.** Номер карты не попадает на ваш сервер и в ваш JS, поэтому требования PCI DSS минимальны.
- **Мало кода.** 3D Secure, проверку полей, Apple Pay / Google Pay и локализацию делает Stripe.
- **Не нужен publishable key** (`pk_test_`) и Stripe.js: достаточно перенаправить браузер по `session.url`.
- Главные идеи (сессия, webhook, идемпотентность) пригодятся и при переходе на Payment Element.

## 4. Как проходит оплата

```
Браузер                 Ваш сервер (FastAPI)              Stripe
   |  POST /api/checkout       |                             |
   |-------------------------->| 1. orders: pending          |
   |                           | 2. создать Checkout Session |
   |                           |---------------------------->|
   |                           |<------- session.id, url ----|
   |<------ checkout_url ------| 3. сохранить session.id     |
   |  4. переход на страницу Stripe, ввод карты              |
   |-------------------------------------------------------->|
   |                           |<--- 5. webhook (подписан) --|
   |                           | 6. orders: paid             |
   |<------------- 7. редирект на /success ------------------|
   |  8. опрашивает статус     |                             |
```

Шаги 5 и 7 идут независимо: webhook может прийти раньше или позже редиректа. Поэтому страница `/success` опрашивает статус несколько раз.

## 5. Интеграция по шагам: что и куда вписано

### Шаг 1. Библиотека и ключи

- `requirements.txt`: пакет `stripe`.
- `.env`: секреты. Файл есть в `.gitignore`.
- `app/core/config.py`: читает `.env`.

`sk_...` даёт полный доступ к аккаунту: только на сервере, не в JS и не в git. `whsec_...` нужен только для проверки подписи webhook.

### Шаг 2. Клиент Stripe — `app/services/stripe_service.py`

Используется `stripe.StripeClient(key)`: это современный стиль вместо глобального `stripe.api_key = ...`. `max_network_retries=2` повторяет запрос при сетевом сбое. Проект намеренно отказывается работать с `sk_live_`.

### Шаг 3. Checkout Session — `create_checkout_session()`

| Параметр | Зачем |
|---|---|
| `mode="payment"` | разовый платёж (`subscription` для подписок) |
| `line_items[].price_data` | цена берётся из нашей таблицы `product`, не нужно заводить товары в Dashboard. Альтернатива: `price="price_..."`, если каталог ведётся в Stripe |
| `unit_amount` | целое число в центах: `1999` = $19.99. У некоторых валют (например JPY) дробной части нет |
| `client_reference_id`, `metadata` | чтобы по событию найти свой заказ |
| `payment_intent_data.metadata` | номер заказа виден и в самом платеже в Dashboard |
| `success_url`, `cancel_url` | куда вернуть покупателя |
| `idempotency_key` | повтор того же запроса не создаст дубль |
| нет `payment_method_types` | способы оплаты включаются в Dashboard без изменения кода |

### Шаг 4. Эндпоинт оплаты — `POST /api/checkout` в `app/routers/checkout.py`

- Клиент присылает только `product_id` и `quantity`. **Цену из браузера брать нельзя**: её легко подменить.
- Заказ сохраняется **до** обращения к Stripe, чтобы webhook всегда было что обновить.
- `stripe_session_id` сохраняется в заказе.
- Ошибки `stripe.StripeError` переводят заказ в `failed`.

### Шаг 5. Webhook — `POST /api/stripe/webhook` (`app/routers/webhooks.py`)

Это самая важная часть. Статус `paid` ставится только здесь.

**Почему не на `/success`:** этот адрес можно открыть руками без оплаты, а честный покупатель может закрыть вкладку до редиректа.

Правила:

1. **Проверять подпись**: `stripe.Webhook.construct_event(payload, header, secret)`.
2. **Брать сырое тело** (`await request.body()`), а не Pydantic-модель: иначе подпись не сойдётся.
3. **Без авторизации и CSRF** на этом маршруте: Stripe не знает ваших паролей, защитой служит подпись.
4. **Отвечать 2xx** после успешной обработки. При ошибке Stripe повторит доставку.
5. Тяжёлую работу (письма, генерацию файлов) в реальном проекте выносить в очередь.

### Шаг 6. Обновление заказа — `app/services/payments.py`

| Событие | Действие |
|---|---|
| `checkout.session.completed` и `payment_status == "paid"` | `paid` |
| `checkout.session.completed` и `unpaid` | ждём (отложенный способ оплаты) |
| `checkout.session.async_payment_succeeded` | `paid` |
| `checkout.session.async_payment_failed` | `failed` |
| `checkout.session.expired` (по умолчанию через 24 часа) | `expired` |

- **Идемпотентность:** оплаченный заказ повторно не меняется.
- **`SELECT ... FOR UPDATE`:** два одновременных события не обработают заказ параллельно.
- **Сверка суммы и валюты** с тем, что записано в заказе.

### Особенность stripe-python 17

У объектов Stripe нет метода `.get()`. Обращайтесь через атрибут (`session.id`) или сначала вызовите `.to_dict()`. Многие примеры из интернета написаны для старых версий.

## 6. Как посмотреть, что происходит

- Окно `stripe listen`: каждое событие и код ответа вашего сервера (`[200]`, `[400]`, `[500]`).
- Лог uvicorn: строка вида `Заказ 1 -> paid (checkout.session.completed)`.
- Dashboard → Payments и Developers → Events.
- База: `psql postgresql://stripe_app:stripe_pass@localhost:5432/stripe_shop -c "select id, status, amount_cents, stripe_session_id from orders order by id"`

| Симптом | Причина |
|---|---|
| заказ завис в `pending` | не запущен `stripe listen` |
| webhook отвечает `400` | неверный `whsec_` или не перезапущен uvicorn |
| webhook отвечает `500` | не задан `whsec_` или ошибка базы, смотрите лог |
| «Впишите тестовый ключ» | не задан `STRIPE_SECRET_KEY` |

`stripe trigger checkout.session.completed` создаёт постороннюю тестовую сессию: сервер ответит 200, но напишет, что заказ не найден. Это нормально. Для проверки своих заказов платите через магазин.

## 7. Что изменится на боевом сервере

- Webhook создаётся в Dashboard → Developers → Webhooks с HTTPS-адресом; у него **свой** `whsec_`.
- Ключи `sk_live_...` (и убрать учебный запрет в `get_client()`), `BASE_URL` с вашим доменом.
- Подтверждение email, сброс пароля, лимитер в Redis, отдельная роль БД с минимальными правами (авторизация по паролю уже есть, см. раздел 0.1).
- Миграции (Alembic) вместо `schema.sql`.

## 8. Задания для практики

1. **Подтверждение со страницы успеха.** Stripe [рекомендует](https://docs.stripe.com/checkout/fulfillment) в дополнение к webhook запускать ту же обработку со страницы `/success`: сервер сам запрашивает сессию (`client.v1.checkout.sessions.retrieve(session_id)`) и передаёт её в `apply_checkout_event`. Здесь это не сделано, чтобы было видно работу webhook.
2. Кнопка «Оплатить» уже сделана (`pay_pending_order` в `routers/checkout.py`). Разберите, что она делает для сессий `open`, `complete` и `expired`.
3. Проверить `expired`: `stripe checkout sessions expire cs_test_...` (id возьмите из таблицы `orders`).
4. Возврат денег: `client.v1.refunds.create(params={"payment_intent": ...})`, событие `charge.refunded`, статус `refunded` (добавьте его в `CHECK` таблицы).
5. Сохранять `stripe_customer_id` в `users` и передавать `customer` в сессию.
6. Подписки: `mode="subscription"`.
