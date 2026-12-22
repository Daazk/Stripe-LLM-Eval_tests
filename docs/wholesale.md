# Celery и оптовые заявки

**Зачем Celery:** отправка заявки в Odoo медленная и может падать. Покупатель получает ответ сразу, а тяжёлую работу делает фоновый исполнитель с повторами.

| Контейнер | Роль |
|---|---|
| `api` | Принимает форму `POST /api/wholesale`, пишет заявку в БД (`pending`), после коммита кладёт задачу в очередь |
| `redis-broker` | Очередь задач (с записью на диск), см. [redis.md](redis.md) |
| `worker` | Берёт задачу `wholesale.send_to_odoo` и выполняет шаги в Odoo |
| `beat` | Раз в 30 с запускает `wholesale.requeue_stuck`: подбирает зависшие `pending` |

Код: `app/tasks/` (тонкие задачи), `app/services/wholesale.py` (приём, захват, повторы), `app/integrations/odoo/wholesale.py` (шаги в Odoo), `app/api/wholesale.py`.

## Путь заявки
1. Форма → проверка, цены берутся из БД, минимум `WHOLESALE_MIN_TOTAL_QUANTITY` штук → заявка `pending`.
2. Worker захватывает её (одним `UPDATE…RETURNING` с арендой — два worker не возьмут одну).
3. Шаги: контакт → сделка → черновик предложения → активность. ID каждого шага сохраняются сразу, перед созданием идёт поиск по метке `WS-…`, поэтому повтор не создаёт дублей.
4. Успех → `done`. Временная ошибка (Odoo недоступна) → повтор с нарастающей паузой и случайным разбросом. Ошибка данных → сразу `failed`. Лимит `WHOLESALE_MAX_ATTEMPTS` → `failed` и запись в лог.

Имена задач (`wholesale.send_to_odoo`, `wholesale.requeue_stuck`) менять нельзя: они лежат в очереди.

## Команды
```bash
docker compose logs -f worker beat                      # видно ли задачи и ошибки
docker compose exec worker celery -A app.tasks.celery_app inspect registered
docker compose exec api python -m app.integrations.odoo.wholesale   # синхронизировать каталог в Odoo
```
Настройки (все с префиксом `WHOLESALE_`): `MIN_TOTAL_QUANTITY`, `MAX_LINE_QUANTITY`, `MAX_LINES`, `REQUESTS_PER_HOUR_PER_IP`, `MAX_ATTEMPTS`, `BACKOFF_BASE_SECONDS`, `BACKOFF_CAP_SECONDS`, `AUTOCREATE_PRODUCTS`.
Ручной повтор `failed`: вернуть заявке статус `pending` в БД, `beat` подхватит.
