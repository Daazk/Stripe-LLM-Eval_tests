"""Интеграция с Odoo CRM через внешний API (XML-RPC, только стандартная библиотека).

Принципы:
  * CRM вторична: любой сбой Odoo логируется и НЕ ломает регистрацию или оплату;
  * функции вызываются из BackgroundTasks, то есть после ответа клиенту;
  * идемпотентность: клиент ищется по email, лид по имени, повторный вызов ничего не дублирует.
"""

import logging
import os
import xmlrpc.client
from functools import lru_cache

from app.core.config import settings

log = logging.getLogger("uvicorn.error")
TIMEOUT = 10  # секунд на один запрос: Odoo не должна подвешивать потоки магазина


class _TimeoutTransport(xmlrpc.client.Transport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = TIMEOUT
        return conn


def enabled() -> bool:
    return bool(settings.odoo_url)


class _Odoo:
    def __init__(self) -> None:
        base = settings.odoo_url.rstrip("/")
        self.db = settings.odoo_db
        self.common = xmlrpc.client.ServerProxy(f"{base}/xmlrpc/2/common", transport=_TimeoutTransport())
        self.models = xmlrpc.client.ServerProxy(f"{base}/xmlrpc/2/object", transport=_TimeoutTransport())
        self.uid = self.common.authenticate(self.db, settings.odoo_login, settings.odoo_admin_password, {})
        if not self.uid:
            raise RuntimeError("Odoo: не удалось войти (проверьте ODOO_LOGIN и ODOO_ADMIN_PASSWORD)")

    def call(self, model: str, method: str, *args, **kwargs):
        return self.models.execute_kw(self.db, self.uid, settings.odoo_admin_password, model, method, list(args), kwargs)


@lru_cache(maxsize=1)
def _client() -> _Odoo:
    return _Odoo()


def _safe(fn):
    """Сбой Odoo не должен ронять магазин. Сбросим кэш клиента, чтобы следующий вызов вошёл заново."""

    def wrapper(*a, **kw):
        if not enabled():
            return None
        try:
            return fn(*a, **kw)
        except Exception:
            _client.cache_clear()
            log.exception("Odoo: %s не выполнена", fn.__name__)
            return None

    wrapper.__name__ = fn.__name__
    return wrapper


def _partner_id(o: _Odoo, email: str, name: str) -> int:
    found = o.call("res.partner", "search", [["email", "=ilike", email]], limit=1)
    if found:
        return found[0]
    return o.call("res.partner", "create", {"name": name, "email": email})


@_safe
def sync_registration(email: str, name: str) -> None:
    """Новый пользователь: контакт + лид «Регистрация» на стадии New."""
    o = _client()
    partner = _partner_id(o, email, name)
    title = f"Регистрация: {name} <{email}>"
    if not o.call("crm.lead", "search", [["name", "=", title]], limit=1):
        o.call("crm.lead", "create", {"name": title, "partner_id": partner, "type": "opportunity"})
    log.info("Odoo: регистрация %s синхронизирована", email)


@_safe
def sync_paid_order(order_id: int, email: str, name: str, amount_cents: int, items: list[str]) -> None:
    """Оплаченный заказ: сделка на сумму заказа, сразу в статусе «Выиграна»."""
    o = _client()
    partner = _partner_id(o, email, name)
    title = f"Заказ #{order_id}"
    if o.call("crm.lead", "search", [["name", "=", title]], limit=1):
        return  # уже передан (Stripe мог прислать событие дважды)
    lead = o.call(
        "crm.lead", "create",
        {
            "name": title,
            "partner_id": partner,
            "type": "opportunity",
            "expected_revenue": amount_cents / 100,
            "description": "\n".join(items),
        },
    )
    o.call("crm.lead", "action_set_won", [lead])
    log.info("Odoo: заказ %s передан как выигранная сделка", order_id)
