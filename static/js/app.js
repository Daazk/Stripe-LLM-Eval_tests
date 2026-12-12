const $ = (id) => document.getElementById(id);
let user = null; // кто вошёл, определяет сервер по cookie-сессии, а не браузер

let registering = false;
const showError = (e) => ($("error").textContent = e ? e.message : "");

function renderUser() {
  $("login-form").hidden = !!user || registering;
  $("register-form").hidden = !!user || !registering;
  $("user-info").hidden = !user;
  $("user-label").textContent = user ? `${user.name} (${user.email})` : "";
  document.dispatchEvent(new CustomEvent("userchange")); // чат показывается только после входа
}

async function loadProducts() {
  const products = await api("/api/products");
  $("products").replaceChildren(...products.map((p) => {
    const qty = el("input", { type: "number", min: 1, max: 10, value: 1 });
    const buy = el("button", { textContent: "Купить" });
    buy.onclick = () => checkout(p.id, Number(qty.value), buy);
    return el("div", { className: "card" },
      el("h3", { textContent: p.name }),
      el("p", { textContent: p.description }),
      el("strong", { textContent: money(p.price_cents, p.currency) }),
      el("div", { className: "row" }, qty, buy));
  }));
}

async function checkout(productId, quantity, button) {
  showError();
  if (!user) return showError(new Error("Сначала войдите в аккаунт"));
  button.disabled = true;
  try {
    const { checkout_url } = await api("/api/checkout", {
      method: "POST",
      body: JSON.stringify({ product_id: productId, quantity }),
    });
    window.location.href = checkout_url; // уходим на страницу оплаты Stripe
  } catch (e) {
    showError(e);
    button.disabled = false;
    loadOrders().catch(showError);
  }
}

async function payOrder(orderId, button) {
  showError();
  button.disabled = true;
  try {
    const { checkout_url } = await api(`/api/orders/${orderId}/pay`, { method: "POST" });
    window.location.href = checkout_url;
  } catch (e) {
    showError(e);
    button.disabled = false;
    loadOrders().catch(showError);
  }
}

function payButton(order) {
  if (order.status !== "pending") return "";
  const button = el("button", { textContent: "Оплатить" });
  button.onclick = () => payOrder(order.id, button);
  return button;
}

async function loadOrders() {
  const orders = user ? await api("/api/orders") : [];
  $("orders").replaceChildren(...orders.map((o) =>
    el("tr", {},
      el("td", { textContent: o.id }),
      el("td", { textContent: o.product_name }),
      el("td", { textContent: o.quantity }),
      el("td", { textContent: money(o.amount_cents, o.currency) }),
      el("td", {}, el("span", { className: `status ${o.status}`, textContent: STATUS[o.status] })),
      el("td", {}, payButton(o)))));
}

async function authenticate(path, payload) {
  showError();
  try {
    user = await api(path, { method: "POST", body: JSON.stringify(payload) });
    renderUser();
    await loadOrders();
  } catch (e) { showError(e); }
}

$("login-form").onsubmit = (event) => {
  event.preventDefault();
  authenticate("/api/auth/login", { email: $("login-email").value, password: $("login-password").value });
  $("login-password").value = "";
};

$("register-form").onsubmit = (event) => {
  event.preventDefault();
  authenticate("/api/auth/register", {
    name: $("reg-name").value, email: $("reg-email").value, password: $("reg-password").value,
  });
  $("reg-password").value = "";
};

$("show-register").onclick = () => { registering = true; showError(); renderUser(); };
$("show-login").onclick = () => { registering = false; showError(); renderUser(); };

$("logout").onclick = async () => {
  await api("/api/auth/logout", { method: "POST" }).catch(showError); // сервер удаляет сессию
  user = null;
  renderUser();
  loadOrders();
};
$("refresh").onclick = () => loadOrders().catch(showError);

async function start() {
  try { user = await api("/api/auth/me"); } catch (e) { user = null; } // 401 = не вошли, это нормально
  renderUser();
  loadProducts().catch(showError);
  loadOrders().catch(showError);
}
start();
// при возврате кнопкой "Назад" разблокируем кнопки
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
