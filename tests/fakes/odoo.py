"""Минимальная имитация Odoo для тестов: хранит записи в памяти, умеет ломаться по заказу."""

import itertools

from app.integrations.odoo.client import OdooClient, TransientError


class FakeOdoo(OdooClient):
    def __init__(self):  # не вызываем настоящий __init__: сети нет
        self.uid = 1
        self.db = {m: {} for m in ("res.partner", "crm.tag", "crm.lead", "product.product", "sale.order", "mail.activity")}
        self.ids = itertools.count(100)
        self.calls: list[tuple[str, str]] = []
        self.failures: dict[tuple[str, str], list[Exception]] = {}  # (model, method) -> ошибки по очереди

    def fail(self, model, method, *errors):
        self.failures[(model, method)] = list(errors)

    def count(self, model):
        return len(self.db[model])

    def _match(self, rec, domain):
        for field, op, value in domain:
            have = rec.get(field)
            if op == "=":
                ok = have == value
            elif op == "=ilike":
                ok = isinstance(have, str) and have.lower() == value.replace("\\_", "_").replace("\\%", "%").replace("\\\\", "\\").lower()
            else:
                raise NotImplementedError(op)
            if not ok:
                return False
        return True

    def call(self, model, method, *args, **kw):
        self.calls.append((model, method))
        queue = self.failures.get((model, method))
        if queue:
            raise queue.pop(0)
        if model == "ir.model":
            return [7]
        if model == "ir.model.data":
            return ("ir.model", 9)
        if model == "product.template" and method == "create":
            pid = next(self.ids)
            self.db["product.product"][pid] = {"id": pid, "active": True, **{k: v for k, v in args[0].items()}}
            return pid
        table = self.db[model]
        if method in ("search", "search_read"):
            hits = [r for r in table.values() if self._match(r, args[0])]
            hits = hits[: kw.get("limit") or None]
            return [r["id"] for r in hits] if method == "search" else [{"id": r["id"], "active": r.get("active", True)} for r in hits]
        if method == "action_set_won":
            for rid in args[0]:
                table[rid]["won"] = True
            return True
        if method == "create":
            rid = next(self.ids)
            table[rid] = {"id": rid, **args[0]}
            if model == "mail.activity":  # в Odoo res_model вычисляется из res_model_id
                table[rid]["res_model"] = "crm.lead"
            return rid
        raise NotImplementedError((model, method))


def down():
    return TransientError("Odoo недоступна: ConnectionRefusedError")
