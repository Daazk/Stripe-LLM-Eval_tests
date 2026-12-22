"""Клиент Odoo 18 (XML-RPC) для оптовых заявок и классификация его ошибок.

Ошибки делятся на два класса (от этого зависит, повторять ли отправку):
  * TransientError: сеть, таймаут, HTTP 429 и 5xx, блокировки БД Odoo. Повторяем с растущей паузой;
  * PermanentError: данные или настройки (неизвестный артикул, отказ в доступе, неверный пароль, прочие 4xx и
    исключения Odoo). Повтор ничего не изменит, заявка сразу получает статус failed.
"""

import http.client
import xmlrpc.client

from app.core.config import settings

TIMEOUT = 10  # секунд на один запрос: Odoo не должна подвешивать потоки магазина


class TimeoutTransport(xmlrpc.client.Transport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = TIMEOUT
        return conn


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
        self._common = xmlrpc.client.ServerProxy(f"{base}/xmlrpc/2/common", transport=TimeoutTransport())
        self._models = xmlrpc.client.ServerProxy(f"{base}/xmlrpc/2/object", transport=TimeoutTransport())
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
