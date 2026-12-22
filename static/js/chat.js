// Чат-ассистент (плавающее окно). Весь вывод через textContent (el из common.js), поэтому ответ модели
// не может внедрить HTML или скрипт в страницу.
let conversationId = null; // id диалога на сервере; null = новый
let restoredFor = null; // для какого пользователя уже подтянули историю
let busy = false;

const SUGGESTIONS = [
  "Посоветуй подарок коллеге до 30 долларов",
  "Что есть из электроники?",
  "Сравни худи и толстовку",
  "Какой у меня статус заказов?",
];

const log = () => $("chat-log");
const scrollDown = () => { log().scrollTop = log().scrollHeight; };

// Мини-разметка ответа: строки «- пункт» становятся списком, **текст** жирным. Остальное простой текст.
function renderRich(node, text) {
  const blocks = [];
  let list = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const item = line.match(/^[-•*]\s+(.*)$/);
    if (item) { if (!list) { list = el("ul"); blocks.push(list); } list.append(el("li", {}, ...inline(item[1]))); continue; }
    list = null;
    if (line) blocks.push(el("p", {}, ...inline(line)));
  }
  node.replaceChildren(...blocks);
}
function inline(text) {
  return text.split(/(\*\*[^*]+\*\*)/).filter(Boolean).map((part) =>
    part.startsWith("**") && part.endsWith("**") ? el("strong", { textContent: part.slice(2, -2) }) : document.createTextNode(part.replace(/\*\*/g, "")));
}

function addMessage(kind, text) {
  const node = el("div", { className: `msg ${kind}` });
  if (kind === "user") node.textContent = text; else renderRich(node, text);
  log().append(node);
  scrollDown();
  return node;
}

function typing() {
  return el("span", { className: "typing", ariaLabel: "Печатает" }, el("i"), el("i"), el("i"));
}

function openChat(prefill) {
  $("chat").hidden = false;
  $("chat-launch").hidden = true;
  renderChatState();
  if (user) { $("chat-input").focus(); if (prefill) { $("chat-input").value = prefill; } }
}
function closeChat() {
  $("chat").hidden = true;
  $("chat-launch").hidden = false;
}

function renderChips() {
  const empty = log().children.length === 0;
  $("chat-chips").hidden = !user || !empty;
  $("chat-chips").replaceChildren(...SUGGESTIONS.map((text) => {
    const chip = el("button", { type: "button", className: "chip", textContent: text });
    chip.onclick = () => { $("chat-input").value = text; $("chat-form").requestSubmit(); };
    return chip;
  }));
}

function renderChatState() {
  $("chat-gate").hidden = !!user;
  log().hidden = !user;
  $("chat-form").hidden = !user;
  $("chat-new").hidden = !user;
  if (!user) {
    restoredFor = null;
    resetChat();
  } else if (restoredFor !== user.id) {
    // Событие userchange приходит не только при входе: историю грузим один раз на пользователя,
    // иначе обновление данных стирало бы переписку на экране
    restoredFor = user.id;
    restoreChat().catch(showError).finally(renderChips);
  }
  renderChips();
}

// После перезагрузки страницы показываем последний диалог (его хранит сервер)
async function restoreChat() {
  const out = await api("/api/chat/current");
  if (!out.conversation_id || !out.messages.length) return;
  out.messages.forEach((m) => addMessage(m.role === "user" ? "user" : "bot", m.text));
  if (out.full) {
    addMessage("bot pending", "Этот диалог достиг лимита. Напишите сообщение, и начнётся новый.");
  } else {
    conversationId = out.conversation_id;
  }
}

function resetChat() {
  conversationId = null;
  log().replaceChildren();
}

// Кнопка покупки. Заказ создаёт не модель, а нажатие пользователя: используем обычный /api/checkout.
function buyButtons(action) {
  const label = `${action.product_name} × ${action.quantity}, ${action.total}`;
  const pay = el("button", { className: "btn btn--sm", type: "button", textContent: `Оплатить: ${label}` });
  pay.onclick = () => checkout(action.product_id, action.quantity, pay); // из app.js
  const add = el("button", { className: "btn btn--ghost btn--sm", type: "button", textContent: "В корзину" });
  add.onclick = () => addToCart({ id: action.product_id, name: action.product_name }, action.quantity, add);
  return [pay, add];
}

function rateButtons(runId) {
  const wrap = el("span", { className: "msg-actions" });
  for (const [label, score] of [["Полезно", 1], ["Не то", 0]]) {
    const b = el("button", { className: "rate", type: "button", textContent: label, title: score ? "Хороший ответ" : "Плохой ответ" });
    b.onclick = async () => {
      wrap.querySelectorAll("button").forEach((x) => (x.disabled = true));
      try {
        await api("/api/chat/feedback", { method: "POST", body: JSON.stringify({ run_id: runId, score }) });
        wrap.append("Спасибо за оценку");
      } catch (e) { showError(e); }
    };
    wrap.append(b);
  }
  return wrap;
}

// Что показываем, пока работает инструмент
const TOOL_STATUS = {
  search_products: "Ищу в каталоге…",
  get_product: "Смотрю товар…",
  get_my_orders: "Смотрю ваши заказы…",
  propose_purchase: "Готовлю покупку…",
};

$("chat-form").onsubmit = async (event) => {
  event.preventDefault();
  if (busy) return;
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  busy = true;
  $("chat-send").disabled = true;
  $("chat-chips").hidden = true;
  addMessage("user", text);
  const bubble = el("div", { className: "msg bot pending" }, typing());
  log().append(bubble);
  scrollDown();
  let streamed = "";
  let finished = false;

  const show = (content, pending) => {
    bubble.classList.toggle("pending", pending);
    if (pending) bubble.replaceChildren(el("span", { textContent: content ? content + " " : "" }), typing());
    else renderRich(bubble, content);
    scrollDown();
  };

  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  // Один id на всё сообщение: если связь оборвётся, повтор с тем же id не запустит ход заново,
  // а получит готовый ответ (или подождёт, пока сервер закончит). Без randomUUID (старый браузер) повторов нет.
  const requestId = crypto.randomUUID?.() ?? null;
  const onEvent = (ev) => {
    if (ev.type === "text") {
      streamed += ev.text;
      show(streamed, false);
    } else if (ev.type === "reset") {
      // Показанный текст был вступлением к вызову инструмента или не прошёл проверку: стираем его
      streamed = "";
      show("", true);
    } else if (ev.type === "status") {
      show(TOOL_STATUS[ev.tool] || "Работаю…", true);
    } else if (ev.type === "error") {
      throw Object.assign(new Error(ev.detail), { status: ev.status });
    } else if (ev.type === "done") {
      finished = true;
      conversationId = ev.conversation_id;
      show(ev.reply, false); // итоговый текст от сервера: он же сохранён в истории
      const extras = el("div", { className: "msg-actions" });
      ev.actions.filter((a) => a.type === "buy").forEach((a) => extras.append(...buyButtons(a)));
      if (ev.run_id) extras.append(rateButtons(ev.run_id));
      if (extras.childNodes.length) bubble.append(extras);
      scrollDown();
      loadOrders().catch(showError); // заказ мог появиться или измениться
    }
  };

  try {
    for (let attempt = 0; attempt < 6 && !finished; attempt++) {
      if (attempt) {
        streamed = "";
        show("Связь прервалась, проверяю результат…", true);
        await pause(3000);
      }
      try {
        await apiStream("/api/chat/stream", { message: text, conversation_id: conversationId, request_id: requestId }, onEvent);
      } catch (e) {
        const dropped = e.status === undefined; // сетевая ошибка: ответа от сервера не было
        const stillRunning = attempt > 0 && e.status === 429; // тот же запрос ещё выполняется на сервере
        if (!requestId || !(dropped || stillRunning)) throw e;
      }
    }
    if (!finished) throw new Error("Не удалось получить ответ. Обновите страницу: он мог сохраниться");
  } catch (e) {
    bubble.remove();
    if (e.status === 401) { user = null; renderUser(); openAuth("login", "Сессия истекла. Войдите снова."); }
    else showError(e);
    if (e.status === 404 || e.status === 409) resetChat(); // диалог пропал или переполнен
  } finally {
    busy = false;
    $("chat-send").disabled = false;
    input.focus();
    renderChips();
  }
};

$("chat-new").onclick = () => { resetChat(); renderChips(); $("chat-input").focus(); };
$("chat-launch").onclick = () => openChat();
$("chat-close").onclick = closeChat;
$("chat-login").onclick = () => openAuth("login", "Войдите, чтобы пользоваться ассистентом.");
document.querySelectorAll("[data-open-chat]").forEach((b) => (b.onclick = () => openChat()));
document.addEventListener("userchange", renderChatState);
renderChatState();
