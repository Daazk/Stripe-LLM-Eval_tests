// Чат-ассистент. Весь вывод через textContent (el из common.js), поэтому ответ модели
// не может внедрить HTML или скрипт в страницу.
let conversationId = null; // id диалога на сервере; null = новый

const log = () => $("chat-log");

function addMessage(kind, text) {
  const node = el("div", { className: `msg ${kind}`, textContent: text });
  log().append(node);
  log().scrollTop = log().scrollHeight;
  return node;
}

let restoredFor = null; // для какого пользователя уже подтянули историю

function renderChatState() {
  $("chat-box").hidden = !user;
  $("chat-login-hint").hidden = !!user;
  if (!user) {
    restoredFor = null;
    resetChat();
  } else if (restoredFor !== user.id) {
    // Событие userchange приходит не только при входе: историю грузим один раз на пользователя,
    // иначе обновление данных стирало бы переписку на экране
    restoredFor = user.id;
    restoreChat().catch(showError);
  }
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
function buyButton(action) {
  const button = el("button", { textContent: `Оплатить: ${action.product_name} × ${action.quantity}, ${action.total}` });
  button.onclick = () => checkout(action.product_id, action.quantity, button); // из app.js
  return button;
}

function rateButtons(runId) {
  const wrap = el("span", { className: "msg-actions" });
  for (const [label, score] of [["👍", 1], ["👎", 0]]) {
    const b = el("button", { className: "rate", textContent: label, title: score ? "Хороший ответ" : "Плохой ответ" });
    b.onclick = async () => {
      wrap.querySelectorAll("button").forEach((x) => (x.disabled = true));
      try {
        await api("/api/chat/feedback", { method: "POST", body: JSON.stringify({ run_id: runId, score }) });
        wrap.append(" Спасибо за оценку");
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
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text) return;
  showError();
  input.value = "";
  $("chat-send").disabled = true;
  addMessage("user", text);
  const bubble = addMessage("bot pending", "Печатает…");
  let streamed = "";
  let finished = false;

  const show = (content, pending) => {
    bubble.classList.toggle("pending", pending);
    bubble.textContent = content;
    log().scrollTop = log().scrollHeight;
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
      show("Печатает…", true);
    } else if (ev.type === "status") {
      show(TOOL_STATUS[ev.tool] || "Работаю…", true);
    } else if (ev.type === "error") {
      throw Object.assign(new Error(ev.detail), { status: ev.status });
    } else if (ev.type === "done") {
      finished = true;
      conversationId = ev.conversation_id;
      show(ev.reply, false); // итоговый текст от сервера: он же сохранён в истории
      const extras = el("div", { className: "msg-actions" });
      ev.actions.filter((a) => a.type === "buy").forEach((a) => extras.append(buyButton(a)));
      if (ev.run_id) extras.append(rateButtons(ev.run_id));
      if (extras.childNodes.length) bubble.append(extras);
      // Заказ мог появиться/измениться: обновим таблицу
      loadOrders().catch(showError);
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
    showError(e);
    if (e.status === 404 || e.status === 409) resetChat(); // диалог пропал или переполнен
  } finally {
    $("chat-send").disabled = false;
    input.focus();
  }
};

$("chat-new").onclick = () => { resetChat(); showError(); $("chat-input").focus(); };
document.addEventListener("userchange", renderChatState);
renderChatState();
