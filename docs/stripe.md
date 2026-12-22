# Stripe (оплата)

**Зачем:** принимает карту. Данные карты **никогда не попадают к нам**: покупатель платит на странице Stripe Checkout.

Режим: только тестовый (`STRIPE_SECRET_KEY` начинается с `sk_test_`). Тестовая карта `4242 4242 4242 4242`.

## Как идёт оплата
1. Покупатель жмёт «Оплатить» → `POST /api/checkout` (один товар) или `POST /api/cart/checkout` (корзина).
2. Сервер создаёт заказ `pending`, цены берёт **из БД** (не от клиента) и создаёт сессию Stripe Checkout → отдаёт ссылку.
3. Покупатель платит на `checkout.stripe.com`.
4. Stripe шлёт событие на `POST /api/stripe/webhook`. Подпись проверяется секретом `STRIPE_WEBHOOK_SECRET`; по событию заказ становится `paid` (`failed`, `expired`).
5. Не оплатил — «Оплатить» повторно: `POST /api/orders/{id}/pay`.

Статус заказа меняет **только вебхук**, а не страница «успех».

| События | Результат |
|---|---|
| `checkout.session.completed`, `…async_payment_succeeded` | `paid` |
| `…async_payment_failed` | `failed` |
| `checkout.session.expired` | заказ `pending` помечается просроченным |

Код: `app/services/checkout.py` (логика), `app/api/checkout.py`, `app/api/cart.py`, `app/api/webhooks.py`, `app/integrations/stripe/client.py` (запросы к Stripe), `app/integrations/stripe/events.py` (смена статуса).

## Как запустить локально
```bash
docker compose up -d                  # контейнер stripe пересылает вебхуки в api
docker compose logs stripe            # тут строка «webhook signing secret is whsec_…» → в .env
docker compose exec stripe stripe trigger checkout.session.completed   # проверка
```
Не запускайте одновременно контейнер `stripe` и `stripe listen` на хосте: события придут дважды.
