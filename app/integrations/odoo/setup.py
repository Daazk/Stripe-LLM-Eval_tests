"""Первичная настройка CRM в Odoo: русские стадии и теги. Безопасно запускать повторно.

    docker compose exec api python -m app.integrations.odoo.setup
"""

from app.integrations.odoo.crm import _client

STAGES = {1: "Новый", 2: "Квалифицирован", 3: "Предложение", 4: "Выигран"}
TAGS = ["Сайт", "Чат", "Регистрация", "Заказ", "Крупный заказ", "Опт"]


def main() -> None:
    o = _client()
    for stage_id, name in STAGES.items():
        # Название переводимое: пишем и в английский источник, и в русский перевод, чтобы не зависеть от языка пользователя
        for lang in ("en_US", "ru_RU"):
            o.call("crm.stage", "write", [stage_id], {"name": name}, context={"lang": lang})
    for tag in TAGS:
        if not o.call("crm.tag", "search", [["name", "=", tag]], limit=1):
            o.call("crm.tag", "create", {"name": tag})
    print("Стадии:", [s["name"] for s in o.call("crm.stage", "search_read", [], fields=["name"], order="sequence")])
    print("Теги:", [t["name"] for t in o.call("crm.tag", "search_read", [], fields=["name"])])


if __name__ == "__main__":
    main()
