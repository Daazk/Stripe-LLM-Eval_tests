// Попадание на эту страницу НЕ доказывает оплату: адрес можно открыть вручную.
// Поэтому только спрашиваем у своего сервера статус, который выставил webhook.
const sessionId = new URLSearchParams(location.search).get("session_id") || "";
const title = $("title");
const details = $("details");
const ICON_OK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path class="draw" d="m5 12.5 4.5 4.5L19 7.5"/></svg>';
const ICON_BAD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>';

function setState(kind, heading) {
  const ico = $("ico");
  ico.className = `result-ico ${kind === "ok" ? "" : "bad"}`;
  ico.innerHTML = kind === "ok" ? ICON_OK : ICON_BAD; // статичные иконки из этого файла
  title.textContent = heading;
}

async function poll(attempt = 0) {
  try {
    const o = await api(`/api/orders/by-session/${encodeURIComponent(sessionId)}`);
    const list = o.items.map((i) => (i.quantity > 1 ? `${i.product_name} × ${i.quantity}` : i.product_name)).join(", ");
    details.textContent = `Заказ №${o.id}: ${list}. Сумма ${money(o.amount_cents, o.currency)}. Статус: ${STATUS[o.status]}.`;
    if (o.status === "paid") return setState("ok", "Спасибо, оплата получена");
    if (o.status !== "pending") return setState("bad", "Оплата не прошла");
  } catch (e) {
    details.textContent = e.message;
    if (e.status === 401) return setState("bad", "Войдите в аккаунт, чтобы увидеть заказ");
    if (e.status === 404) return setState("bad", "Заказ не найден");
  }
  if (attempt < 20) return setTimeout(() => poll(attempt + 1), 1500);
  title.textContent = "Подтверждение ещё не пришло";
  details.textContent += " Проверьте, запущен ли stripe listen, или обновите страницу чуть позже.";
}
poll();
