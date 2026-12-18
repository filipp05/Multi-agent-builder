(() => {
  "use strict";
  const rub = (n) =>
    Number.isFinite(n)
      ? (n / 100).toLocaleString("ru-RU", { minimumFractionDigits: n % 100 ? 2 : 0, maximumFractionDigits: 2 }) + " ₽"
      : "Уточняется";
  const date = (value) =>
    value
      ? new Date(value).toLocaleString("ru-RU", {
          day: "numeric",
          month: "short",
          hour: "2-digit",
          minute: "2-digit",
          timeZone: "Europe/Moscow",
        })
      : "Уточняется";
  const change = (n) =>
    Number.isFinite(n)
      ? n === 0
        ? "Без изменения цены"
        : (n > 0 ? "+" : "−") + rub(Math.abs(n))
      : "Нет полной суммы";
  function el(p, t, s = "", c = "") {
    const e = document.createElement(t);
    e.textContent = s;
    if (c) e.className = "rr-" + c;
    p.append(e);
    return e;
  }
  const note = (p, s, w = false) => el(p, "div", s, w ? "warn" : "small");
  function line(root, l, r, sub) {
    let row = el(root, "div", "", "row");
    const label = el(row, "div", l);
    if (sub) note(label, sub);
    el(row, "b", r);
    return row;
  }
  function fold(p, label, open = false) {
    const d = el(p, "details");
    d.open = open;
    el(d, "summary", label);
    return d;
  }
  function start(root, append = false) {
    if (!append) root.replaceChildren();
    return el(root, "div", "", "report");
  }
  function balance(budget, amount) {
    if (!Number.isFinite(budget) || !Number.isFinite(amount)) return "";
    const diff = budget - amount;
    return (diff < 0 ? "Сверх бюджета на ремонт " : "Остаток на ремонт ") + rub(Math.abs(diff));
  }
  function header(p, name, total, budget, amount, schedule, showBudget = false) {
    const hero = el(p, "div", "", "hero");
    el(hero, "div", name, "eyebrow");
    el(hero, "div", rub(total), "price");
    if (showBudget) el(hero, "div", "Бюджет ремонта · " + rub(budget), "end");
    if (Number.isFinite(amount) && Number.isFinite(budget)) {
      const diff = budget - amount;
      el(hero, "div", balance(budget, amount), "balance");
      const track = el(hero, "div", "", "track");
      const bar = el(track, "div", "", diff < 0 ? "over" : "under");
      bar.style.width =
        Math.min(100, (100 * amount) / Math.max(1, budget)) + "%";
    }
    if (schedule?.finish_at)
      el(
        hero,
        "div",
        "Окончание · " +
          date(schedule.finish_at) +
          (schedule.provisional ? " · прогноз" : ""),
        "end",
      );
  }
  function audit(p, result, conclusion, sourceFindings = [], actions) {
    if (!result) return;
    const label = {
      failed: "Найдены ошибки в расчёте",
      incomplete: "Остались непроверенные условия",
      passed: "Расчёты согласованы",
    }[result.status];
    if (conclusion) {
      const positive = ["passed", "advisory", "checks_only"].includes(conclusion.status);
      const box = el(p, "div", "", positive ? "review-good" : "review-attention");
      el(box, "b", conclusion.title);
      for (const detail of conclusion.details) note(box, detail);
      actions?.(box);
    }
    // The Studio conclusion already checks the selected budget and schedule.
    const inherited = sourceFindings.filter(f => ![
      "BUDGET_EXCEEDED", "DEADLINE_EXCEEDED",
      "LLM_BUDGET_EXCEEDED", "LLM_DEADLINE_CONSTRAINT",
    ].includes(f.code)).map(f => ({ ...f, inherited: true }));
    const findings = inherited.length
      ? [...result.findings.filter(f => !["BASE_INCOMPLETE", "BASE_FAILED"].includes(f.code)), ...inherited]
      : result.findings;
    const remaining = findings.map(f => ({
      message: (f.room_name ? f.room_name + " · " : "") + f.message,
      blocking: f.severity === "blocking",
      inherited: f.inherited,
    })).filter(f => !conclusion?.details.includes(f.message));
    if (!conclusion || remaining.length) {
      const section = fold(p, "Проверка сметы и графика", result.status === "failed");
      if (!conclusion) note(section, label);
      for (const f of remaining)
        note(section, (f.inherited ? "Из исходного плана · " : "") + f.message, f.blocking);
    }
  }
  function calendar(p, s, all = false) {
    if (!s?.items?.length) {
      note(p, "Срок появится после расчёта всех работ.");
      return;
    }
    for (const room of s.rooms || [])
      if (all && room.delay_days)
        note(
          p,
          room.room_name + " · позже срока на " + room.delay_days + " дн.",
          true,
        );
    const partial = all && (!s.finish_at || s.provisional);
    const d = fold(p, (partial ? "Предварительный календарь" : "Календарь бригады") +
      " · " + s.items.length, !partial);
    if (s.provisional) note(d, "Предварительно. Уточните даты поставки.");
    if (!s.finish_at && s.known_finish_at)
      note(
        d,
        "Только рассчитанные комнаты до " + date(s.known_finish_at),
        true,
      );
    for (const t of s.items) {
      const item = el(d, "div", "", "task");
      el(item, "b", (all ? t.room_name + " · " : "") + t.title);
      el(item, "div", date(t.start_at) + " — " + date(t.finish_at));
      if (t.wait_minutes > 0) note(item, "Пауза до " + date(t.ready_at));
    }
    note(d, "Московское время · одна бригада");
    return d;
  }
  function versionLabel(room) {
    const revision = room.plan?.revision;
    return Number.isInteger(revision)
      ? "Смета №" + revision + " · версия комнаты " + room.version
      : "Версия комнаты " + room.version;
  }
  function deliveryDay(value) {
    return new Date(value).toLocaleDateString("ru-RU", {
      timeZone: "UTC", day: "numeric", month: "long", year: "numeric",
    });
  }
  function changeLabel(previous, current, names) {
    const difference = (a, b) => (a.products || [])
      .filter(id => !b.products?.includes(id)).map(id => names?.[id] || "Товар");
    const removed = difference(previous, current);
    const added = difference(current, previous);
    if (removed.length && added.length) return removed.join(", ") + " → " + added.join(", ");
    if (removed.length) return "Убрано из покупок · " + removed.join(", ");
    if (added.length) return "Добавлено · " + added.join(", ");
    for (const [key, supply] of Object.entries(supplies)) {
      const before = previous.delays?.[key], after = current.delays?.[key];
      if (before && !after) return supply.name + " · восстановлена исходная дата поставки";
      if (before !== after && after)
        return supply.name + " · доставка " +
          (before ? deliveryDay(before) + " → " : "") + deliveryDay(after);
    }
    if (previous.budget_minor !== current.budget_minor)
      return "Бюджет · " + rub(current.budget_minor);
    if (previous.layout !== current.layout)
      return current.layout === "diagonal" ? "Диагональная укладка" : "Прямая укладка";
    if (previous.wallpaper !== current.wallpaper)
      return current.wallpaper ? "Обои на одной стене" : "Окраска стен";
    if (previous.brief_version !== current.brief_version) return "Изменены требования";
    if (previous.concept !== current.concept) return "Изменена концепция";
    if (previous.wall !== current.wall) return "Изменён цвет стен";
    return previous.finish_at !== current.finish_at ? "Новый график работ" : "Изменена смета";
  }
  function compare(p, v) {
    const c = v.comparison;
    if (!c) return;
    const box = el(p, "div", "", "compare");
    line(box, changeLabel(c.previous, c.current, v.product_names), change(c.delta_minor));
    if (c.previous.finish_at !== c.current.finish_at)
      note(box, "Окончание · " + date(c.previous.finish_at) + " → " + date(c.current.finish_at));
    const past = fold(box, "История изменений комнаты");
    note(past, "Сравнение расчётов · " + versionLabel(v));
    const timeline = v.timeline || [];
    const start = timeline.findIndex(t => t.version === c.previous.version);
    const entries = [c.current, ...(start < 0 ? [c.previous] : timeline.slice(start))];
    for (let i = 0; i < entries.length; i++) {
      const t = entries[i], previous = entries[i + 1];
      if (previous && i && t.changed?.length === 0) continue;
      line(past, previous ? changeLabel(previous, t, v.product_names) : "Самая ранняя показанная версия",
        rub(t.total_minor), date(t.finish_at) + " · версия комнаты " + t.version +
          (previous && t.total_minor != null && previous.total_minor === t.total_minor ? " · цена та же" : ""));
    }
  }
  function exportText(root, lines) {
    const text = lines.filter(Boolean).join("\n");
    const b = el(root, "button", "Скопировать сводку");
    b.type = "button";
    b.onclick = async () => {
      try {
        await navigator.clipboard.writeText(text);
        b.textContent = "Скопировано";
      } catch {
        const field = el(root, "textarea");
        field.readOnly = true;
        field.value = text;
        field.rows = 7;
        field.setAttribute("aria-label", "Сводка для копирования");
        b.remove();
        field.select();
      }
    };
  }
  const supplies = {
    "floor-req": { name: "Ламинат", category: "laminate" },
    "paint-req": { name: "Краска", category: "paint" },
    "prep-req": { name: "Комплект подготовки", category: "preparation" },
  };
  function deliveryForm(p, keys, submit, label, dates = {}) {
    const form = el(p, "form", "", "inputs");
    const select = el(form, "select");
    select.setAttribute("aria-label", "Материал");
    for (const key of keys) el(select, "option", supplies[key].name).value = key;
    const input = el(form, "input");
    input.type = "date";
    input.required = true;
    input.setAttribute("aria-label", Object.keys(dates).length ? "Новая дата поставки" : "Дата задержанной поставки");
    const showDate = () => { input.value = dates[select.value] || ""; };
    select.onchange = showDate;
    showDate();
    const button = el(form, "button", label);
    button.type = "button";
    const status = note(p, "");
    status.setAttribute("role", "status");
    form.oninput = () => { status.textContent = ""; };
    form.onsubmit = (e) => {
      e.preventDefault();
      button.click();
    };
    button.onclick = async () => {
      if (button.disabled || !form.reportValidity()) return;
      if (input.value === dates[select.value]) {
        status.textContent = "Укажите новую дату поставки.";
        return;
      }
      button.disabled = input.disabled = select.disabled = true;
      status.textContent = "";
      try {
        status.textContent = await submit({ target: select.value, text: input.value }) || "";
      } finally {
        button.disabled = input.disabled = select.disabled = false;
      }
    };
    return key => {
      select.value = key;
      showDate();
      input.focus();
    };
  }
  function deliveries(calendar, v, { act, editDelivery }) {
    const dates = v.delays || {};
    const keys = Object.keys(dates).filter(key => Object.hasOwn(supplies, key));
    const pending = Object.keys(supplies).filter(key => !Object.hasOwn(dates, key));
    const canEdit = keys.length && (act || editDelivery);
    let editor, focusDate;
    const openDate = key => {
      calendar.open = true;
      editor.open = true;
      focusDate(key);
    };
    for (const key of keys) {
      const supply = supplies[key];
      const replaced = v.quote?.lines.some(item =>
        item.kind === "material" && item.product_id && item.category === supply.category);
      const day = deliveryDay(dates[key]);
      const row = line(calendar, supply.name + " · доставка", day, replaced
        ? "Дата исходного товара. Поставка замены требует подтверждения." : "");
      if (canEdit) {
        const changeDate = el(row, "button", "Изменить");
        changeDate.type = "button";
        changeDate.setAttribute("aria-label", "Изменить дату поставки. " + supply.name);
        changeDate.onclick = () => openDate(key);
      }
    }
    if (canEdit) {
      editor = fold(calendar, "Новая дата поставки");
      focusDate = deliveryForm(editor, keys,
        act ? data => act("delay", { ...data, correct_delivery: true }) : editDelivery,
        act ? "Пересчитать календарь" : "Отправить в чат", dates);
    }
    if (act && pending.length)
      deliveryForm(fold(calendar, "Сообщить о задержке"), pending,
        data => act("delay", data), "Пересчитать календарь");
    else if (!keys.length)
      note(calendar, "Если поставка задержится, укажите в чате материал и новую дату.");
    return canEdit ? openDate : undefined;
  }
  const units = new Map([
    ["упаковка", "уп."], ["банка", "бан."], ["рулон", "рул."], ["пачка", "пач."],
  ]);
  const unit = value => units.get(value) ?? value;
  function itemQuantity(item) {
    const n = item.quantity;
    if (n == null || item.kind === "delivery") return "";
    if (item.unit !== "мин" || !Number.isInteger(n) || n < 60)
      return [n, unit(item.unit)].join(" ");
    return Math.floor(n / 60) + " ч" + (n % 60 ? " " + n % 60 + " мин" : "");
  }
  function estimateLines(parent, q, allowLinks, seller) {
    const teaching = "Учебная смета";
    if (q.lines.some(x => x.source === teaching))
      note(parent, "В смете есть учебные цены. Раскройте строку для подробностей.");
    const groups = [
      ["Материалы", "material"], ["Работы", "labor"],
      ["Мебель сверх сметы", "furniture"], ["Прочее", "other"], ["Доставка и резерв", "delivery"],
    ];
    const byKind = new Map(groups.map(([, kind]) => [kind, []]));
    for (const x of q.lines) (byKind.get(x.kind) || byKind.get("other")).push(x);
    for (const [label, kind] of groups) {
      const items = byKind.get(kind);
      if (!items.length && kind !== "delivery") continue;
      const heading = el(parent, "h3", label, "group-label");
      if (seller && kind === "material") {
        heading.id = "materials";
        heading.tabIndex = -1;
      }
      for (const item of items) {
        const d = el(parent, "details", "", "item");
        d.dataset.kind = kind;
        const summary = el(d, "summary");
        el(summary, "span", [item.name, itemQuantity(item)].filter(Boolean).join(" · "));
        el(summary, "b", rub(item.amount_minor));
        d.open = item.amount_minor == null;
        const checked = item.checked_on && "Цена на " + item.checked_on.split("-").reverse().join(".") +
          " · Наличие не проверено";
        const price = Number.isFinite(item.price_minor) ? rub(item.price_minor) + " за ед." : "";
        const source = [item.source, item.sku, price, checked]
          .filter(Boolean).join(" · ");
        if (source) note(d, source);
        if (item.note) note(d, item.note);
        if (seller) seller(d, item.product_id, item.url);
        if (allowLinks && /^https:\/\//.test(item.url)) {
          const link = el(d, "a", "У продавца ↗");
          link.href = item.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
      }
    }
  }
  function preview(p, v) {
    if (!v.plan?.preview?.length) {
      note(
        p,
        v.questions?.[0]?.message ||
          "Проверьте размеры и бюджет. Подтвердите бриф и попросите рассчитать две концепции.",
      );
      return;
    }
    const selected = v.plan.preview.some(t => t.with_finish);
    el(p, "h3", selected ? "Две концепции · с выбранными товарами" : "Две концепции · базовые цены");
    for (const o of v.plan.options) {
      const a = v.plan.preview.find((t) => t.concept_id === o.id);
      const x = el(p, "div", "", "compare");
      for (const color of o.colors || [])
        if (/^#[0-9a-f]{6}$/i.test(color))
          el(x, "span", "", "dot").style.backgroundColor = color;
      line(x, o.name, rub(a?.total_minor), (a?.provisional ? "Прогноз · " : "") + date(a?.finish_at));
      note(x, o.description);
      if (a?.status === "incomplete") note(x, "Не хватает данных для полной сметы.", true);
      if (a?.budget_gap_minor > 0)
        note(x, "Превышение на " + rub(a.budget_gap_minor), true);
    }
    note(p, "Назовите выбранный вариант в чате.");
  }
  function offerLabel(item) {
    const shop = item.supplier.replace(/^store-(\d+)$/, "Магазин $1");
    return shop + " · " + item.quantity + " уп. × " + rub(item.price_minor);
  }
  function basketPreview(root, v, option) {
    const q = v.quote;
    root.replaceChildren();
    el(root, "b", "Предварительная смета");
    note(root, "Это предварительный расчёт для выбранных замен.");
    for (const item of option.changes) {
      line(root, item.name, rub(item.amount_minor), offerLabel(item) + " · было " + rub(item.previous_minor));
    }
    line(root, "Доставка", rub(option.delivery_minor));
    line(root, "Резерв", rub(option.reserve_minor));
    if (q.furniture_minor) line(root, "Мебель сверх сметы", rub(q.furniture_minor));
    line(root, "Всего", rub(option.total_minor), "Было " + rub(q.grand_total_minor));
    if (Number.isFinite(v.budget_minor)) {
      const balance = v.budget_minor - option.repair_minor;
      line(root, balance < 0 ? "Сверх бюджета на ремонт" : "Остаток на ремонт", rub(Math.abs(balance)));
    }
    line(root, "Завершение работ", date(option.finish_at), "Было " + date(v.schedule_view?.finish_at));
  }
  function basketCards(root, v, data, saveBasket, lateDeliveries, editDate) {
    root.replaceChildren();
    if (data.message) return note(root, data.message, true);
    const replacements = lateDeliveries && [
      ...data.alternatives,
      ...data.baskets.filter(option => option.changes.length > 1),
    ].filter(option =>
      option.changed_requirements?.every(key => Object.hasOwn(lateDeliveries, key))
        && option.finish_at < v.schedule_view.finish_at);
    el(root, "b", "Текущая смета · " + rub(v.quote.grand_total_minor) +
      " · окончание " + date(v.schedule_view?.finish_at));
    if (data.pinned.length)
      note(root, "Сохраняем ваш выбор · " + data.pinned.join(", ") +
        ". Доставка из магазинов и даты требуют уточнения.");
    if (data.save_blocked) note(root, data.save_blocked, true);
    if (replacements && !replacements.length)
      return note(root, "Среди проверенных замен нет варианта с более ранним окончанием.");
    if (!replacements && !data.baskets.length)
      return note(root, "Других вариантов с полной суммой и прогнозом пока нет.");
    if (!replacements && ![...data.baskets, ...data.alternatives]
      .some(option => option.total_minor < v.quote.grand_total_minor))
      note(root, "Среди проверенных вариантов нет более дешёвого.");
    note(root, "В карточках показаны только заменяемые товары. Сумма за весь ремонт включает материалы, работы, доставку и резерв" +
      (v.quote.furniture_minor ? ", а также выбранную мебель" : "") + ". Цены учебные.");
    const controls = el(root, "div", "", "inputs");
    const cards = el(root, "div");
    const preview = el(root, "div", "", "basket-preview");
    preview.setAttribute("aria-live", "polite");
    const ranked = new Set(data.baskets.map(option => JSON.stringify(option)));
    const otherOptions = data.alternatives.filter(option => !ranked.has(JSON.stringify(option)));
    function show(single) {
      cards.replaceChildren();
      preview.replaceChildren();
      for (const b of controls.children)
        b.setAttribute("aria-pressed", String(single));
      const options = replacements || [...data.baskets, ...otherOptions]
        .filter(option => !single || option.changes.length === 1);
      const other = [], shown = [];
      const comparisons = new Set();
      // Preserve the server's deadline/price ranking and keep similar offers accessible.
      for (const option of options) {
        const comparison = JSON.stringify([
          option.finish_at, option.provisional, option.delay_days,
          option.changes.map(item => [item.name, item.quantity, item.supplier]),
        ]);
        if (comparisons.has(comparison) || (!single && !replacements && shown.length >= 3))
          other.push(option);
        else shown.push(option);
        comparisons.add(comparison);
      }
      let index = 0;
      function showCard(grid, option) {
        const card = el(grid, "article", "", "basket");
        const delta = option.total_minor - v.quote.grand_total_minor;
        el(card, "b", rub(option.total_minor), "basket-price");
        el(card, "span", delta < 0 ? "Экономия " + rub(-delta) : change(delta),
          delta < 0 ? "saving" : "small");
        for (const item of option.changes) {
          const label = el(card, "div", item.name);
          note(label, offerLabel(item));
        }
        const timing = option.delay_days
          ? (option.provisional ? "По прогнозу позже срока на " : "Позже срока на ") + option.delay_days + " дн."
          : option.provisional ? "По прогнозу в срок" : "В срок";
        const over = Number.isFinite(v.budget_minor) ? option.repair_minor - v.budget_minor : null;
        const budget = over == null ? "бюджет уточняется"
          : over > 0 ? "на " + rub(over) + " выше бюджета" : "в бюджете";
        note(card, timing + " · " + budget, option.delay_days > 0 || over > 0);
        const finish = date(option.finish_at);
        const currentFinish = date(v.schedule_view?.finish_at);
        note(card, "Окончание · " + finish + (finish !== currentFinish ? " вместо " + currentFinish : ""));
        const pick = el(card, "button", "Посмотреть вариант " + (++index));
        pick.type = "button";
        pick.dataset.title = pick.textContent;
        pick.setAttribute("aria-pressed", "false");
        pick.onclick = () => {
          const chosen = pick.getAttribute("aria-pressed") !== "true";
          for (const b of cards.querySelectorAll("button")) {
            b.setAttribute("aria-pressed", String(b === pick && chosen));
            b.textContent = b === pick && chosen ? "Закрыть просмотр" : b.dataset.title;
          }
          preview.replaceChildren();
          if (chosen) {
            basketPreview(preview, v, option);
            const canSave = saveBasket && !data.save_blocked && option.key;
            if (canSave)
              note(
                preview,
                "При сохранении пересчитаем график и повторим проверку с моделью. Предыдущая смета останется в истории.",
              );
            const actions = el(preview, "div", "", "inputs");
            if (lateDeliveries && editDate) {
              const edit = el(actions, "button", "Исправить дату поставки");
              edit.type = "button";
              edit.onclick = () => editDate(option.changed_requirements[0]);
            }
            if (canSave) {
              const save = el(actions, "button", "Сохранить новую смету", "save-basket");
              save.type = "button";
              save.onclick = async () => {
                save.disabled = true;
                save.textContent = "Сохраняем…";
                try {
                  await saveBasket(option.key);
                } finally {
                  save.disabled = false;
                  save.textContent = "Сохранить новую смету";
                }
              };
            }
            const back = el(actions, "button", "Вернуться к вариантам");
            back.type = "button";
            back.onclick = () => {
              pick.click();
              pick.focus();
            };
            preview.scrollIntoView({ block: "nearest" });
          }
        };
      }
      const grid = el(cards, "div", "", "basket-grid");
      for (const option of shown) showCard(grid, option);
      if (other.length) {
        const more = fold(cards, "Другие предложения · " + other.length);
        const rest = el(more, "div", "", "basket-grid");
        for (const option of other) showCard(rest, option);
      }
    }
    if (!replacements && data.alternatives.length) {
      const b = el(controls, "button", "Меняется один товар");
      b.type = "button";
      b.onclick = () => show(b.getAttribute("aria-pressed") !== "true");
    }
    show(false);
    const coverage = fold(root, "Какие варианты проверены");
    note(coverage, "Проверено " + data.checked + " из " + data.combinations + " сочетаний." +
      (data.incomplete ? " Пропущено из-за неполных данных — " + data.incomplete + "." : ""));
  }
  function basketPicker(p, v, load, saveBasket, editDate) {
    if (!v.quote || v.quote.partial || (!load && !v.basket_options)) return;
    const section = fold(p, "Сравнить корзины");
    section.className = "rr-picker";
    const content = el(section, "div");
    let pending = false, lateDeliveries;
    async function show() {
      if (!section.open || pending) return;
      pending = true;
      content.textContent = "Сравниваем цены и сроки…";
      try {
        const data = v.basket_options || await load();
        if (section.isConnected) {
          basketCards(content, v, data, lateDeliveries ? null : saveBasket, lateDeliveries, editDate);
          if (lateDeliveries) {
            const all = el(content, "button", "Все варианты корзин");
            all.type = "button";
            all.onclick = () => { lateDeliveries = null; show(); };
            content.prepend(all);
          }
        }
      } catch (error) {
        content.textContent = error.message || "Не удалось сравнить корзины.";
      } finally {
        pending = false;
      }
    }
    section.ontoggle = () => {
      if (section.open) show();
      else lateDeliveries = null;
    };
    return late => {
      lateDeliveries = late;
      if (section.open) show();
      else section.open = true;
      section.querySelector("summary").focus();
    };
  }
  function room(root, v, { act, loadBaskets, saveBasket, editDelivery, seller, exportActions } = {}) {
    const p = start(root),
      q = v.quote;
    if (!q) {
      audit(p, v.studio_audit, v.studio_conclusion, v.plan?.findings);
      if (v.limits) note(p, v.limits, true);
      if (!v.limits || v.plan?.preview?.length) preview(p, v);
      return;
    }
    const title = v.name + " · " + versionLabel(v);
    header(
      p,
      v.name,
      q.grand_total_minor,
      v.budget_minor,
      q.total_minor,
      v.schedule_view,
      Boolean(seller),
    );
    el(p.querySelector(".rr-hero"), "div", versionLabel(v), "end");
    if (q.partial) {
      note(
        p,
        "Известная часть · " +
          rub(q.known_minor) +
          ". Нужны данные по оставшимся позициям.",
        true,
      );
      if (v.scene?.wallpaper)
        note(p, "Выберите рулон в каталоге обоев или вернитесь к окраске.");
    }
    if (q.retail_suppliers?.length)
      note(p, "В смете условная доставка. Тарифы и наличие у продавцов не подтверждены.", true);
    if (q.furniture_minor)
      line(p, "Мебель сверх сметы ремонта", rub(q.furniture_minor));
    let openBaskets, openDate;
    audit(p, v.studio_audit, v.studio_conclusion, v.plan?.findings, box => {
      const late = v.studio_conclusion?.late_deliveries;
      const key = Object.keys(late || {}).find(id => Object.hasOwn(supplies, id));
      if (!key) {
        if (v.schedule_view?.rooms?.some(room => room.delay_days > 0) && v.schedule_view.items?.length) {
          const show = el(box, "button", "Открыть календарь");
          show.type = "button";
          show.onclick = () => {
            crew.open = true;
            crew.querySelector("summary").focus();
          };
        }
        return;
      }
      const actions = el(box, "div", "", "inputs");
      if (!q.partial && (loadBaskets || v.basket_options)) {
        const replace = el(actions, "button", "Найти замену");
        replace.type = "button";
        replace.onclick = () => openBaskets(late);
      }
      if (act || editDelivery) {
        const changeDate = el(actions, "button", "Изменить дату поставки");
        changeDate.type = "button";
        changeDate.onclick = () => openDate(key);
      }
    });
    if (!v.studio_audit && v.plan?.audit !== "passed")
      note(
        p,
        "Есть замечания к исходной смете. Проверьте их перед заказом.",
        true,
      );
    const d = fold(p, "Смета · " + q.lines.length + " поз.", true);
    if (q.wallpaper_m2)
      note(
        d,
        "Обои на одной стене · " +
          q.wallpaper_m2 +
          " м². Окраска · " +
          q.paint_m2 +
          " м².",
      );
    estimateLines(d, q, act, seller);
    if (seller) {
      const goods = q.lines.filter(item => ["material", "furniture"].includes(item.kind));
      const total = goods.every(item => Number.isFinite(item.amount_minor))
        ? goods.reduce((sum, item) => sum + item.amount_minor, 0) : null;
      line(d, "Материалы и товары", rub(total));
    }
    line(d, "Резерв " + q.reserve_percent + "%", rub(q.reserve_minor));
    line(d, "Ремонт с резервом", rub(q.total_minor));
    if (q.delta_minor) line(d, "К исходному плану", change(q.delta_minor));
    for (const w of q.warnings) note(d, w);
    openBaskets = basketPicker(p, v, loadBaskets, saveBasket,
      act || editDelivery ? key => openDate(key) : null);
    compare(p, v);
    for (const review of v.plan?.feedback || []) {
      const log = fold(p, "Исправления исходного плана · корзина " + review.basket);
      note(log, review.message);
      for (const step of review.attempts) {
        note(log, step.role + " · " + step.codes.join(", "));
        for (const message of step.messages || []) note(log, message);
        if (step.after) line(log, rub(step.before.total_minor) + " → " + rub(step.after.total_minor),
          date(step.before.finish_at) + " → " + date(step.after.finish_at));
      }
    }
    const crew = calendar(p, v.schedule_view) || fold(p, "Поставки");
    openDate = deliveries(crew, v, { act, editDelivery });
    exportText(exportActions || p, [
      title,
      q.partial ? "Известная часть · " + rub(q.known_minor) + ". Есть позиции без цены."
        : "Итого · " + rub(q.grand_total_minor),
      "Бюджет ремонта · " + rub(v.budget_minor),
      balance(v.budget_minor, q.total_minor),
      q.furniture_minor && q.total_minor != null && "Ремонт с резервом · " + rub(q.total_minor),
      q.furniture_minor && "Мебель · " + rub(q.furniture_minor),
      "Окончание · " + date(v.schedule_view?.finish_at) +
        (v.schedule_view?.provisional ? " · прогноз" : ""),
      v.studio_conclusion?.title,
      ...(v.studio_conclusion?.details || []),
      ...q.warnings,
    ]);
  }
  function apartment(root, v, openRoom) {
    const p = start(root, Boolean(openRoom)), f = v.portfolio;
    if (!f) {
      note(p, "Создайте первую комнату, чтобы увидеть расчёт квартиры.");
      return;
    }
    const q = f.selected;
    const partial = q.missing.length > 0;
    const rooms = v.rooms.map(r => {
      const priced = Number.isFinite(r.total_minor);
      const missing = q.missing_room_ids?.includes(r.id) ?? q.missing.includes(r.name);
      const amount = !priced ? "Нет полной сметы" : r.furniture_minor
        ? "Ремонт " + rub(r.repair_minor) + " · мебель " + rub(r.furniture_minor)
        : rub(r.total_minor);
      return { ...r, missing, priced, amount: amount + (missing && priced ? " · Не входит в сумму" : "") };
    });
    const shortages = q.shortages || [];
    const ready = rooms.filter(r => r.priced).length;
    const progress = "Рассчитано комнат · " + ready + " из " + f.count;
    const subtotal = partial && rooms.some(r => !r.missing && r.priced);
    const reason = shortages.length
      ? "Для общей закупки не хватает товара. Уточните остаток или выберите замену."
      : partial ? "Для общего итога завершите расчёт остальных комнат." : "";
    if (partial) {
      const hero = el(p, "div", "", "hero");
      el(hero, "b", progress);
      note(hero, reason, true);
      for (const warning of shortages) el(hero, "div", warning, "end");
      if (subtotal) {
        el(hero, "div", rub(q.known_minor), "price");
        el(hero, "div", "Включено в сумму ремонта без мебели", "end");
      }
    } else {
      header(p, "Вся квартира · комнат " + f.count, q.grand_total_minor,
        f.budget_minor, q.total_minor, q.schedule);
    }
    for (const r of rooms) {
      const row = el(p, "div", "", "row");
      if (openRoom) {
        row.classList.add("room-line");
        const action = !r.missing ? "" : !r.priced ? "Рассчитать · " : "Проверить · ";
        const link = el(row, "button", action + r.name);
        link.type = "button";
        link.onclick = () => openRoom(r.id);
      } else {
        el(row, "div", r.name);
      }
      el(row, "b", r.amount);
    }
    audit(p, q.audit, q.audit_conclusion);
    if (!partial) {
      line(p, "Ремонт отдельно по комнатам", rub(q.total_minor));
      line(p, "При общей закупке", rub(q.consolidated_minor),
        "Без мебели. Доставки и резерв сохранены.");
      if (q.savings_minor) line(p, "Экономия на упаковках", rub(q.savings_minor));
    }
    const d = q.items.length && fold(p,
      (partial ? "Предварительная закупка" : "Общая закупка") + " · " + q.items.length, !partial);
    for (const x of q.items)
      line(
        d,
        x.name + " × " + x.quantity + " " + unit(x.unit),
        rub(x.amount_minor),
        x.rooms.join(" · ") +
          (x.savings_minor ? " · вместо " + x.separate_quantity + " уп." : ""),
      );
    const details = f.warnings.filter(w => !shortages.includes(w));
    if (details.length) {
      const assumptions = fold(p, "Условия расчёта квартиры");
      for (const w of details) note(assumptions, w);
    }
    calendar(p, q.schedule, true);
    exportText(p, [
      "Вся квартира",
      partial ? progress : "Итого · " + rub(q.grand_total_minor),
      reason,
      ...shortages,
      subtotal && "Включено в сумму ремонта без мебели · " + rub(q.known_minor),
      ...rooms.map(r => r.name + " · " + r.amount),
      !partial && q.grand_total_minor !== q.total_minor && "Ремонт отдельно по комнатам · " + rub(q.total_minor),
      !partial && "При общей закупке без мебели · " + rub(q.consolidated_minor),
      !partial && q.savings_minor && "Экономия на упаковках · " + rub(q.savings_minor),
      q.schedule?.finish_at && "Окончание · " + date(q.schedule.finish_at) +
        (q.schedule.provisional ? " · прогноз" : ""),
      q.audit_conclusion?.title,
      ...(q.audit_conclusion?.details || []),
    ]);
  }
  window.StudioReport = { room, apartment, versionLabel, rub, unit };
})();
