// Оптовая заявка: выбор товаров, контакты, отправка. Оплаты здесь нет.
// Цены на странице только для показа: сервер берёт товары и цены из своей базы и ничего от клиента не принимает.
// Зависит от app.js (openModal, closeModal, user, cart) и common.js (api, el, $, money).
const ws = {
  lines: new Map(), // product_id -> { product, quantity }
  config: { min_total_quantity: 20, max_line_quantity: 10000, max_lines: 50 },
  key: "",
  sending: false,
  searchSeq: 0,
};
const wsEmailRe = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const wsPhoneRe = /^\+?[0-9][0-9 ()\-]{4,28}[0-9]$/;

const wsNewKey = () => (crypto.randomUUID ? crypto.randomUUID() : `k${Date.now()}${Math.random().toString(36).slice(2)}${"0".repeat(8)}`);
const wsUnits = () => [...ws.lines.values()].reduce((n, l) => n + l.quantity, 0);
const wsCurrency = () => [...ws.lines.values()][0]?.product.currency || cart.currency || "usd";

// items: [{ product: {id, name, sku, price_cents, currency}, quantity }]
async function openWholesale(items = []) {
  ws.lines.clear();
  for (const { product, quantity } of items) wsAdd(product, quantity);
  ws.key = wsNewKey(); // один ключ на открытие формы: повторная отправка той же заявки не создаст дубль
  ws.sending = false;
  $("ws-done").hidden = true;
  $("ws-form").hidden = false;
  $("ws-error").textContent = "";
  $("ws-search").value = "";
  $("ws-results").hidden = true;
  $("ws-submit").disabled = false;
  $("ws-consent").checked = false;
  if (user) { $("ws-name").value ||= user.name; $("ws-email").value ||= user.email; }
  wsRender();
  openModal($("ws-modal"));
  try { ws.config = await api("/api/wholesale/config"); wsRender(); } catch (e) { /* значения по умолчанию */ }
}

function wsAdd(product, quantity = 1) {
  const line = ws.lines.get(product.id);
  if (line) line.quantity = Math.min(ws.config.max_line_quantity, line.quantity + quantity);
  else ws.lines.set(product.id, { product, quantity: Math.min(ws.config.max_line_quantity, Math.max(1, quantity)) });
}

function wsRender() {
  const min = ws.config.min_total_quantity;
  $("ws-sub").textContent = `Минимальный объём заявки: ${min} шт. Оплата не нужна: менеджер подготовит предложение и свяжется с вами.`;
  const box = $("ws-lines");
  if (!ws.lines.size) {
    box.replaceChildren(el("p", { className: "muted ws-empty", textContent: "Добавьте товары через поиск выше." }));
  } else {
    box.replaceChildren(...[...ws.lines.values()].map(wsLineNode));
  }
  const units = wsUnits();
  const sum = [...ws.lines.values()].reduce((n, l) => n + l.quantity * l.product.price_cents, 0);
  const short = units < min;
  $("ws-total").replaceChildren(
    el("span", { className: short && ws.lines.size ? "ws-short" : "", textContent: `Всего: ${units} шт.${short && ws.lines.size ? ` (нужно ещё ${min - units})` : ""}` }),
    el("strong", { className: "price", textContent: money(sum, wsCurrency()) }),
  );
}

function wsLineNode({ product, quantity }) {
  const input = el("input", { className: "field ws-qty", type: "number", min: "1", max: String(ws.config.max_line_quantity), step: "1", value: String(quantity), inputMode: "numeric", ariaLabel: `Количество: ${product.name}` });
  // По вводу только пересчитываем итоги, не перерисовывая строки: иначе поле теряет фокус на каждой цифре
  input.oninput = () => {
    const n = Math.floor(Number(input.value));
    ws.lines.get(product.id).quantity = Number.isFinite(n) && n >= 1 ? Math.min(n, ws.config.max_line_quantity) : 0;
    wsRenderTotalOnly();
    sum.textContent = money(ws.lines.get(product.id).quantity * product.price_cents, product.currency);
  };
  input.onchange = () => { if (!ws.lines.get(product.id).quantity) ws.lines.get(product.id).quantity = 1; wsRender(); };
  const remove = el("button", { className: "cart-remove", type: "button", textContent: "Убрать", ariaLabel: `Убрать: ${product.name}` });
  remove.onclick = () => { ws.lines.delete(product.id); wsRender(); };
  const sum = el("span", { className: "sum", textContent: money(quantity * product.price_cents, product.currency) });
  return el("div", { className: "ws-line" },
    el("div", { className: "ws-line-name" },
      el("strong", { textContent: product.name }),
      el("small", { className: "muted", textContent: `${product.sku || ""}${product.sku ? " · " : ""}${money(product.price_cents, product.currency)} за шт.` })),
    el("div", { className: "ws-line-ctl" }, input, sum, remove));
}

function wsRenderTotalOnly() {
  const units = wsUnits();
  const min = ws.config.min_total_quantity;
  const sum = [...ws.lines.values()].reduce((n, l) => n + l.quantity * l.product.price_cents, 0);
  const short = units < min;
  $("ws-total").replaceChildren(
    el("span", { className: short ? "ws-short" : "", textContent: `Всего: ${units} шт.${short ? ` (нужно ещё ${min - units})` : ""}` }),
    el("strong", { className: "price", textContent: money(sum, wsCurrency()) }),
  );
}

// --- Поиск товара ----------------------------------------------------------------------------
let wsTimer = null;
$("ws-search").addEventListener("input", () => {
  clearTimeout(wsTimer);
  const q = $("ws-search").value.trim();
  if (!q) { $("ws-results").hidden = true; return; }
  wsTimer = setTimeout(async () => {
    const seq = ++ws.searchSeq; // устаревший ответ (пользователь уже ввёл другое) игнорируем
    try {
      const page = await api(`/api/products?q=${encodeURIComponent(q)}&page_size=8&sort=name`);
      if (seq !== ws.searchSeq) return;
      const box = $("ws-results");
      box.replaceChildren(...(page.items.length ? page.items.map((p) => {
        const b = el("button", { type: "button", className: "ws-result", role: "option" },
          el("span", { textContent: p.name }), el("small", { className: "muted", textContent: `${p.sku || ""} · ${money(p.price_cents, p.currency)}` }));
        b.onclick = () => {
          if (!ws.lines.has(p.id) && ws.lines.size >= ws.config.max_lines) return showError(new Error(`Не больше ${ws.config.max_lines} разных товаров в заявке`));
          wsAdd(p, ws.lines.size ? 1 : ws.config.min_total_quantity); // первую строку сразу ставим в минимальный объём
          $("ws-search").value = ""; box.hidden = true; wsRender();
        };
        return b;
      }) : [el("p", { className: "muted ws-none", textContent: "Ничего не найдено" })]));
      box.hidden = false;
    } catch (e) { showError(e); }
  }, 250);
});
document.addEventListener("click", (e) => { if (!e.target.closest(".ws-search")) $("ws-results").hidden = true; });

// --- Отправка --------------------------------------------------------------------------------
function wsValidate() {
  const v = (id) => $(id).value.trim();
  if (!ws.lines.size) return "Добавьте хотя бы один товар";
  if ([...ws.lines.values()].some((l) => l.quantity < 1)) return "Укажите количество у каждого товара";
  const min = ws.config.min_total_quantity;
  if (wsUnits() < min) return `Минимальный объём заявки: ${min} шт. Сейчас: ${wsUnits()}`;
  if (!v("ws-name")) { $("ws-name").focus(); return "Укажите имя"; }
  if (!wsEmailRe.test(v("ws-email"))) { $("ws-email").focus(); return "Проверьте адрес email"; }
  if (!wsPhoneRe.test(v("ws-phone"))) { $("ws-phone").focus(); return "Укажите телефон в формате +7 900 123-45-67"; }
  if (!$("ws-consent").checked) { $("ws-consent").focus(); return "Нужно согласие на обработку персональных данных"; }
  return "";
}

$("ws-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (ws.sending) return; // защита от двойной отправки
  const problem = wsValidate();
  $("ws-error").textContent = problem;
  if (problem) return;
  ws.sending = true;
  const button = $("ws-submit");
  button.disabled = true;
  button.textContent = "Отправляем…";
  try {
    const result = await api("/api/wholesale", {
      method: "POST",
      body: JSON.stringify({
        idempotency_key: ws.key,
        name: $("ws-name").value, company: $("ws-company").value, email: $("ws-email").value,
        phone: $("ws-phone").value, comment: $("ws-comment").value, consent: $("ws-consent").checked,
        website: $("ws-website").value,
        items: [...ws.lines.entries()].map(([product_id, l]) => ({ product_id, quantity: l.quantity })),
      }),
    });
    $("ws-done-number").textContent = `Номер заявки: ${result.number}`;
    $("ws-form").hidden = true;
    $("ws-done").hidden = false;
    $("ws-done").querySelector("button").focus();
    ws.lines.clear();
    ws.key = wsNewKey();
  } catch (err) {
    let message = err.message;
    if (err.status === 422 && /email/i.test(message)) message = "Проверьте адрес email";
    else if (err.status === 429) message = "Слишком много заявок. Попробуйте позже.";
    else if (!err.status) message = "Нет связи с сервером. Нажмите «Отправить» ещё раз: повторная отправка не создаст дубль.";
    $("ws-error").textContent = message;
  } finally {
    ws.sending = false;
    button.disabled = false;
    button.textContent = "Отправить заявку";
  }
});
$("ws-done").querySelectorAll("[data-close]").forEach((b) => (b.onclick = () => closeModal($("ws-modal"))));

// Из корзины: переносим товары (цены и количество уточнит сервер по своей базе)
$("cart-wholesale").onclick = () => {
  closeModal($("cart-modal"));
  openWholesale(cart.items.map((i) => ({
    product: { id: i.product_id, name: i.name, sku: i.sku || "", price_cents: i.unit_price_cents, currency: cart.currency },
    quantity: i.quantity,
  })));
};
