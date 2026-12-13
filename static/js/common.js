// Ошибка из ответа сервера: detail это строка (наши ошибки) или список (валидация Pydantic, берём первую)
function apiError(status, data) {
  const message = typeof data.detail === "string" ? data.detail
    : Array.isArray(data.detail) && data.detail[0]?.msg ? data.detail[0].msg
    : `Ошибка ${status}`;
  return Object.assign(new Error(message), { status });
}

async function api(path, options = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw apiError(res.status, data);
  return data;
}

// POST, на который сервер отвечает потоком: одна строка = один JSON-объект (NDJSON).
// onEvent вызывается для каждого события по мере прихода; если он бросит исключение, чтение прервётся.
async function apiStream(path, body, onEvent) {
  const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw apiError(res.status, await res.json().catch(() => ({})));
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }); // stream: символ может быть разрезан между кусками
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (line) onEvent(JSON.parse(line));
    }
  }
}

const money = (cents, currency) =>
  new Intl.NumberFormat("ru-RU", { style: "currency", currency: currency.toUpperCase() }).format(cents / 100);

const STATUS = { pending: "Ожидает оплаты", paid: "Оплачен", failed: "Ошибка", expired: "Истёк" };

// textContent вместо innerHTML: данные из базы не выполнятся как HTML
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
