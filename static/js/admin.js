// Админка: описания товаров по категориям, черновики от LLM. Доступ проверяет сервер (is_admin), страница только прячет форму.
let timer = null;
let categories = [];

// Карточка товара: все поля правятся здесь и сохраняются одной кнопкой
function item(p) {
  const name = el("input", { className: "field", value: p.name, maxLength: 200, ariaLabel: "Название" });
  const price = el("input", { className: "field", type: "number", min: "0.01", step: "0.01", value: (p.price_cents / 100).toFixed(2), ariaLabel: "Цена" });
  const catSelect = el("select", { className: "field", ariaLabel: "Категория" },
    ...categories.map((c) => el("option", { value: c.name, textContent: c.name, selected: c.name === p.category })));
  const icon = el("select", { className: "field", ariaLabel: "Значок" }, ...iconOptions());
  icon.value = ICONS[p.icon] ? p.icon : "gift";
  const hue = el("input", { type: "range", min: "0", max: "360", value: p.hue, ariaLabel: "Цвет" });
  const featured = el("input", { type: "checkbox", checked: p.featured });
  const active = el("input", { type: "checkbox", checked: p.is_active });
  const art = el("div", {}, productArt(p.icon, p.hue));
  const redraw = () => art.replaceChildren(productArt(icon.value, hue.value));
  icon.onchange = hue.oninput = redraw;

  const area = el("textarea", { className: "field", value: p.description, maxLength: 2000 });
  const hints = el("input", { className: "field", placeholder: "Подсказка модели, например: упор на подарок", maxLength: 500 });
  const draftBox = el("div");
  const draftBtn = el("button", { className: "btn btn--ghost btn--sm", type: "button", textContent: "Черновик от ИИ" });
  const saveBtn = el("button", { className: "btn btn--sm", type: "button", textContent: "Сохранить" });
  const label = (text, ...nodes) => el("label", { className: "adm-label" }, text, ...nodes);
  const flag = (text, box) => el("label", { className: "adm-label adm-flag" }, box, text);
  const article = el("article", { className: "admin-item" + (p.is_active ? "" : " is-hidden") });

  draftBtn.onclick = async () => {
    draftBtn.disabled = true;
    draftBtn.textContent = "Пишу…";
    try {
      const d = await api(`/api/admin/products/${p.id}/description-draft`, { method: "POST", body: JSON.stringify({ hints: hints.value }) });
      area.value = d.description;
      draftBox.replaceChildren(el("ul", { className: "highlights" }, ...d.highlights.map((h) => el("li", { textContent: h }))));
      toast("Черновик готов: проверьте и сохраните", "ok");
    } catch (e) { showError(e); }
    draftBtn.disabled = false;
    draftBtn.textContent = "Черновик от ИИ";
  };
  saveBtn.onclick = async () => {
    saveBtn.disabled = true;
    try {
      const body = {
        name: name.value,
        description: area.value,
        price_cents: Math.round(parseFloat(price.value) * 100),
        category: catSelect.value,
        icon: icon.value,
        hue: Number(hue.value),
        featured: featured.checked,
        is_active: active.checked,
      };
      if (!(body.price_cents >= 1)) throw new Error("Укажите цену больше нуля");
      await api(`/api/admin/products/${p.id}`, { method: "PATCH", body: JSON.stringify(body) });
      toast(active.checked ? "Товар сохранён" : "Товар сохранён и скрыт с витрины", "ok");
      await refresh();
    } catch (e) { showError(e); }
    saveBtn.disabled = false;
  };
  article.append(
    art,
    el("div", {},
      el("div", { className: "row" }, label("Название", name), label("Цена", price), label("Категория", catSelect)),
      el("div", { className: "row" }, label("Значок", icon), label("Цвет", hue), flag("Выбор магазина", featured), flag("Показывать на витрине", active)),
      area,
      el("div", { className: "row" }, hints, draftBtn, saveBtn),
      draftBox));
  return article;
}

const fetchProducts = (params) => api(`/api/admin/products?${new URLSearchParams({ page_size: 50, sort: "name", ...params })}`);

// Раздел категории: товары подгружаются при первом раскрытии
function categorySection(c, index) {
  const body = el("div", { className: "adm-body" });
  const section = el("details", { className: "adm-cat" },
    el("summary", {},
      productArt(c.icon, [160, 215, 45, 262, 18, 330][index % 6]),
      el("div", {}, el("h2", { textContent: c.name }), el("span", { className: "sub", textContent: c.tagline })),
      el("span", { className: "num", textContent: `${c.count} шт.` })),
    body);
  let loaded = false;
  section.ontoggle = async () => {
    if (!section.open || loaded) return;
    loaded = true;
    body.replaceChildren(el("p", { className: "muted", textContent: "Загружаю…" }));
    try {
      const data = await fetchProducts({ category: c.name });
      body.replaceChildren(...data.items.map(item));
    } catch (e) { loaded = false; showError(e); }
  };
  return section;
}

async function load() {
  const q = $("search").value.trim();
  if (!q) {
    $("list").replaceChildren(...categories.map(categorySection));
    return;
  }
  // Поиск: результаты тоже раскладываем по категориям
  const data = await fetchProducts({ q });
  if (!data.items.length) return $("list").replaceChildren(el("p", { className: "muted", textContent: "Ничего не найдено" }));
  const nodes = [];
  for (const c of categories) {
    const found = data.items.filter((p) => p.category === c.name);
    if (found.length) nodes.push(el("h2", { className: "adm-result-head", textContent: `${c.name} (${found.length})` }), ...found.map(item));
  }
  $("list").replaceChildren(...nodes);
}

// Список категорий (с пустыми) берём из админского эндпоинта: витрина пустые не показывает
async function refresh() {
  categories = await api("/api/admin/categories");
  fillCategorySelect();
  await load();
}

// Подписи значков по-русски: в базе хранятся технические имена из art.js
const ICON_LABELS = {
  tshirt: "Футболка", hoodie: "Худи", cap: "Кепка", socks: "Носки", mug: "Кружка", cup: "Стакан", bottle: "Бутылка",
  thermos: "Термос", backpack: "Рюкзак", bag: "Сумка", notebook: "Блокнот", stickers: "Стикеры", mousepad: "Коврик",
  keyboard: "Клавиатура", mouse: "Мышь", stand: "Подставка", hub: "Хаб", webcam: "Веб-камера", headphones: "Наушники",
  lamp: "Лампа", book: "Книга", course: "Курс", blanket: "Плед", plush: "Игрушка", cube: "Кубики", organizer: "Органайзер",
  gift: "Подарок", speaker: "Колонка",
};
const iconOptions = () => Object.keys(ICONS).map((k) => el("option", { value: k, textContent: ICON_LABELS[k] || k }));
$("cat-icon").replaceChildren(...iconOptions());
$("cat-icon").value = "gift";
$("prod-icon").replaceChildren(...iconOptions());
$("prod-icon").value = "gift";

const drawPreview = () => $("prod-preview").replaceChildren(productArt($("prod-icon").value, $("prod-hue").value));
$("prod-icon").onchange = $("prod-hue").oninput = drawPreview;
drawPreview();

function fillCategorySelect() {
  const select = $("prod-category");
  const current = select.value;
  select.replaceChildren(...categories.map((c) => el("option", { value: c.name, textContent: c.name })));
  if (current) select.value = current;
}

$("prod-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const p = await api("/api/admin/products", {
      method: "POST",
      body: JSON.stringify({
        name: $("prod-name").value,
        description: $("prod-desc").value,
        price_cents: Math.round(parseFloat($("prod-price").value) * 100),
        category: $("prod-category").value,
        icon: $("prod-icon").value,
        hue: Number($("prod-hue").value),
        featured: $("prod-featured").checked,
      }),
    });
    toast(`Товар «${p.name}» добавлен в «${p.category}»`, "ok");
    for (const id of ["prod-name", "prod-price", "prod-desc"]) $(id).value = "";
    $("prod-featured").checked = false;
    await refresh();
  } catch (err) { showError(err); }
};
$("cat-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const c = await api("/api/admin/categories", {
      method: "POST",
      body: JSON.stringify({ name: $("cat-name").value, tagline: $("cat-tagline").value, icon: $("cat-icon").value }),
    });
    toast(`Категория «${c.name}» создана`, "ok");
    $("cat-name").value = "";
    $("cat-tagline").value = "";
    await refresh();
  } catch (err) { showError(err); }
};

$("search").oninput = () => { clearTimeout(timer); timer = setTimeout(() => load().catch(showError), 300); };
$("search-form").onsubmit = (e) => e.preventDefault();

(async () => {
  try {
    const me = await api("/api/auth/me");
    if (!me.is_admin) throw new Error("Доступ только для администратора.");
    $("gate").hidden = true;
    $("panel").hidden = false;
    await refresh();
  } catch (e) {
    $("gate").textContent = e.status === 401 ? "Войдите в аккаунт администратора на главной странице." : e.message;
  }
})();
