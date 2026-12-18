"use strict";
const $ = (id) => document.getElementById(id);
const money = window.StudioReport.rub;
const date = (x) =>
  x
    ? new Date(x).toLocaleString("ru-RU", {
        timeZone: "Europe/Moscow",
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";
const busyPlan = ["designing", "planning", "procurement", "audit"];
const active = (r) =>
  ["running", "queued"].includes(r.status) || busyPlan.includes(r.plan?.status);
const uid = () => crypto.randomUUID();
// A hidden editor can return after concept selection. Never move its text to another action.
const drafts = new Map();
function draftKey(r, action) {
  const question = action === "answer" ? r.questions[0]?.id : "";
  return [r.id, action, question].join("/");
}
$("message").oninput = () => {
  const key = draftKey(room, $("mode").value);
  if ($("message").value) drafts.set(key, $("message").value);
  else drafts.delete(key);
};
let room,
  flat,
  scene,
  tab = "3D",
  busy = false,
  timer,
  epoch = 0,
  flash,
  selectedFile = "",
  photoLoading = false,
  group = "Все",
  stageKey = "";
function add(root, tag, text = "", cls = "") {
  const e = document.createElement(tag);
  e.className = cls;
  e.textContent = text;
  root.appendChild(e);
  return e;
}
function button(root, title, fn, cls = "") {
  const e = add(root, "button", title, cls);
  e.type = "button";
  e.onclick = fn;
  return e;
}
function line(root, a, b) {
  const x = add(root, "div", "", "line");
  add(x, "span", a);
  add(x, "span", b);
}
function note(root, text, cls = "muted") {
  if (text) add(root, "p", text, cls);
}
function box(root, title, open = false) {
  const e = add(root, "details");
  add(e, "summary", title);
  e.open = open;
  return e;
}
function warn(msg) {
  $("alert").textContent = msg;
  $("alert").hidden = false;
  clearTimeout(flash);
  flash = setTimeout(() => ($("alert").hidden = true), 7500);
}
async function request(path = "", body) {
  const res = await fetch(
    "/studio/api" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "Проверьте размеры и заполненные поля",
    );
  return data;
}
function switchPage(page) {
  for (const id of ["welcome", "workspace", "flat"]) $(id).hidden = id !== page;
  if (page !== "workspace") {
    scene?.dispose();
    scene = null;
    stageKey = "";
  }
}
function routes() {
  const nav = $("nav");
  nav.replaceChildren();
  button(
    nav,
    "Вся квартира",
    () => (location.hash = "flat"),
    location.hash === "#flat" ? "on" : "",
  );
  for (const r of flat.rooms)
    button(
      nav,
      r.name,
      () => (location.hash = r.id),
      location.hash === "#" + r.id ? "on" : "",
    );
}
async function load() {
  const seq = ++epoch;
  clearTimeout(timer);
  try {
    const f = await request();
    if (seq !== epoch) return;
    flat = f;
    routes();
    const id = location.hash.slice(1);
    if (id === "flat") {
      switchPage("flat");
      const root = $("flat");
      root.replaceChildren();
      add(root, "h1", "Моя квартира");
      window.StudioReport.apartment(root, f, id => (location.hash = id));
      return;
    }
    if (!id || id === "new") {
      switchPage("welcome");
      return;
    }
    if (!/^[a-f0-9]{32}$/.test(id)) throw Error("Комната не найдена");
    if (room?.id !== id) {
      tab = "3D";
      selectedFile = "";
      $("message").value = "";
    }
    const data = await request("/rooms/" + id);
    if (seq === epoch) render(data);
  } catch (e) {
    if (seq === epoch) {
      switchPage("welcome");
      warn(e.message);
    }
  }
}
function checkLater() {
  clearTimeout(timer);
  if (!active(room) && room.render?.state !== "pending") return;
  const prev = room;
  const seq = epoch;
  timer = setTimeout(async () => {
    if (seq !== epoch || room !== prev || busy) return;
    try {
      const next = await request("/rooms/" + prev.id);
      if (seq !== epoch || room !== prev || busy) return;
      if (
        next.status !== prev.status ||
        next.plan?.status !== prev.plan?.status ||
        next.version !== prev.version ||
        next.render?.state !== prev.render?.state
      )
        render(next);
      else checkLater();
    } catch (e) {
      warn(e.message);
      checkLater();
    }
  }, 1400);
}
async function act(action, extra = {}) {
  if (busy) return;
  const id = room.id;
  const submitted = ["edit", "answer", "style"].includes(action) ? draftKey(room, action) : null;
  const saving = action === "saveBasket";
  const removed = action === "product" && room.scene?.products.includes(extra.target)
    ? flat.products.find(product => product.id === extra.target) : null;
  busy = true;
  clearTimeout(timer);
  $("send").disabled = true;
  $("state").textContent =
    action === "style" ? "Дизайнер меняет интерьер…" : "Сохраняем действие…";
  try {
    const result = await request("/rooms/" + id + (saving ? "/baskets" : ""), {
      ...(saving ? {} : { action }),
      version: room.version,
      action_id: uid(),
      ...extra,
    });
    if (submitted && drafts.get(submitted) === extra.text) drafts.delete(submitted);
    if (location.hash !== "#" + id) return;
    if (action === "render") {
      tab = "Фото";
      if (result.render?.state === "ready") selectedFile = "";
    } else if (["restore", "style", "product", "choose"].includes(action)) {
      tab = "3D";
      selectedFile = "";
    }
    render(result, removed);
    if (saving) $("workspace").scrollIntoView({ block: "start" });
  } catch (e) {
    if (location.hash === "#" + id) {
      warn(e.message);
      if (saving || (action === "product" && extra.version != null)) await load();
      else if (room?.id === id) render(room);
    }
  } finally {
    busy = false;
    $("send").disabled = false;
    if (location.hash === "#" + id) checkLater();
  }
}
// Re-encode pixels locally. No original file, filename or EXIF is sent to Studio.
async function productPhoto(file) {
  if (!["image/jpeg", "image/png", "image/webp"].includes(file.type) || file.size > 10000000)
    throw Error("Выберите JPG, PNG или WebP до 10 МБ.");
  const image = await createImageBitmap(file);
  try {
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    let scale = Math.min(1, 1280 / Math.max(image.width, image.height));
    for (let i = 0; i < 6; i++, scale *= 0.75) {
      canvas.width = Math.max(1, Math.round(image.width * scale));
      canvas.height = Math.max(1, Math.round(image.height * scale));
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL("image/png");
      // Together with a 3D snapshot and JSON this fits the 5 MB proxy limit.
      if (data.startsWith("data:image/png;base64,") && data.length <= 1600000) return data;
    }
    throw Error("Не удалось уменьшить фото. Попробуйте другое.");
  } finally {
    image.close();
  }
}

function photoControls(panel, r) {
  const options = r.image_options || [];
  const ready = r.render?.state === "ready";
  const pending = r.render?.state === "pending";
  const fit = r.scene.sofa_fit;
  if (fit?.message) note(panel, fit.message, fit.fits ? "muted" : "warn");
  if (r.render?.error) note(panel, r.render.error, "warn");
  if (ready && tab !== "Фото")
    button(panel, "Открыть готовую иллюстрацию", () => {
      tab = "Фото";
      media(r);
    });
  if (!pending && options.length && (!ready || options.length > 1)) {
    const saved = add(panel, "div", "", "row photo-options");
    add(saved, "small", "Сохранённые фото · бесплатно");
    let index = 0;
    for (const item of options) {
      const current = item.id === r.render?.id;
      const title = item.has_reference ? "Примерка " + ++index : "Без фото товара";
      const choice = button(saved, title, () => {
        if (current) {
          tab = "Фото";
          media(r);
        } else act("render", { target: "photo:" + item.id });
      }, current ? "on" : "");
      choice.disabled = (current && tab === "Фото") || active(r);
    }
  }
  if (pending) return note(panel, "Дизайнер готовит изображение…");
  if (!r.images_available) return;
  if (fit && !fit.fits) return;
  if (active(r)) return note(panel, "Примерка станет доступна после расчёта.");
  const extra = box(panel, "Примерить товар по фото", !!selectedFile || photoLoading);
  note(extra, "Выберите снимок одного предмета без людей и личных данных. JPG, PNG или WebP до 10 МБ. Примерка не меняет размеры, покупки и смету.");
  const file = add(extra, "input");
  file.type = "file";
  file.accept = "image/png,image/jpeg,image/webp";
  file.setAttribute("aria-label", "Фото товара");
  file.disabled = photoLoading;
  file.onchange = async () => {
    const candidate = file.files[0];
    if (!candidate || busy || photoLoading) return;
    selectedFile = "";
    photoLoading = true;
    const seq = epoch;
    media(r);
    try {
      const data = await productPhoto(candidate);
      if (epoch === seq && room === r) selectedFile = data;
    } catch (e) {
      if (epoch === seq) warn(e.name === "Error" ? e.message : "Не удалось открыть изображение.");
    } finally {
      photoLoading = false;
      if (room && location.hash === "#" + room.id) media(room);
    }
  };
  if (photoLoading) return note(extra, "Подготавливаем фото на устройстве…");
  if (selectedFile) {
    const preview = add(extra, "div", "", "row photo-preview");
    const image = add(preview, "img");
    image.src = selectedFile;
    image.alt = "Выбранное фото товара";
    button(preview, "Убрать фото", () => {
      selectedFile = "";
      media(r);
    });
  }
  if (!selectedFile && options.some((item) => !item.has_reference)) return;
  const title = selectedFile
    ? "Примерить по фото · платный вызов Gemini"
    : options.length || r.render?.has_reference
      ? "Создать без фото товара · платный вызов Gemini"
      : "Создать фото · платный вызов Gemini";
  const payload = [selectedFile && "фото товара", "описание комнаты", scene && "кадр 3D"];
  note(panel, "По кнопке в Gemini отправим " + payload.filter(Boolean).join(", ") + ". Повтор того же варианта бесплатный.");
  button(panel, title, () => {
    const snapshot = scene?.snapshot() || "";
    if (snapshot.length > 3200022) return warn("Снимок слишком большой. Уменьшите окно.");
    act("render", { snapshot, reference: selectedFile, target: selectedFile ? "" : "base" });
  }, "primary");
}

function media(r) {
  const tabs = $("tabs");
  tabs.replaceChildren();
  const img = r.render?.state === "ready" ? r.render.id : r.previous_image;
  for (const mode of ["3D", "Фото"]) {
    const view = button(tabs, mode === "3D" ? mode : "Иллюстрация", () => {
      tab = mode;
      media(r);
    }, tab === mode ? "on" : "");
    view.setAttribute("aria-pressed", String(tab === mode));
  }
  const key = JSON.stringify([r.id, r.scene, tab, img, r.render?.state, r.images_available]);
  if (stageKey !== key) {
    stageKey = key;
    scene?.dispose();
    scene = null;
    const stage = $("stage");
    stage.replaceChildren();
    stage.classList.toggle("compact", !r.scene || (tab === "Фото" && !img));
    if (!r.scene)
      note(
        stage,
        "Уточните длину, ширину, высоту и площадь проёмов. После этого здесь появится комната.",
      );
    else if (tab === "3D") scene = window.mountRoom(stage, r.scene);
    else if (img) {
      const pic = add(stage, "img");
      pic.alt = "Иллюстрация дизайнера";
      pic.src = "/studio/api/rooms/" + r.id + "/images/" + img;
    } else
      note(
        stage,
        r.render?.state === "pending"
          ? "Готовим визуализацию. Можно переключиться на 3D."
          : r.images_available
            ? "Иллюстрация по описанию комнаты. Для нужного ракурса запустите создание из 3D."
            : "Создание иллюстраций сейчас недоступно. Комнату можно посмотреть в 3D.",
      );
  }
  const panel = $("visual");
  panel.replaceChildren();
  const h = $("history");
  h.replaceChildren();
  if (!r.scene) return;
  const s = r.scene;
  const palette = add(panel, "div", "", "row");
  for (const c of [s.wall, s.floor, s.sofa]) {
    const e = add(palette, "span", "", "swatch");
    e.style.backgroundColor = c;
  }
  add(
    palette,
    "b",
    s.length +
      " × " +
      s.width +
      " × " +
      s.height +
      " м · " +
      (s.wallpaper ? "Обои" : "Окраска") +
      " · " +
      (s.layout === "straight" ? "Прямая" : "Диагональная") +
      " укладка",
  );
  if (r.shopping) {
    const link = button(panel, "Товары", () => {
      $("shop").focus({ preventScroll: true });
      $("shop").scrollIntoView();
    }, "catalog-link");
    link.setAttribute("aria-label", "Товары");
    link.setAttribute("aria-controls", "shop");
  }
  note(panel, s.description);
  note(
    panel,
    tab === "Фото" && img && r.render?.state !== "ready"
      ? "Иллюстрация предыдущей версии. Для новой отделки запустите генерацию."
      : "Мебель условная. Точное положение окон и дверей не задано.",
  );
  photoControls(panel, r);
  add(h, "small", "История оформления");
  for (const v of r.versions) {
    const selected = v.revision === r.active_revision;
    const b = button(
      h,
      "",
      () => act("restore", { target: String(v.revision) }),
      selected ? "on" : "",
    );
    b.disabled = selected;
    if (selected) b.setAttribute("aria-current", "true");
    add(b, "span", v.note);
    if (v.detail) add(b, "small", v.detail);
    b.title = ["Версия оформления " + v.revision, v.note, v.detail].filter(Boolean).join(" · ");
  }
}
function confirmSummary(root, r) {
  const values = Object.fromEntries(r.review.map(row => [row.field, row]));
  const show = key => values[key]?.display_value;
  if (!r.scope) line(root, "Работы", "Подготовка, окраска стен и ламинат");
  if (show("region")) line(root, "Город", show("region"));
  const size = ["length", "width", "height"].map(k => show("room." + k + "_m"));
  if (size.every(Boolean)) line(root, "Размеры", size.join(" × "));
  if (show("room.openings_m2")) line(root, "Проёмы", show("room.openings_m2"));
  if (show("room.surface_condition")) line(root, "Основание", show("room.surface_condition"));
  line(root, "Бюджет", show("budget_minor"));
  line(root, "Сроки", show("start_date") + " — " + show("deadline"));
  const days = values["calendar.work_weekdays"];
  const hours = values["calendar.hours_per_day"];
  const start = values["calendar.day_start_hour"];
  if (days && hours && start) {
    const weekdays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
    const shift = String(start.value).padStart(2, "0") + ":00";
    const proposed = r.review.some(x => x.field.startsWith("calendar.") && x.proposed);
    line(root, proposed ? "Предлагаемый график" : "График бригады",
      days.value.map(d => weekdays[d]).join(", ") + " · с " + shift + " мск · " + hours.value + " ч/день");
  }
  for (const warning of r.warnings || []) note(root, warning, "warn");
  for (const row of r.review)
    if (row.conflicted || (["excluded_work", "hard_preferences"].includes(row.field) && row.value?.length))
      note(root, row.label + " · " + row.display_value, "warn");
}
function controls(r, previous) {
  const root = $("flow");
  root.replaceChildren();
  const p = r.plan;
  const choosing = p?.status === "choosing";
  root.classList.toggle("choosing", choosing);
  add(root, "h2", choosing ? "Варианты ремонта" : "Прораб");
  note(root, r.scope, "warn");
  note(root, r.error?.message || p?.error, "warn");
  const confirming = r.status === "ready_to_confirm";
  root.classList.toggle("confirming", confirming);
  if (confirming) confirmSummary(root, r);
  const details = box(root, confirming ? "Все требования и график" : "Требования");
  for (const row of r.review) line(details, row.label, row.display_value);
  for (const x of r.changes)
    note(
      confirming ? root : details,
      x.label + " · " + x.before_display + " → " + x.after_display,
      "good",
    );
  if (active(r)) {
    note(root, "Идёт расчёт. Можете вернуться к комнате позже.");
    button(root, "Остановить", () => act("cancel"));
  } else if (r.status === "waiting_input") {
    const q = r.questions[0];
    note(root, q?.message);
    if (q?.field_path === "correction")
      note(root, "Внесите исправление через «Изменить требования».");
  } else if (confirming) {
    button(root, "Подтвердить требования", () => act("confirm"), "primary");
  } else if (["failed", "cancelled", "interrupted"].includes(r.status))
    button(root, "Повторить бриф", () => act("retry"));
  else if (r.status === "confirmed" && !r.scope) {
    if (!p || ["failed", "interrupted"].includes(p.status)) {
      button(
        root,
        r.resume
          ? "Пересчитать согласованный вариант"
          : "Рассчитать две концепции",
        () => act("design"),
        "primary",
      );
    } else {
      if (r.limits) note(root, r.limits, "warn");
      const chosen = p.concept && r.quote;
      const panel = chosen ? box(root, "Сменить вариант") : root;
      const common = p.options[0]?.description;
      const sameDescription = p.options.every(o => o.description === common);
      if (sameDescription) note(panel, common);
      if (p.preview.some(x => x.with_finish))
        note(panel, "С учётом выбранных товаров." +
          (p.preview.some(x => x.furniture_minor) ? " Лимит ремонта не включает мебель." : ""));
      for (const option of p.options) {
        if (chosen && p.concept === option.id) continue;
        const preview = p.preview.find((x) => x.concept_id === option.id);
        const row = add(panel, "div", "", "card pad room-line");
        add(
          row,
          "h3",
          option.name +
            " · " +
            (option.id === "calm" ? "Прямая укладка" : "Диагональная укладка"),
        );
        if (!sameDescription) note(row, option.description);
        if (preview?.status === "incomplete")
          note(row, "Недостаточно данных для полной сметы с этой отделкой.", "warn");
        if (preview?.total_minor != null) {
          line(row, money(preview.total_minor),
            (preview.provisional ? "Прогноз · " : "") + date(preview.finish_at));
          if (preview.budget_gap_minor)
            note(
              row,
              "Сверх лимита " + money(preview.budget_gap_minor),
              "warn",
            );
          if (preview.deadline_met === false) note(row, "Позже срока", "warn");
        }
        if (p.concept !== option.id || (p.total_minor && !r.quote))
          button(
            row,
            choosing ? "Выбрать вариант" : "Рассчитать вариант",
            () => act("choose", { target: option.id }),
          );
        else add(row, "small", "Текущая укладка");
      }
      for (const t of p.tradeoffs) {
        const changes = [];
        if (t.patch.budget_minor) changes.push("лимит ремонта " + money(t.patch.budget_minor));
        if (t.patch.deadline) changes.push("срок до " + t.patch.deadline.split("-").reverse().join("."));
        if (t.grand_total_minor != null) {
          const selected = r.quote.lines.filter(x => x.product_id).map(x => x.name);
          if (selected.length) note(root, "Останутся в смете · " + selected.join(", "));
          if (t.furniture_minor)
            note(root, "С мебелью " + money(t.grand_total_minor) + ". Мебель вне лимита ремонта.");
        }
        note(root, (t.provisional ? "Прогноз · " : "Окончание · ") + date(t.finish_at));
        button(root, "Предложить " + changes.join(" и "), () => act("resolve", { target: t.id }));
      }
    }
  }
  if (r.status === "blocked_scope")
    note(
      root,
      "Смета поддерживает окраску и ламинат. Остальные варианты можно изучить в 3D.",
    );
  const mode = $("mode");
  const priorMode = mode.value;
  const keepMode = previous?.id === r.id &&
    ((previous.status === r.status && (previous.plan?.status === "choosing") === choosing) ||
      drafts.has(draftKey(r, priorMode)));
  mode.replaceChildren();
  const choice = (v, t) => {
    const x = add(mode, "option", t);
    x.value = v;
  };
  if (
    r.status === "waiting_input" &&
    r.questions[0]?.field_path !== "correction"
  )
    choice("answer", "Ответить на вопрос");
  if (r.scene && !confirming && !choosing) choice("style", "Изменить интерьер");
  $("send").classList.toggle("primary", !confirming);
  choice("edit", "Изменить требования");
  if (
    keepMode &&
    Array.from(mode.options).some((option) => option.value === priorMode)
  )
    mode.value = priorMode;
  mode.onchange = () => {
    $("message").value = drafts.get(draftKey(r, mode.value)) || "";
    $("message").placeholder =
      mode.value === "answer"
        ? "Введите ответ"
        : mode.value === "edit"
          ? "Например, бюджет теперь 80 000 рублей"
          : "Сделай стены светлее, оставь пол";
  };
  mode.onchange();
  const chat = $("chat");
  chat.hidden = active(r) || choosing;
  if (choosing && !active(r)) {
    const edit = button(root, "", () => {
      showEditor(chat.hidden);
      if (!chat.hidden) $("message").focus();
    });
    edit.setAttribute("aria-controls", "chat");
    function showEditor(open) {
      chat.hidden = !open;
      edit.textContent = open ? "Свернуть форму" : "Изменить требования";
      edit.setAttribute("aria-expanded", String(open));
    }
    showEditor(Boolean(keepMode && priorMode === "edit" && $("message").value.trim()));
  }
}
function renderSteps(root, plan) {
  add(root, "h2", "Ход расчёта");
  const stages = add(root, "div", "", "row");
  const names = ["Бриф", "Дизайнер", "Выбор", "Технолог", "Снабжение", "Смета", "Календарь", "Контроль"];
  names.forEach((name, i) => {
    const done = plan.steps[i];
    add(stages, "span", (done ? "✓ " : "") + name, done ? "pill" : "pill wait");
  });
}
function report(r) {
  const root = $("results");
  root.replaceChildren();
  const p = r.plan;
  if (!p) return;
  if (p.total_minor == null) return renderSteps(root, p);
  const exportActions = r.quote ? add(box(root, "Экспорт"), "div", "", "row") : null;
  if (exportActions) window.StudioDocs.actions(exportActions, r);
  const details = add(root, "div");
  window.StudioReport.room(details, r, {
    act,
    exportActions,
    loadBaskets: () => request(
      "/rooms/" + r.id + "/baskets?" +
        new URLSearchParams({ version: r.version, run: p.run }),
    ),
    saveBasket: (key) => {
      if (r === room && location.hash === "#" + r.id)
        return act("saveBasket", { run: p.run, key });
    },
  });

  const base = box(root, "Базовая смета под окраску · №" + p.revision);
  const grid = add(base, "div", "", "grid");
  const a = add(grid, "div", "", "card pad");
  add(a, "h3", "Расчёт под окраску · учебные цены");
  line(a, "С резервом", money(p.total_minor));
  line(a, "Лимит", money(r.budget_minor));
  const diff = r.budget_minor - p.total_minor;
  line(a, diff < 0 ? "Превышение" : "Остаток", money(Math.abs(diff)));
  const supplies = {
    "prep-req": "Подготовительный комплект",
    "paint-req": "Краска",
    "floor-req": "Ламинат",
  };
  for (const item of p.purchases) {
    const count = item.pack_count ?? item.packs ?? "";
    line(
      a,
      supplies[item.requirement_id] || item.offer_id,
      count + " уп. · " + money(item.amount_minor),
    );
    a.lastChild.title = item.offer_id;
  }
  const b = add(grid, "div", "", "card pad");
  add(b, "h3", "График · Москва");
  for (const t of p.tasks)
    line(
      b,
      {
        prepare: "Подготовка",
        "paint-task": "Окраска",
        "floor-task": "Ламинат",
      }[t.task_id] || t.task_id,
      date(t.start_at) + " — " + date(t.finish_at || t.end_at),
    );
  const c = add(grid, "div", "", "card pad");
  add(
    c,
    "h3",
    "Контроль · " +
      {
        incomplete: "нужно уточнить",
        failed: "есть ошибки",
        passed: "пройден",
      }[p.audit],
  );
  for (const x of p.findings) note(c, x.message);
  const progress = box(root, "Технические подробности");
  renderSteps(progress, p);
  button(progress, "Скачать сводку JSON", () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(
      new Blob([JSON.stringify(r, null, 2)], { type: "application/json" }),
    );
    a.download = "room.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
}
async function previewCatalogProduct(r, p, card, trigger) {
  const previous = $("catalog-preview");
  if (previous) {
    const sameProduct = previous.parentElement === card;
    previous.closest("article").querySelector("[aria-expanded=true]").setAttribute("aria-expanded", "false");
    previous.remove();
    if (sameProduct) return;
  }
  trigger.setAttribute("aria-expanded", "true");
  const panel = add(card, "section", "", "catalog-preview");
  panel.id = "catalog-preview";
  panel.setAttribute("aria-label", "Предпросмотр сметы");
  const close = () => {
    panel.remove();
    trigger.setAttribute("aria-expanded", "false");
    trigger.focus();
  };
  add(panel, "h4", "Предварительная смета");
  const content = add(panel, "div", "Считаем смету…");
  content.setAttribute("aria-live", "polite");
  const actions = add(panel, "div", "", "row");
  const dismiss = button(actions, "Закрыть просмотр", close);
  try {
    const data = await request("/rooms/" + r.id + "/product-preview?" +
      new URLSearchParams({ version: r.version, product: p.id }));
    if (room !== r || !panel.isConnected) return;
    content.replaceChildren();
    line(content, "Текущий итог", money(data.current_minor));
    line(content, "Итог с заменой", money(data.total_minor));
    if (data.delta_minor != null)
      line(content, "Разница", (data.delta_minor > 0 ? "+" : "") + money(data.delta_minor));
    if (data.repair_minor != null && r.budget_minor != null && data.repair_minor > r.budget_minor)
      note(content, "Бюджет ремонта будет превышен на " + money(data.repair_minor - r.budget_minor), "warn");
    const item = data.item;
    const quantity = item.quantity == null ? "" : " · " + item.quantity + " " + window.StudioReport.unit(item.unit);
    line(content, "Товар" + quantity, money(item.total_minor));
    note(content, "Наличие не подтверждено. Уточните у продавца цену и дату доставки.");
    if (data.total_minor != null) note(content, "В новый итог включена условная доставка из базовой сметы.");
    if (item.sale_rolls_at_capture != null)
      note(content, "В снимке магазина — " + item.sale_rolls_at_capture + " рул. Дата снимка — " + item.checked_on + ".");
    if (data.missing.length)
      note(content, "Для полного итога нужны данные по позициям «" + data.missing.join("», «") + "».");
    else if (!r.quote) note(content, "Общий итог появится после расчёта плана.");
    if (item.quantity == null || item.total_minor == null) note(content, item.note);
    const apply = button(actions, "Применить к смете", async () => {
      if (busy || room !== r || !panel.isConnected) return;
      apply.disabled = dismiss.disabled = true;
      apply.textContent = "Применяем…";
      await act("product", { target: p.id, version: r.version });
    }, "primary");
    apply.disabled = !data.can_apply || active(r);
    actions.prepend(apply);
  } catch (e) {
    content.textContent = e.message;
  }
}
function removalNotice(root, r, product) {
  const box = add(root, "div", "", "card pad");
  box.setAttribute("role", "status");
  add(box, "strong", "Убрали из покупок «" + product.name + "»");
  const states = {
    laminate: "Пол — ламинат, " + (r.scene.layout === "diagonal" ? "диагональная" : "прямая") +
      " укладка. Оттенок на схеме сохранён.",
    wallpaper: r.scene.wallpaper ? "В оформлении остались обои на одной стене." : "Стены под окраску.",
    paint: r.scene.wallpaper ? "Одна стена с обоями, остальные под окраску." : "Цвет окраски на схеме сохранён.",
    sofa: "Диван остаётся в оформлении комнаты.",
  };
  note(box, states[product.category]);
  if (product.category === "wallpaper" && r.scene.wallpaper)
    note(box, "Для полного итога выберите рулон с известными ценой, шириной, длиной и раппортом или вернитесь к окраске.");
  else if (!r.quote)
    note(box, "Для полного итога завершите расчёт плана комнаты.");
  else if (r.quote.grand_total_minor != null) {
    const base = product.category === "laminate" || product.category === "paint";
    note(box, (base ? "В смете снова используется позиция базового расчёта. " : "") +
      "Текущий итог — " + money(r.quote.grand_total_minor) + ".");
  } else {
    const missing = r.quote.lines.filter(line => line.amount_minor == null).map(line => line.name);
    if (missing.length) note(box, "Для полного итога нужны данные по позициям «" + missing.join("», «") + "».");
  }
}
function catalog(r, removed) {
  const root = $("shop");
  root.replaceChildren();
  if (!r.shopping) return;
  root.tabIndex = -1;
  add(root, "h2", "Товары из магазинов");
  note(
    root,
    "Цены из снимка 16 декабря 2026 года. Вариант подставляет товары вместо учебных позиций. Наличие уточните у продавца.",
  );
  if (removed) removalNotice(root, r, removed);
  const list = r.shopping.items;
  if (list.length) {
    const summary = add(root, "div", "", "card pad");
    add(summary, "h3", "Выбрано на " + money(r.shopping.subtotal_minor));
    for (const i of list) {
      line(summary, i.name + " × " + (i.quantity ?? "—"), money(i.total_minor));
      note(summary, i.note);
    }
    note(
      summary,
      "«Убрать из покупок» исключит товар из списка. Оформление комнаты сохранится.",
    );
    for (const n of r.shopping.warnings) note(summary, n);
  }
  const categories = {
    laminate: "Пол",
    wallpaper: "Обои",
    paint: "Краска",
    sofa: "Диваны",
  };
  const filters = add(root, "div", "", "row");
  for (const name of ["Все", ...Object.values(categories)])
    button(
      filters,
      name,
      () => {
        group = name;
        catalog(r, removed);
      },
      name === group ? "on" : "",
    );
  const grid = add(root, "div", "", "grid");
  for (const p of flat.products.filter(
    (p) => group === "Все" || categories[p.category] === group,
  )) {
    const chosen = r.scene.products.includes(p.id);
    const x = add(grid, "article", "", "card pad" + (chosen ? " on" : ""));
    add(x, "small", p.shop + " · " + p.sku);
    add(x, "h3", p.name);
    note(x, p.description);
    add(x, "b", money(p.price_minor) + " / " + p.unit);
    const row = add(x, "div", "", "row");
    if (chosen) button(row, "Убрать из покупок", () => act("product", { target: p.id }), "on");
    else {
      const tryOn = button(row, "Примерить", () => previewCatalogProduct(r, p, x, tryOn));
      tryOn.setAttribute("aria-expanded", "false");
    }
    const a = add(row, "a", "У продавца ↗");
    a.href = p.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  }
}
function basketStatus(data) {
  const banner = $("basket-status");
  const previous = data.timeline?.[0];
  const plan = data.plan;
  banner.replaceChildren();
  banner.hidden = true;
  if (!previous?.basket_revision || previous.basket_revision !== plan?.revision ||
      data.version !== previous.version + 1) return;
  banner.hidden = false;
  banner.className = "";
  if (active(data)) {
    banner.textContent = "Пересчитываем смету и график. Затем проверим новый план.";
  } else if (data.quote?.grand_total_minor != null) {
    add(banner, "strong", "Новая смета сохранена · №" + plan.revision);
    add(banner, "div", money(previous.total_minor) + " → " +
      money(data.quote.grand_total_minor) + " · Окончание работ " + date(data.schedule_view?.finish_at));
    if (plan.audit !== "passed")
      add(banner, "div", "Есть замечания к расчёту. Проверьте их перед закупкой.");
  } else {
    banner.className = "warn";
    banner.textContent = plan.error || "Не удалось пересчитать смету. Прежний план сохранён.";
  }
}
function render(data, removed) {
  const previous = room;
  if (previous?.id !== data.id || previous?.active_revision !== data.active_revision ||
      previous?.brief_version !== data.brief_version ||
      (previous?.render?.state === "pending" && data.render?.state === "ready"))
    selectedFile = "";
  room = data;
  switchPage("workspace");
  basketStatus(data);
  $("name").textContent = data.name;
  $("state").textContent =
    data.studio_conclusion?.title || data.plan?.audit_conclusion?.title || {
      designing: "Дизайнер готовит варианты",
      planning: "Технолог составляет план",
      procurement: "Считаем закупки",
      audit: "Проверяем календарь",
      completed: "Расчёт готов",
      constraints_unresolved: "Есть замечания",
      choosing: "Выберите вариант",
    }[data.plan?.status] || data.label;
  const amount = $("amount");
  amount.replaceChildren();
  if (data.quote?.grand_total_minor != null) {
    add(amount, "strong", money(data.quote.grand_total_minor));
    add(amount, "small", "Ваш вариант · предварительно");
    if (!data.quote.partial)
      button(amount, "Сравнить корзины", () => {
        const picker = $("results").querySelector(".rr-picker");
        if (!picker) return;
        picker.open = true;
        picker.querySelector("summary").focus({ preventScroll: true });
        picker.scrollIntoView({ block: "start" });
      });
  } else if (data.budget_minor)
    add(amount, "small", "Бюджет " + money(data.budget_minor));
  media(data);
  controls(data, previous);
  if (data.scene?.wallpaper)
    button($("flow"), "Вернуться к окраске", () => act("paint"));
  report(data);
  catalog(data, removed);
  checkLater();
}
$("new").onclick = () => {
  location.hash = "new";
  $("create").reset();
  $("dimensions").open = $("import").open = false;
};
$("example").onclick = () => {
  const form = $("create");
  const f = form.elements;
  const filled = Array.from(f).some(input =>
    input instanceof HTMLSelectElement ? input.selectedIndex > 0 : Boolean(input.value?.trim()));
  if (filled && !confirm("Заменить введённые данные примером? Обмер и выбранные файлы тоже будут очищены."))
    return;
  form.reset();
  $("import").open = false;
  for (const [k, v] of Object.entries({
    name: "Гостиная",
    brief:
      "Покрасить стены и уложить ламинат. Нравятся светлые спокойные цвета.",
    "room.length_m": 5,
    "room.width_m": 4,
    "room.height_m": 2.7,
    "room.openings_m2": 3,
    rub: 73000,
    region: "Москва",
    start_date: "2027-02-01",
    deadline: "2027-02-15",
    "room.surface_condition": "prepared",
    kind: "living",
  }))
    f.namedItem(k).value = v;
  $("dimensions").open = true;
};
$("create").addEventListener("invalid", (event) => {
  const section = event.target.closest("details");
  if (section) section.open = true;
}, true);
function nextRoomName(type) {
  const names = new Set((flat?.rooms || []).map(room => room.name.trim().toLocaleLowerCase("ru")));
  let name = type;
  for (let n = 2; names.has(name.toLocaleLowerCase("ru")); n++) name = type + " " + n;
  return name;
}
$("create").onsubmit = async (e) => {
  e.preventDefault();
  if (busy) return;
  const values = Object.fromEntries(new FormData(e.target));
  const { name, kind, brief, rub, ...fields } = values;
  for (const k in fields) if (!fields[k]) delete fields[k];
  if (rub) fields.budget_minor = Number(rub) * 100;
  busy = true;
  const btn = e.target.querySelector("button.primary");
  btn.disabled = true;
  try {
    const r = await request("/rooms", {
      name: name.trim() || nextRoomName(e.target.elements.kind.selectedOptions[0].textContent),
      kind,
      action_id: uid(),
      brief: { text: brief, fields },
    });
    location.hash = r.id;
  } catch (error) {
    warn(error.message);
  } finally {
    busy = false;
    btn.disabled = false;
  }
};
$("chat").onsubmit = (e) => {
  e.preventDefault();
  const mode = $("mode").value;
  act(mode, {
    text: $("message").value,
    target: mode === "answer" ? room.questions[0].id : "",
  });
};
window.onhashchange = load;
load();
