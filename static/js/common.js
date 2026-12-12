async function api(path, options = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    // detail: строка (наши ошибки) или список (ошибки валидации Pydantic, берём первую)
    const message = typeof data.detail === "string" ? data.detail
      : Array.isArray(data.detail) && data.detail[0]?.msg ? data.detail[0].msg
      : `Ошибка ${res.status}`;
    throw Object.assign(new Error(message), { status: res.status });
  }
  return data;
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
