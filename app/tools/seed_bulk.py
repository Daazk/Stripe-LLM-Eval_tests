"""Массовое создание тестовых пользователей, товаров и заказов (для проверки нагрузки, поиска, чата).

    docker compose exec api python -m app.tools.seed_bulk --users 1000 --products 500 --orders 5000
    docker compose exec api python -m app.tools.seed_bulk --clean      # удалить всё созданное скриптом

Как скрипт отличает свои записи от настоящих:
  * пользователи: email вида seed-u000001@example.com;
  * товары: название оканчивается на « · S00001» (название в БД уникально, поэтому номер нужен и так).
`--clean` удаляет только их. Настоящие пользователи, товары и заказы не затрагиваются.

Все тестовые пользователи получают ОДИН пароль (SEED_PASSWORD): хэш считается один раз, иначе argon2
(намеренно медленный) растянул бы создание тысяч пользователей на минуты. Это только для разработки.
Заказы создаются сразу в нужном статусе, без Stripe: оплата не проводилась.
Повторный запуск добавляет ещё записи (нумерация продолжается), а не дублирует прежние.
"""

import argparse
import random
import re
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import Integer, cast, delete, func, insert, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import hash_password
from app.models import Order, Product, User

SEED_PASSWORD = "SeedPass-12345"
USER_RE = r"^seed-u[0-9]+@example\.com$"
PRODUCT_RE = r" · S[0-9]{5,}$"
BATCH = 1000

FIRST = ["Алексей", "Мария", "Иван", "Анна", "Дмитрий", "Елена", "Сергей", "Ольга", "Андрей", "Наталья",
         "Михаил", "Татьяна", "Павел", "Юлия", "Николай", "Ирина", "Артём", "Светлана", "Кирилл", "Дарья"]
LAST = ["Иванов", "Смирнова", "Кузнецов", "Попова", "Соколов", "Лебедева", "Козлов", "Новикова", "Морозов",
        "Петрова", "Волков", "Соловьёва", "Васильев", "Зайцева", "Павлов", "Семёнова", "Голубев", "Виноградова"]

# (тип товара, минимальная цена, максимальная цена в центах, описание, категория)
KINDS = [
    ("Футболка", 1500, 2500, "Хлопок, принт с логотипом", "Одежда"),
    ("Худи", 4500, 7500, "Тёплое худи с вышивкой", "Одежда"),
    ("Кружка", 900, 1800, "Керамическая кружка, 350 мл", "Дом и подарки"),
    ("Книга", 2500, 5500, "Практическое руководство с примерами", "Книги и курсы"),
    ("Курс", 3000, 9900, "Видеоуроки и практические задания", "Книги и курсы"),
    ("Блокнот", 400, 1200, "120 листов, плотная бумага", "Канцелярия"),
    ("Набор стикеров", 300, 800, "Виниловые стикеры для ноутбука", "Канцелярия"),
    ("Наушники", 3000, 12000, "Шумоизоляция, складная конструкция", "Электроника"),
    ("Мышь", 1500, 6000, "Беспроводная, тихие клики", "Электроника"),
    ("Рюкзак", 4000, 9000, "Отделение для ноутбука 15 дюймов", "Аксессуары"),
    ("Плед", 1800, 3500, "Флис, мягкий и тёплый", "Дом и подарки"),
    ("Игрушка", 700, 2000, "Мягкая игрушка, 30 см", "Дом и подарки"),
    ("Подставка", 1500, 4500, "Алюминий, регулировка угла", "Электроника"),
    ("Коврик", 800, 2500, "Для мыши, нескользящая основа", "Электроника"),
]
THEMES = ["Python", "Rust", "Go", "Docker", "Kubernetes", "Linux", "Git", "SQL", "DevOps", "Vim", "Redis",
          "React", "FastAPI", "PostgreSQL", "AI", "Bash", "Java", "TypeScript", "Open Source", "Debug"]
VARIANTS = ["", "Pro", "Lite", "Classic", "Limited", "Mini", "XL", "Dark", "Retro", "Neon", "Eco", "Plus"]
STATUSES = ["paid", "pending", "expired", "failed"]
STATUS_WEIGHTS = [60, 20, 10, 10]


def next_index(db: Session, table_col, pattern: str, extract: str) -> int:
    """Следующий свободный номер: максимальный номер уже созданных скриптом записей + 1."""
    found = db.scalar(select(func.max(cast(func.substring(table_col, extract), Integer))).where(table_col.op("~")(pattern)))
    return (found or 0) + 1


def chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def make_users(start: int, count: int, password_hash: str, rng: random.Random) -> list[dict]:
    now = datetime.now(timezone.utc)
    rows = []
    for i in range(start, start + count):
        rows.append({
            "email": f"seed-u{i:06d}@example.com",
            "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            "password_hash": password_hash,
            "created_at": now - timedelta(days=rng.randint(0, 120), seconds=rng.randint(0, 86400)),
        })
    return rows


def make_products(start: int, count: int, rng: random.Random) -> list[dict]:
    rows = []
    for i in range(start, start + count):
        kind, low, high, desc, category = rng.choice(KINDS)
        theme = rng.choice(THEMES)
        variant = rng.choice(VARIANTS)
        name = " ".join(x for x in (kind, theme, variant) if x) + f" · S{i:05d}"
        # Цены вида X.90 / X.50 / X.00 выглядят правдоподобнее случайных центов
        price = max(50, rng.randint(low, high) // 10 * 10)
        rows.append({"name": name, "description": f"{desc}. Тема: {theme}.", "price_cents": price, "category": category})
    return rows


def make_orders(user_ids: list[int], products: list[tuple[int, int]], count: int, rng: random.Random) -> list[dict]:
    now = datetime.now(timezone.utc)
    rows = []
    for _ in range(count):
        product_id, price = rng.choice(products)
        quantity = rng.choices([1, 2, 3, 4, 5], weights=[60, 20, 10, 5, 5])[0]
        status = rng.choices(STATUSES, weights=STATUS_WEIGHTS)[0]
        created = now - timedelta(minutes=rng.randint(1, 90 * 24 * 60))
        rows.append({
            "user_id": rng.choice(user_ids),
            "product_id": product_id,
            "quantity": quantity,
            "amount_cents": price * quantity,
            "currency": settings.currency,
            "status": status,
            "created_at": created,
            "paid_at": created + timedelta(minutes=rng.randint(1, 30)) if status == "paid" else None,
        })
    return rows


def clean(db: Session) -> None:
    user_ids = db.scalars(select(User.id).where(User.email.op("~")(USER_RE))).all()
    orders = db.execute(delete(Order).where(Order.user_id.in_(user_ids))).rowcount if user_ids else 0
    # Сессии и диалоги пользователей удаляются каскадом (ON DELETE CASCADE)
    users = db.execute(delete(User).where(User.id.in_(user_ids))).rowcount if user_ids else 0
    # Товар, на который есть заказ настоящего пользователя, удалять нельзя (внешний ключ): оставляем
    used = select(Order.product_id).distinct()
    products = db.execute(delete(Product).where(Product.name.op("~")(PRODUCT_RE), Product.id.not_in(used))).rowcount
    left = db.scalar(select(func.count()).select_from(Product).where(Product.name.op("~")(PRODUCT_RE)))
    db.commit()
    print(f"Удалено: пользователей {users}, заказов {orders}, товаров {products}")
    if left:
        print(f"Осталось тестовых товаров: {left} (на них есть заказы настоящих пользователей)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--users", type=int, default=200)
    parser.add_argument("--products", type=int, default=300)
    parser.add_argument("--orders", type=int, default=1000, help="заказы случайных тестовых пользователей на случайные товары")
    parser.add_argument("--seed", type=int, help="число для воспроизводимости случайных данных")
    parser.add_argument("--clean", action="store_true", help="удалить всё, что создано этим скриптом")
    parser.add_argument("--force", action="store_true", help="разрешить запуск при BASE_URL с https (похоже на боевой сервер)")
    args = parser.parse_args()

    if settings.base_url.startswith("https://") and not args.force:
        sys.exit("BASE_URL начинается с https://: похоже на боевой сервер. Если вы уверены, добавьте --force.")
    for name in ("users", "products", "orders"):
        if getattr(args, name) < 0 or getattr(args, name) > 200_000:
            sys.exit(f"--{name}: допустимо от 0 до 200000")

    with SessionLocal() as db:
        if args.clean:
            clean(db)
            return

        rng = random.Random(args.seed)
        u_start = next_index(db, User.email, USER_RE, r"seed-u([0-9]+)@")
        p_start = next_index(db, Product.name, PRODUCT_RE, r"S([0-9]+)$")

        new_user_ids: list[int] = []
        if args.users:
            password_hash = hash_password(SEED_PASSWORD)  # один раз на всех
            for part in chunks(make_users(u_start, args.users, password_hash, rng), BATCH):
                new_user_ids += db.scalars(insert(User).returning(User.id), part).all()
        if args.products:
            for part in chunks(make_products(p_start, args.products, rng), BATCH):
                db.execute(insert(Product), part)

        orders_made = 0
        if args.orders:
            # Заказы строим по ВСЕМ тестовым пользователям (и прежним запускам), а товары берём любые из каталога
            user_ids = db.scalars(select(User.id).where(User.email.op("~")(USER_RE))).all()
            products = [(p.id, p.price_cents) for p in db.execute(select(Product.id, Product.price_cents))]
            if not user_ids or not products:
                print("Заказы пропущены: нет тестовых пользователей или товаров")
            else:
                for part in chunks(make_orders(user_ids, products, args.orders, rng), BATCH):
                    db.execute(insert(Order), part)
                orders_made = args.orders
        db.commit()

        total = {
            "users": db.scalar(select(func.count()).select_from(User)),
            "products": db.scalar(select(func.count()).select_from(Product)),
            "orders": db.scalar(select(func.count()).select_from(Order)),
        }
    print(f"Создано: пользователей {len(new_user_ids)}, товаров {args.products}, заказов {orders_made}")
    print(f"Теперь в БД: пользователей {total['users']}, товаров {total['products']}, заказов {total['orders']}")
    if args.users:
        print(f"Вход под тестовым пользователем: seed-u{u_start:06d}@example.com / {SEED_PASSWORD}")


if __name__ == "__main__":
    main()
