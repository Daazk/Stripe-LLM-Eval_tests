"""Шаги отправки оптовой заявки в Odoo 18 (XML-RPC): контакт, товары, opportunity, quotation, активность.

Каждый шаг идемпотентен: сначала ищет запись, которую мог создать предыдущий (оборвавшийся) запуск, и только
потом создаёт новую. Поиск идёт по меткам, которые мы сами ставим: email контакта, название сделки «Опт WS-00042…»,
client_order_ref = «WS-00042» у предложения, заголовок активности, артикул (default_code) у товара.

Ошибки делятся на два класса (от этого зависит, повторять ли отправку):
  * TransientError: сеть, таймаут, HTTP 429 и 5xx, блокировки БД Odoo. Повторяем с растущей паузой;
  * PermanentError: данные или настройки (неизвестный артикул, отказ в доступе, неверный пароль, прочие 4xx и
    исключения Odoo). Повтор ничего не изменит, заявка сразу получает статус failed.
"""

import html
import http.client
import logging
import xmlrpc.client

from app.core.config import settings
from app.models.wholesale import WholesaleRequest
from app.services.odoo import _TimeoutTransport

log = logging.getLogger("uvicorn.error")

TAG_NAMES = ("Опт", "Сайт")
# Признаки временных сбоев БД внутри Odoo: такую операцию имеет смысл повторить
_TRANSIENT_FAULT_MARKERS = ("could not serialize", "deadlock detected", "concurrent update", "connection", "timeout", "too many clients")


class OdooError(Exception):
    pass


class TransientError(OdooError):
    """Временный сбой: повторить позже."""


class PermanentError(OdooError):
    """Ошибка данных или настроек: повтор бесполезен."""


class UnknownProduct(PermanentError):
    """Артикул не найден в Odoo (и создавать товар нельзя) или у товара нет артикула."""


class OdooDisabled(OdooError):
    """ODOO_URL пуст: интеграция выключена. Заявка ждёт, попытки не тратятся."""


def enabled() -> bool:
    return bool(settings.odoo_url)


class OdooClient:
    """Тонкая обёртка над execute_kw, которая переводит ошибки транспорта в Transient/Permanent."""

    def __init__(self) -> None:
        if not enabled():
            raise OdooDisabled("ODOO_URL не задан: интеграция с Odoo выключена")
        base = settings.odoo_url.rstrip("/")
        self.db = settings.odoo_db
        self._common = xmlrpc.client.ServerProxy(f"{base}/xmlrpc/2/common", transport=_TimeoutTransport())
        self._models = xmlrpc.client.ServerProxy(f"{base}/xmlrpc/2/object", transport=_TimeoutTransport())
        self.uid = self._guard(lambda: self._common.authenticate(self.db, settings.odoo_login, settings.odoo_admin_password, {}))
        if not self.uid:
            raise PermanentError("Odoo: не удалось войти (проверьте ODOO_LOGIN и ODOO_ADMIN_PASSWORD)")

    @staticmethod
    def _guard(fn):
        try:
            return fn()
        except xmlrpc.client.ProtocolError as e:
            # Ответ с HTTP-кодом ошибки: 429 и 5xx временные, остальные 4xx (404 неверный адрес, 403) нет
            if e.errcode == 429 or e.errcode >= 500:
                raise TransientError(f"Odoo HTTP {e.errcode}") from e
            raise PermanentError(f"Odoo HTTP {e.errcode}: {e.errmsg}") from e
        except xmlrpc.client.Fault as e:
            text = str(e.faultString)
            if any(m in text.lower() for m in _TRANSIENT_FAULT_MARKERS):
                raise TransientError(f"Odoo временно отказала: {text.strip().splitlines()[-1][:300]}") from e
            raise PermanentError(f"Odoo отклонила запрос: {text.strip().splitlines()[-1][:300]}") from e
        except (OSError, http.client.HTTPException, xmlrpc.client.ResponseError) as e:
            # OSError включает ConnectionRefusedError, socket.timeout, обрыв соединения, DNS
            raise TransientError(f"Odoo недоступна: {type(e).__name__}: {e}") from e

    def call(self, model: str, method: str, *args, **kwargs):
        return self._guard(
            lambda: self._models.execute_kw(self.db, self.uid, settings.odoo_admin_password, model, method, list(args), kwargs)
        )


# --- Вспомогательное ---------------------------------------------------------------------------

def _like_escape(value: str) -> str:
    """Для оператора =ilike: % и _ в email (например, john_doe@x) должны искаться как обычные символы."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _money(cents: int) -> float:
    return round(cents / 100, 2)


def _html_description(req: WholesaleRequest) -> str:
    rows = "".join(
        f"<li>{html.escape(i.sku or '—')} · {html.escape(i.name)} × {i.quantity} по {_money(i.unit_price_cents):.2f}</li>"
        for i in req.items
    )
    comment = html.escape(req.comment).replace("\n", "<br/>") if req.comment else "—"
    return (
        f"<p>Оптовая заявка {req.number} с сайта.</p>"
        f"<p>Контакт: {html.escape(req.name)}, {html.escape(req.email)}, {html.escape(req.phone)}"
        f"{', ' + html.escape(req.company) if req.company else ''}</p>"
        f"<ul>{rows}</ul><p>Комментарий клиента: {comment}</p>"
    )


def lead_title(req: WholesaleRequest) -> str:
    return f"Опт {req.number}: {req.company or req.name}"[:200]


def activity_summary(req: WholesaleRequest) -> str:
    return f"Обработать оптовую заявку {req.number}"


# --- Шаги ---------------------------------------------------------------------------------------

def ensure_partner(o: OdooClient, req: WholesaleRequest) -> int:
    found = o.call("res.partner", "search", [["email", "=ilike", _like_escape(req.email)]], limit=1, order="id")
    if found:
        return found[0]
    vals = {"name": req.name, "email": req.email, "phone": req.phone}
    if req.company:
        vals["company_name"] = req.company
    return o.call("res.partner", "create", vals)


def _ensure_tags(o: OdooClient) -> list[int]:
    ids = []
    for name in TAG_NAMES:
        found = o.call("crm.tag", "search", [["name", "=", name]], limit=1)
        ids.append(found[0] if found else o.call("crm.tag", "create", {"name": name}))
    return ids


def ensure_lead(o: OdooClient, req: WholesaleRequest) -> int:
    title = lead_title(req)
    found = o.call("crm.lead", "search", [["name", "=", title], ["type", "=", "opportunity"]], limit=1)
    if found:
        return found[0]
    return o.call("crm.lead", "create", {
        "name": title,
        "type": "opportunity",
        "partner_id": req.odoo_partner_id,
        "contact_name": req.name,
        "partner_name": req.company or False,
        "email_from": req.email,
        "phone": req.phone,
        "expected_revenue": _money(req.total_cents),
        "description": _html_description(req),
        "tag_ids": [(6, 0, _ensure_tags(o))],
    })


def resolve_product(o: OdooClient, sku: str | None, name: str, unit_price_cents: int, autocreate: bool | None = None) -> int:
    """product.product по артикулу. Нет такого: создаём из каталога магазина (если разрешено настройкой)."""
    if not sku:
        raise UnknownProduct(f"У товара «{name}» нет артикула")
    ctx = {"active_test": False}  # видеть и архивные товары: иначе создали бы дубль
    found = o.call("product.product", "search_read", [["default_code", "=", sku]], fields=["id", "active"], limit=1, context=ctx)
    if found:
        if not found[0]["active"]:
            raise UnknownProduct(f"Товар с артикулом {sku} архивирован в Odoo")
        return found[0]["id"]
    if not (settings.wholesale_autocreate_products if autocreate is None else autocreate):
        raise UnknownProduct(f"Артикул {sku} не найден в Odoo")
    o.call("product.template", "create", {
        "name": name, "default_code": sku, "list_price": _money(unit_price_cents),
        "type": "consu", "sale_ok": True, "purchase_ok": False,
    })
    created = o.call("product.product", "search", [["default_code", "=", sku]], limit=1)
    if not created:
        raise PermanentError(f"Товар {sku} создан, но не найден в Odoo")
    return created[0]


def ensure_quotation(o: OdooClient, req: WholesaleRequest) -> int:
    ref = req.number
    found = o.call("sale.order", "search", [["client_order_ref", "=", ref]], limit=1)
    if found:
        return found[0]
    lines = [
        (0, 0, {"product_id": i.odoo_product_id, "product_uom_qty": i.quantity, "price_unit": _money(i.unit_price_cents)})
        for i in req.items
    ]
    # Создаётся сразу с позициями одной операцией: частично заполненного предложения не бывает. Состояние draft = черновик
    return o.call("sale.order", "create", {
        "partner_id": req.odoo_partner_id,
        "opportunity_id": req.odoo_lead_id,
        "client_order_ref": ref,
        "origin": f"Сайт, оптовая заявка {ref}",
        "order_line": lines,
    })


def ensure_activity(o: OdooClient, req: WholesaleRequest) -> int:
    summary = activity_summary(req)
    domain = [["res_model", "=", "crm.lead"], ["res_id", "=", req.odoo_lead_id], ["summary", "=", summary]]
    found = o.call("mail.activity", "search", domain, limit=1)
    if found:
        return found[0]
    model_id = o.call("ir.model", "search", [["model", "=", "crm.lead"]], limit=1)[0]
    type_id = o.call("ir.model.data", "check_object_reference", "mail", "mail_activity_data_todo")[1]
    return o.call("mail.activity", "create", {
        "res_model_id": model_id, "res_id": req.odoo_lead_id, "activity_type_id": type_id,
        "summary": summary, "note": f"<p>Проверьте предложение и свяжитесь с клиентом: {html.escape(req.email)}, {html.escape(req.phone)}</p>",
    })


def sync_catalog() -> None:
    """Создать в Odoo все активные товары магазина (по артикулу). Безопасно запускать повторно:
    docker compose exec api python -m app.services.odoo_wholesale"""
    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.models import Product

    o = OdooClient()
    with SessionLocal() as db:
        for p in db.scalars(select(Product).where(Product.is_active).order_by(Product.id)):
            if not p.sku:
                print(f"пропуск без артикула: {p.name}")
                continue
            print(p.sku, resolve_product(o, p.sku, p.name, p.price_cents, autocreate=True))


if __name__ == "__main__":
    sync_catalog()
