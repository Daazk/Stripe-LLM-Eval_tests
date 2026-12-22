"""Дневной бюджет LLM: пересчёт в условные токены, проверка перед ходом, учёт расхода."""

from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.chat import budget
from app.core.config import settings
from tests.fakes.asyncdb import run_async
from tests.fakes.auth import make_user


def test_units_weights():
    u = SimpleNamespace(input_tokens=100, output_tokens=10, cache_creation_input_tokens=40, cache_read_input_tokens=1000)
    assert budget.units(u) == 100 + 40 * 1.25 + 1000 * 0.1 + 10 * 5


def test_units_tolerates_missing_cache_fields():
    assert budget.units(SimpleNamespace(input_tokens=10, output_tokens=2)) == 20
    assert budget.units(SimpleNamespace(input_tokens=None, output_tokens=None, cache_creation_input_tokens=None, cache_read_input_tokens=None)) == 0


def spend(user_id, amount):
    async def go(db):
        budget.AsyncSessionLocal = async_sessionmaker(db.bind, expire_on_commit=False)
        await budget.record_usage(user_id, amount)
    run_async(go)


@pytest.fixture(autouse=True)
def restore_session_factory():
    original = budget.AsyncSessionLocal
    yield
    budget.AsyncSessionLocal = original


def check(user_id):
    async def go(db):
        await budget.check_budget(db, user_id)
    return run_async(go)


def test_fresh_user_has_budget():
    uid, _ = make_user()
    check(uid)


def test_user_limit_reached(monkeypatch):
    uid, _ = make_user()
    monkeypatch.setattr(settings, "chat_user_daily_units", 1000)
    spend(uid, 1000)
    with pytest.raises(budget.BudgetExceeded) as e:
        check(uid)
    assert e.value.scope == "user"


def test_usage_accumulates_per_day_and_user(monkeypatch):
    a, _ = make_user(email="a@example.com")
    b, _ = make_user(email="b@example.com")
    monkeypatch.setattr(settings, "chat_user_daily_units", 1000)
    spend(a, 600)
    spend(a, 600)
    spend(b, 100)
    with pytest.raises(budget.BudgetExceeded):
        check(a)
    check(b)  # чужой расход не мешает


def test_global_limit_blocks_everyone(monkeypatch):
    a, _ = make_user(email="a@example.com")
    b, _ = make_user(email="b@example.com")
    monkeypatch.setattr(settings, "chat_global_daily_units", 500)
    spend(a, 500)
    with pytest.raises(budget.BudgetExceeded) as e:
        check(b)
    assert e.value.scope == "global"


def test_zero_spend_is_not_recorded_and_errors_are_swallowed(monkeypatch):
    uid, _ = make_user()

    async def go(db):
        await budget.record_usage(uid, 0)  # ничего не пишет

        def broken():
            raise RuntimeError("БД упала")

        monkeypatch.setattr(budget, "AsyncSessionLocal", broken)
        await budget.record_usage(uid, 50)  # сбой учёта не ломает чат

    run_async(go)
