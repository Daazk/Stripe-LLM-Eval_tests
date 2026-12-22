"""Тесты оптовых заявок. Нужна ОТДЕЛЬНАЯ пустая база, имя которой заканчивается на _test:

    docker run -d --rm --name ws-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=shop_test -p 127.0.0.1:55432:5432 postgres:16-alpine
    TEST_DATABASE_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/shop_test pytest

Odoo, Stripe и Redis в тестах не используются: Odoo подменена FakeOdoo. Базу магазина тесты не трогают (это проверяется).
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

URL = os.environ.get("TEST_DATABASE_URL", "")
if not URL or not URL.rsplit("/", 1)[-1].split("?")[0].endswith("_test"):
    raise pytest.UsageError("Задайте TEST_DATABASE_URL на отдельную базу, имя которой заканчивается на _test")

# До импорта app: настройки читаются при импорте. Переменные окружения сильнее .env
os.environ.update(
    DATABASE_URL=URL, ODOO_URL="", REDIS_URL="", CELERY_BROKER_URL="memory://",
    STRIPE_SECRET_KEY="", STRIPE_WEBHOOK_SECRET="", ANTHROPIC_API_KEY="", LANGSMITH_TRACING="false",
    WHOLESALE_MIN_TOTAL_QUANTITY="20", WHOLESALE_MAX_ATTEMPTS="5",
)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def schema():
    env = {**os.environ, "MIGRATION_DATABASE_URL": URL}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True, capture_output=True)


@pytest.fixture(autouse=True)
def clean(schema):
    from sqlalchemy import text

    from app.core.database import engine
    from app.routers.wholesale import by_ip

    with engine.begin() as c:
        # users каскадом очищает заказы, корзины, сессии и диалоги; каталог (product) остаётся
        c.execute(text("TRUNCATE wholesale_request, wholesale_request_item, users RESTART IDENTITY CASCADE"))
        c.execute(text("UPDATE product SET is_active = true"))
    by_ip.clear("testclient")
    yield
