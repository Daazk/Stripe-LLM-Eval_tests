# Odoo (CRM)

**Зачем:** менеджеры видят клиентов и оптовые заявки в привычной CRM. Магазин сам **не зависит** от Odoo: если она недоступна, магазин работает (пустой `ODOO_URL` выключает интеграцию целиком).

Odoo 18 Community, модули: `base, crm, contacts, sale_management, sale_crm`.

## Что магазин туда передаёт
| Событие | Что появляется в Odoo | Код |
|---|---|---|
| Регистрация | Контакт (`res.partner`) | `app/integrations/odoo/crm.py` |
| Оплата заказа | Контакт, сделка с суммой | `app/integrations/odoo/crm.py` |
| Оптовая заявка | Контакт, сделка «Опт WS-…», черновик предложения, активность. Идёт через Celery, см. [wholesale.md](wholesale.md) | `app/integrations/odoo/wholesale.py` |

Остальное: `client.py` — клиент XML-RPC и классификация ошибок; `setup.py` — стадии и теги воронки.

## Как подключиться
| Что | Значение |
|---|---|
| Веб | http://localhost:8069 (только с этого компьютера, порт `ODOO_PORT`) |
| База / логин | `odoo` / `admin` (`ODOO_DB`, `ODOO_LOGIN`) |
| Пароль | `ODOO_ADMIN_PASSWORD` из `.env` |
| API | XML-RPC: `/xmlrpc/2/common` (вход) и `/xmlrpc/2/object` (`execute_kw`). JSON-API в Odoo 18 Community нет |

Из кода проекта (внутри контейнера, пароль не светится):
```bash
docker compose exec api python - <<'PY'
from app.integrations.odoo.client import OdooClient
c = OdooClient()                       # данные берёт из настроек
print(c.call("crm.lead", "search_read", [], fields=["name"], limit=5))
PY
```
Напрямую: `xmlrpc.client.ServerProxy("http://localhost:8069/xmlrpc/2/common").authenticate(db, login, password, {})` даёт `uid`, дальше `execute_kw(db, uid, password, модель, метод, [args], {kwargs})`.

Команды:
```bash
docker compose exec api python -m app.integrations.odoo.setup   # стадии и теги (повторно безопасно)
docker compose logs -f odoo
docker compose rm -sf odoo odoo-init odoo-db && docker volume rm stripe-shop_odoo-pgdata stripe-shop_odoo-data   # полный сброс Odoo
```

## Где лежат модули Odoo
- **Своих модулей Odoo в репозитории нет.** Магазин работает только с готовыми.
- Стандартные модули лежат **внутри образа** `odoo:18`: `/usr/lib/python3/dist-packages/odoo/addons` (смотреть: `docker compose exec odoo ls /usr/lib/python3/dist-packages/odoo/addons`). Устанавливает их контейнер `odoo-init` (`docker-compose.yml`, список после `-i`).
- Данные и файлы Odoo живут в томе `odoo-data` (`/var/lib/odoo`), база — в томе `odoo-pgdata`.
- **Свой модуль:** положите папку с `__manifest__.py` в `./odoo/addons/`, примонтируйте в сервис `odoo` как `./odoo/addons:/mnt/extra-addons:ro` (этот путь образ уже читает), перезапустите Odoo и установите модуль: `docker compose exec odoo odoo -d odoo -i <модуль> --stop-after-init --db_host odoo-db --db_user odoo --db_password "$PASSWORD"`.
