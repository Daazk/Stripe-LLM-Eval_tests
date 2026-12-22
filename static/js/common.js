// Общие функции для всех страниц магазина.

// Ошибка из ответа сервера: detail это строка (наши ошибки) или список (валидация Pydantic, берём первую)
function apiError(status, data) {
  const message = typeof data.detail === "string" ? data.detail
    : Array.isArray(data.detail) && data.detail[0]?.msg ? data.detail[0].msg.replace(/^Value error, /, "")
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
  new Intl.NumberFormat("ru-RU", { style: "currency", currency: (currency || "usd").toUpperCase() }).format(cents / 100);

const STATUS = { pending: "Ожидает оплаты", paid: "Оплачен", failed: "Ошибка оплаты", expired: "Истёк" };

// textContent вместо innerHTML: данные из базы не выполнятся как HTML
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
const $ = (id) => document.getElementById(id);

// Всплывающее уведомление внизу экрана
function toast(message, kind = "") {
  const box = $("toasts");
  if (!box) return;
  const node = el("div", { className: `toast ${kind}`, textContent: message, role: "status" });
  box.append(node);
  setTimeout(() => {
    node.style.transition = "opacity .3s, transform .3s";
    node.style.opacity = "0";
    node.style.transform = "translateY(8px)";
    setTimeout(() => node.remove(), 320);
  }, kind === "error" ? 6000 : 3500);
}
// Без аргумента ничего не делает: старый код вызывает showError() для «очистки» ошибки
const showError = (e) => { if (e) toast(e.message || String(e), "error"); };

// Анимация появления блоков при прокрутке и счётчики в блоке «в цифрах»
function initReveal() {
  const nodes = document.querySelectorAll(".reveal");
  if (!("IntersectionObserver" in window)) return nodes.forEach((n) => n.classList.add("in-view"));
  const seen = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      entry.target.classList.add("in-view");
      seen.unobserve(entry.target);
      entry.target.querySelectorAll("[data-count]").forEach(countUp);
    }
  }, { threshold: 0.15 });
  nodes.forEach((n) => seen.observe(n));
}

function countUp(node) {
  const target = Number(node.dataset.count);
  if (!target || matchMedia("(prefers-reduced-motion: reduce)").matches) return (node.textContent = target);
  const started = performance.now();
  const tick = (now) => {
    const t = Math.min(1, (now - started) / 1400);
    node.textContent = Math.round(target * (1 - Math.pow(1 - t, 3)));
    if (t < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}
