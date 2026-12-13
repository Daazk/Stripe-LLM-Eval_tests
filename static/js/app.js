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

// --- Каталог: категории, поиск, страницы ---------------------------------------------------
const PAGE_SIZE = 12;
const catalog = { category: null, q: "", page: 1 }; // что сейчас показано
let productsRequest = 0; // номер последнего запроса: устаревшие ответы игнорируем

let categories = []; // [{name, count}] с сервера

function renderTabs() {
  const total = categories.reduce((sum, c) => sum + c.count, 0);
  const tab = (name, label) => {
    const button = el("button", { type: "button", className: "tab", textContent: label });
    button.setAttribute("aria-pressed", String(catalog.category === name));
    button.onclick = () => {
      catalog.category = name;
      catalog.page = 1;
      renderTabs(); // подсветка активной вкладки
      loadProducts().catch(showError);
    };
    return button;
  };
  $("category-tabs").replaceChildren(
    tab(null, `Все (${total})`),
    ...categories.map((c) => tab(c.name, `${c.name} (${c.count})`)));
}

async function loadCategories() {
  categories = await api("/api/categories");
  renderTabs();
}

async function loadProducts() {
  const mine = ++productsRequest;
  const params = new URLSearchParams({ page: catalog.page, page_size: PAGE_SIZE });
  if (catalog.category) params.set("category", catalog.category);
  if (catalog.q) params.set("q", catalog.q);
  const data = await api(`/api/products?${params}`);
  if (mine !== productsRequest) return; // пока шёл запрос, пользователь выбрал другое
  catalog.page = data.page; // сервер мог поправить номер страницы

  $("products").replaceChildren(...data.items.map((p) => {
    const qty = el("input", { type: "number", min: 1, max: 10, value: 1 });
    const buy = el("button", { textContent: "Купить" });
    buy.onclick = () => checkout(p.id, Number(qty.value), buy);
    return el("div", { className: "card" },
      el("span", { className: "tag", textContent: p.category }),
      el("h3", { textContent: p.name }),
      el("p", { textContent: p.description }),
      el("strong", { textContent: money(p.price_cents, p.currency) }),
      el("div", { className: "row" }, qty, buy));
  }));
  $("products-empty").hidden = data.total > 0;
  $("found").textContent = data.total ? `Найдено: ${data.total}` : "";
  $("pager").hidden = data.pages <= 1;
  $("page-info").textContent = `Страница ${data.page} из ${data.pages}`;
  $("prev").disabled = data.page <= 1;
  $("next").disabled = data.page >= data.pages;
}

function goToPage(page) {
  catalog.page = page;
  loadProducts().catch(showError);
  $("catalog").scrollIntoView({ behavior: "smooth", block: "start" });
}
$("prev").onclick = () => goToPage(catalog.page - 1);
$("next").onclick = () => goToPage(catalog.page + 1);

// Поиск запускается через 300 мс после последнего нажатия клавиши, а не на каждую букву
let searchTimer = null;
$("search").oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    catalog.q = $("search").value.trim();
    catalog.page = 1;
    loadProducts().catch(showError);
  }, 300);
};
$("search-form").onsubmit = (event) => event.preventDefault();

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
  loadCategories().catch(showError);
  loadProducts().catch(showError);
  loadOrders().catch(showError);
}
start();
// при возврате кнопкой "Назад" разблокируем кнопки
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
