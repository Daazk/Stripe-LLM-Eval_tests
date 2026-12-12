    // Попадание на эту страницу НЕ доказывает оплату: адрес можно открыть вручную.
    // Поэтому только спрашиваем у своего сервера статус, который выставил webhook.
    const sessionId = new URLSearchParams(location.search).get("session_id") || "";
    const title = document.getElementById("title");
    const details = document.getElementById("details");

    async function poll(attempt = 0) {
      try {
        const o = await api(`/api/orders/by-session/${encodeURIComponent(sessionId)}`);
        details.textContent = `Заказ №${o.id}: ${o.product_name} × ${o.quantity}, ${money(o.amount_cents, o.currency)}. Статус: ${STATUS[o.status]}`;
        if (o.status === "paid") return (title.textContent = "Оплата получена ✅");
        if (o.status !== "pending") return (title.textContent = "Оплата не прошла");
      } catch (e) {
        details.textContent = e.message;
        if (e.status === 401) return (title.textContent = "Войдите в аккаунт, чтобы увидеть заказ");
        if (e.status === 404) return (title.textContent = "Заказ не найден");
      }
      if (attempt < 20) return setTimeout(() => poll(attempt + 1), 1500);
      title.textContent = "Подтверждение ещё не пришло";
      details.textContent += ". Проверьте, запущен ли stripe listen.";
    }
    poll();
  
