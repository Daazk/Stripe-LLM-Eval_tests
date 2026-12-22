// Витрина: каталог, категории, вход, заказы. Данные приходят с API, а HTML собирается через el() (textContent).
let user = null; // кто вошёл, определяет сервер по cookie-сессии, а не браузер
let categories = [];
let pendingAction = null; // что человек хотел сделать до входа (купить, добавить в корзину): после входа продолжим
let cart = { items: [], count: 0, total_cents: 0, currency: "usd" };
const catalog = { category: null, q: "", sort: "popular", page: 1 };
const PAGE_SIZE = 12;
let productsRequest = 0; // номер последнего запроса: устаревшие ответы игнорируем

// --- Модальные окна ------------------------------------------------------------------------
let lastFocus = null;
function openModal(node) {
  lastFocus = document.activeElement;
  node.hidden = false;
  document.body.classList.add("lock");
  node.querySelector("input, button:not([data-close]), [data-close]")?.focus();
}
function closeModal(node) {
  node.hidden = true;
  if (document.querySelectorAll(".overlay:not([hidden])").length === 0) document.body.classList.remove("lock");
  lastFocus?.focus?.();
}
document.querySelectorAll(".overlay").forEach((overlay) => {
  overlay.addEventListener("mousedown", (e) => { if (e.target === overlay) closeModal(overlay); });
  overlay.querySelectorAll("[data-close]").forEach((b) => (b.onclick = () => closeModal(overlay)));
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  document.querySelectorAll(".overlay:not([hidden])").forEach(closeModal);
  $("user-pop").hidden = true;
});

// --- Шапка ---------------------------------------------------------------------------------
const header = $("header");
const onScroll = () => header.classList.toggle("scrolled", window.scrollY > 8);
window.addEventListener("scroll", onScroll, { passive: true });
onScroll();
$("burger").onclick = () => {
  const open = $("nav").classList.toggle("open");
  $("burger").setAttribute("aria-expanded", String(open));
};
$("nav").addEventListener("click", (e) => {
  if (e.target.tagName === "A") { $("nav").classList.remove("open"); $("burger").setAttribute("aria-expanded", "false"); }
});

// --- Вход и регистрация --------------------------------------------------------------------
function renderUser() {
  $("open-login").hidden = !!user;
  $("user-menu").hidden = !user;
  $("orders-section").hidden = !user;
  if (user) {
    $("avatar").textContent = (user.name || "?").trim().charAt(0).toUpperCase();
    $("user-name").textContent = user.name;
    $("user-email").textContent = user.email;
    $("to-admin").hidden = !user.is_admin;
  } else {
    $("user-pop").hidden = true;
  }
  document.dispatchEvent(new CustomEvent("userchange")); // чат показывается только после входа
}

function openAuth(mode = "login", note = "") {
  setAuthMode(mode);
  if (note) $("auth-sub").textContent = note;
  openModal($("auth-modal"));
}
function setAuthMode(mode) {
  const login = mode === "login";
  $("login-form").hidden = !login;
  $("register-form").hidden = login;
  $("tab-login").setAttribute("aria-selected", String(login));
  $("tab-register").setAttribute("aria-selected", String(!login));
  $("auth-title").textContent = login ? "С возвращением" : "Создайте аккаунт";
  $("auth-sub").textContent = login ? "Войдите, чтобы оформлять заказы и общаться с ассистентом." : "Это займёт полминуты. Пароль от 10 символов.";
  $("login-error").textContent = $("register-error").textContent = "";
}
$("open-login").onclick = () => openAuth("login");
$("tab-login").onclick = () => setAuthMode("login");
$("tab-register").onclick = () => setAuthMode("register");
$("avatar").onclick = () => {
  const pop = $("user-pop");
  pop.hidden = !pop.hidden;
  $("avatar").setAttribute("aria-expanded", String(!pop.hidden));
};
document.addEventListener("click", (e) => { if (!e.target.closest("#user-menu")) $("user-pop").hidden = true; });
$("to-orders").onclick = () => { $("user-pop").hidden = true; loadOrders().catch(showError); };

async function authenticate(path, payload, errorBox, button) {
  errorBox.textContent = "";
  button.disabled = true;
  try {
    user = await api(path, { method: "POST", body: JSON.stringify(payload) });
    closeModal($("auth-modal"));
    renderUser();
    toast(`Здравствуйте, ${user.name}!`, "ok");
    await Promise.allSettled([loadOrders(), loadCart()]);
    if (pendingAction) { const run = pendingAction; pendingAction = null; run(); }
  } catch (e) {
    errorBox.textContent = e.message;
  } finally {
    button.disabled = false;
  }
}
$("login-form").onsubmit = (event) => {
  event.preventDefault();
  authenticate("/api/auth/login", { email: $("login-email").value, password: $("login-password").value },
    $("login-error"), event.submitter || $("login-form").querySelector("button[type=submit]"));
  $("login-password").value = "";
};
$("register-form").onsubmit = (event) => {
  event.preventDefault();
  authenticate("/api/auth/register",
    { name: $("reg-name").value, email: $("reg-email").value, password: $("reg-password").value },
    $("register-error"), event.submitter || $("register-form").querySelector("button[type=submit]"));
  $("reg-password").value = "";
};
$("logout").onclick = async () => {
  await api("/api/auth/logout", { method: "POST" }).catch(showError); // сервер удаляет сессию
  user = null;
  pendingAction = null;
  cart = { items: [], count: 0, total_cents: 0, currency: "usd" };
  renderCart();
  renderUser();
  loadOrders().catch(showError);
  toast("Вы вышли из аккаунта");
};

// --- Карточки товаров ----------------------------------------------------------------------
function productCard(p, index = 0) {
  const art = productArt(p.icon, p.hue);
  art.onclick = () => openProduct(p);
  const buy = el("button", { className: "btn btn--sm", type: "button", textContent: "В корзину" });
  buy.onclick = () => addToCart(p, 1, buy);
  const title = el("h3", { textContent: p.name });
  title.onclick = () => openProduct(p);
  const card = el("article", { className: "card" },
    el("span", { className: "badge", textContent: p.category }),
    art,
    el("div", { className: "card-body" },
      title,
      el("p", { className: "desc", textContent: p.description }),
      el("div", { className: "card-foot" }, el("span", { className: "price", textContent: money(p.price_cents, p.currency) }), buy)));
  if (p.featured) card.insertBefore(el("span", { className: "badge pick", textContent: "★ Выбор" }), art);
  card.style.setProperty("--i", String(index % 12));
  return card;
}

function openProduct(p) {
  let qty = 1;
  const output = el("output", { textContent: "1" });
  const setQty = (n) => { qty = Math.min(10, Math.max(1, n)); output.textContent = String(qty); };
  const minus = el("button", { type: "button", textContent: "−", ariaLabel: "Меньше" });
  const plus = el("button", { type: "button", textContent: "+", ariaLabel: "Больше" });
  minus.onclick = () => setQty(qty - 1);
  plus.onclick = () => setQty(qty + 1);
  const add = el("button", { className: "btn", type: "button", textContent: "В корзину" });
  add.onclick = () => addToCart(p, qty, add);
  const buy = el("button", { className: "btn btn--ghost", type: "button", textContent: "Купить сразу" });
  buy.onclick = () => startBuy(p, qty, buy);
  const bulk = el("button", { className: "btn btn--ghost", type: "button", textContent: "Купить оптом" });
  bulk.onclick = () => { closeModal($("product-modal")); openWholesale([{ product: p, quantity: qty }]); };
  const specs = el("dl", { className: "specs" },
    ...(p.specs || []).map(([k, v]) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v }))));
  $("pm").replaceChildren(
    productArt(p.icon, p.hue, "art--lg"),
    el("div", { className: "pm-info" },
      el("span", { className: "eyebrow", textContent: p.category }),
      el("h2", { id: "pm-title", textContent: p.name }),
      el("span", { className: "price", textContent: money(p.price_cents, p.currency) }),
      el("p", { textContent: p.description }),
      specs,
      el("div", { className: "buy-row" }, el("div", { className: "qty" }, minus, output, plus), add, buy, bulk)));
  openModal($("product-modal"));
}

function startBuy(p, qty, button) {
  if (!user) {
    pendingAction = () => checkout(p.id, qty);
    closeModal($("product-modal"));
    return openAuth("register", `Чтобы купить «${p.name}», создайте аккаунт или войдите.`);
  }
  checkout(p.id, qty, button);
}

// --- Корзина -------------------------------------------------------------------------------
async function loadCart() {
  cart = user ? await api("/api/cart") : { items: [], count: 0, total_cents: 0, currency: "usd" };
  renderCart();
}

function renderCart(bump = false) {
  const badge = $("cart-count");
  badge.hidden = cart.count === 0;
  badge.textContent = String(cart.count);
  if (bump) { badge.classList.remove("bump"); void badge.offsetWidth; badge.classList.add("bump"); }
  $("cart-foot").hidden = cart.items.length === 0;
  $("cart-total").textContent = money(cart.total_cents, cart.currency);
  if (!cart.items.length) {
    const toShop = el("button", { className: "btn btn--ghost btn--sm", type: "button", textContent: "Перейти в каталог" });
    toShop.onclick = () => { closeModal($("cart-modal")); $("catalog").scrollIntoView({ behavior: "smooth" }); };
    $("cart-lines").replaceChildren(el("div", { className: "cart-empty" },
      el("h3", { textContent: "Корзина пуста" }), el("p", { textContent: "Добавьте товары из каталога, а оплатить их можно будет одним платежом." }), toShop));
    return;
  }
  $("cart-lines").replaceChildren(...cart.items.map((i, idx) => {
    const setQty = (n) => cartCall(`/api/cart/items/${i.product_id}`, { method: "PATCH", body: JSON.stringify({ quantity: n }) });
    const minus = el("button", { type: "button", textContent: "−", ariaLabel: "Меньше" });
    const plus = el("button", { type: "button", textContent: "+", ariaLabel: "Больше" });
    minus.disabled = i.quantity <= 1;
    plus.disabled = i.quantity >= 10;
    minus.onclick = () => setQty(i.quantity - 1);
    plus.onclick = () => setQty(i.quantity + 1);
    const remove = el("button", { className: "cart-remove", type: "button", textContent: "Убрать" });
    remove.onclick = () => cartCall(`/api/cart/items/${i.product_id}`, { method: "DELETE" });
    const line = el("div", { className: "cart-line" },
      productArt(i.icon, i.hue),
      el("div", {},
        el("h3", { textContent: i.name }),
        el("div", { className: "unit", textContent: `${money(i.unit_price_cents, cart.currency)} за шт.` }),
        el("div", { className: "meta" }, el("div", { className: "qty" }, minus, el("output", { textContent: String(i.quantity) }), plus), el("span", { className: "sum", textContent: money(i.line_total_cents, cart.currency) })),
        el("div", { className: "meta" }, remove)));
    line.style.setProperty("animation-delay", `${idx * 40}ms`);
    return line;
  }));
}

// Любое изменение корзины: сервер возвращает корзину целиком, перерисовываем её
async function cartCall(path, options, bump = false) {
  try {
    cart = await api(path, options);
    renderCart(bump);
  } catch (e) { showError(e); await loadCart().catch(() => {}); }
}

async function addToCart(p, qty, button) {
  if (!user) {
    pendingAction = () => addToCart(p, qty);
    closeModal($("product-modal"));
    return openAuth("register", `Чтобы добавить «${p.name}» в корзину, создайте аккаунт или войдите.`);
  }
  if (button) button.disabled = true;
  await cartCall("/api/cart/items", { method: "POST", body: JSON.stringify({ product_id: p.id, quantity: qty }) }, true);
  if (button) {
    const label = button.textContent;
    button.textContent = "Добавлено ✓";
    button.classList.add("added");
    setTimeout(() => { button.textContent = label; button.classList.remove("added"); button.disabled = false; }, 1400);
  }
  toast(`«${p.name}» в корзине`, "ok");
}

function openCart() {
  if (!user) return openAuth("login", "Войдите, чтобы пользоваться корзиной.");
  loadCart().catch(showError);
  openModal($("cart-modal"));
}
$("open-cart").onclick = openCart;
$("cart-clear").onclick = () => cartCall("/api/cart", { method: "DELETE" });
$("cart-checkout").onclick = async () => {
  const button = $("cart-checkout");
  button.disabled = true;
  try {
    const { checkout_url } = await api("/api/cart/checkout", { method: "POST" });
    window.location.href = checkout_url; // одна страница оплаты Stripe на все товары
  } catch (e) {
    showError(e);
    button.disabled = false;
    loadCart().catch(() => {});
  }
};

// --- Категории -----------------------------------------------------------------------------
function selectCategory(name) {
  catalog.category = name;
  catalog.page = 1;
  renderTabs();
  loadProducts().catch(showError);
  $("catalog").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderTabs() {
  const total = categories.reduce((sum, c) => sum + c.count, 0);
  const tab = (name, label, count) => {
    const button = el("button", { type: "button", className: "tab" }, label, el("small", { textContent: count }));
    button.setAttribute("aria-pressed", String(catalog.category === name));
    button.onclick = () => { catalog.category = name; catalog.page = 1; renderTabs(); loadProducts().catch(showError); };
    return button;
  };
  $("category-tabs").replaceChildren(tab(null, "Все", total), ...categories.map((c) => tab(c.name, c.name, c.count)));
  const current = categories.find((c) => c.name === catalog.category);
  $("cat-intro").replaceChildren(...(current ? [el("b", { textContent: current.tagline || current.name }), current.description] : []));
}

function renderCategoryCards() {
  $("cat-grid").replaceChildren(...categories.map((c, i) => {
    const art = productArt(c.icon, [160, 215, 45, 262, 18, 330][i % 6]);
    const card = el("button", { className: "cat-card reveal", type: "button" },
      el("span", { className: "cat-num", textContent: String(i + 1).padStart(2, "0") }),
      art,
      el("h3", { textContent: c.name }),
      el("p", { textContent: c.tagline || c.description }),
      el("span", { className: "link-arrow" }, `${c.count} товаров `, el("span", { textContent: "→" })));
    card.dataset.d = String(i % 3);
    card.onclick = () => selectCategory(c.name);
    return card;
  }));
  $("footer-cats").replaceChildren(...categories.map((c) => {
    const a = el("a", { href: "#catalog", textContent: c.name });
    a.onclick = (e) => { e.preventDefault(); selectCategory(c.name); };
    return el("li", {}, a);
  }));
  initReveal();
}

async function loadCategories() {
  categories = await api("/api/categories");
  const total = categories.reduce((sum, c) => sum + c.count, 0);
  $("hero-count").textContent = total;
  $("stat-products").dataset.count = total;
  renderTabs();
  renderCategoryCards();
}

async function loadPicks() {
  const data = await api("/api/products?featured=true&page_size=4");
  $("picks-grid").replaceChildren(...data.items.map(productCard));
}

// --- Каталог -------------------------------------------------------------------------------
async function loadProducts() {
  const mine = ++productsRequest;
  const grid = $("products");
  grid.classList.add("loading");
  const params = new URLSearchParams({ page: catalog.page, page_size: PAGE_SIZE, sort: catalog.sort });
  if (catalog.category) params.set("category", catalog.category);
  if (catalog.q) params.set("q", catalog.q);
  let data;
  try { data = await api(`/api/products?${params}`); } finally { if (mine === productsRequest) grid.classList.remove("loading"); }
  if (mine !== productsRequest) return; // пока шёл запрос, пользователь выбрал другое
  catalog.page = data.page; // сервер мог поправить номер страницы
  grid.replaceChildren(...data.items.map(productCard));
  renderTabs();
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
$("reset-filters").onclick = () => {
  Object.assign(catalog, { category: null, q: "", sort: "popular", page: 1 });
  $("search").value = "";
  $("sort").value = "popular";
  loadProducts().catch(showError);
};
$("sort").onchange = () => { catalog.sort = $("sort").value; catalog.page = 1; loadProducts().catch(showError); };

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

// --- Оплата и заказы -----------------------------------------------------------------------
async function checkout(productId, quantity, button) {
  if (!user) return openAuth("login");
  if (button) button.disabled = true;
  try {
    const { checkout_url } = await api("/api/checkout", {
      method: "POST",
      body: JSON.stringify({ product_id: productId, quantity }),
    });
    window.location.href = checkout_url; // уходим на страницу оплаты Stripe
  } catch (e) {
    showError(e);
    if (button) button.disabled = false;
    loadOrders().catch(showError);
  }
}

async function payOrder(orderId, button) {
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

async function loadOrders() {
  const orders = user ? await api("/api/orders") : [];
  $("orders-empty").hidden = !user || orders.length > 0;
  $("orders").replaceChildren(...orders.slice(0, 20).map((o, i) => {
    let action = el("span");
    if (o.status === "pending") {
      action = el("button", { className: "btn btn--sm", type: "button", textContent: "Оплатить" });
      action.onclick = () => payOrder(o.id, action);
    }
    const row = el("div", { className: "order" },
      el("span", { className: "num", textContent: `№${o.id}` }),
      el("span", { className: "items" }, ...o.items.map((i) => el("span", { className: "name", textContent: i.quantity > 1 ? `${i.product_name} × ${i.quantity}` : i.product_name }))),
      el("span", { className: "muted", textContent: new Date(o.created_at).toLocaleDateString("ru-RU") }),
      el("strong", { textContent: money(o.amount_cents, o.currency) }),
      el("span", { className: `status ${o.status}`, textContent: STATUS[o.status] }),
      action);
    row.style.setProperty("animation-delay", `${i * 40}ms`);
    return row;
  }));
}
$("refresh").onclick = () => loadOrders().then(() => toast("Список обновлён", "ok")).catch(showError);

// --- Старт ---------------------------------------------------------------------------------
function renderHeroArt() {
  const items = [["hoodie", 262, "a1", "-4deg"], ["mug", 168, "a2", "5deg"], ["headphones", 215, "a3", "-3deg"], ["keyboard", 18, "a4", "4deg"]];
  const box = $("hero-art");
  items.forEach(([icon, hue, cls, rot]) => {
    const art = productArt(icon, hue);
    art.classList.add(cls);
    art.style.setProperty("--r", rot);
    box.append(art);
  });
}

async function start() {
  renderHeroArt();
  initReveal();
  try { user = await api("/api/auth/me"); } catch (e) { user = null; } // 401 = не вошли, это нормально
  renderUser();
  renderCart();
  $("products").replaceChildren(...Array.from({ length: 8 }, () => el("div", { className: "skeleton" })));
  await Promise.allSettled([
    loadCategories().catch(showError),
    loadPicks().catch(showError),
    loadProducts().catch(showError),
    loadOrders().catch(showError),
    loadCart().catch(showError),
  ]);
}
start();
// при возврате кнопкой "Назад" разблокируем кнопки
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
