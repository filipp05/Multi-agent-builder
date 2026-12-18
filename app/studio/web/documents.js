(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const form = byId("create"),
    output = byId("extracted"),
    picker = byId("files");
  const text = byId("measures"),
    extract = byId("extract");
  const fields = {
    "room.length_m": ["Длина", "м"],
    "room.width_m": ["Ширина", "м"],
    "room.height_m": ["Высота", "м"],
    "room.openings_m2": ["Проёмы", "м²"],
  };
  const labels = {
    preparation: "Подготовка",
    painting: "Окраска",
    paint: "Краска",
    installation: "Укладка",
    laminate: "Ламинат",
    delivery: "Доставка",
  };
  const money = (n) =>
    n == null
      ? "Не указано"
      : (n / 100).toLocaleString("ru-RU", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        }) + " ₽";
  const add = (root, tag, value = "") => {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = value;
    root.append(node);
    return node;
  };
  function button(root, title, fn) {
    const control = add(root, "button", title);
    control.type = "button";
    control.addEventListener("click", fn);
    return control;
  }
  function evidence(root, rows, title = "Показать источник") {
    const details = add(root, "details");
    add(details, "summary", title);
    for (const row of rows)
      add(
        details,
        "p",
        "Стр. " + row.page + ", строка " + row.line + " · " + row.text,
      );
  }
  function dimensions(result) {
    add(output, "h3", result.document.title);
    add(
      output,
      "p",
      "Сверьте значения с источником. Существующие размеры не заменяются без вашего выбора.",
    );
    const selections = [];
    for (const [key, [name, unit]] of Object.entries(fields)) {
      const field = result.fields[key],
        issue = result.issues[key];
      const input = form.elements.namedItem(key);
      const old = input.value;
      const row = add(output, "div");
      if (!field && issue?.status !== "conflicting") {
        add(row, "p", name + " · не найдено. Введите вручную.");
        continue;
      }
      const label = add(
        row,
        "label",
        name +
          (field ? "" : " · разные значения") +
          (old ? " · сейчас " + old + " " + unit : ""),
      );
      const select = add(label, "select");
      select.setAttribute("aria-label", "Перенести · " + name);
      add(select, "option", "Не переносить").value = "";
      const options = field
        ? { [field.value]: field.evidence }
        : issue.candidates;
      for (const [value, locations] of Object.entries(options)) {
        const title = value.replace(".", ",") + " " + unit;
        add(select, "option", title).value = value;
        evidence(row, locations, "Источник · " + title);
      }
      if (field && !old) select.value = field.value;
      selections.push({ input, select, old });
    }
    if (!selections.length) {
      add(
        output,
        "p",
        "Нужны подписи и единицы измерения, например «Длина 450 см».",
      );
      return;
    }
    const apply = button(output, "Перенести выбранные размеры", () => {
      const active = selections.filter((x) => x.select.value);
      if (!active.length) {
        status.textContent = "Выберите хотя бы один размер.";
        return;
      }
      if (active.some((x) => x.input.value !== x.old)) {
        status.textContent =
          "Форма изменилась. Разберите обмер ещё раз, чтобы сверить новые значения.";
        return;
      }
      for (const { input, select } of active) {
        input.value = select.value;
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
      active[0].input.closest("details").open = true;
      status.textContent =
        "Перенесено полей — " +
        active.length +
        ". Проверьте форму перед созданием комнаты.";
      apply.disabled = true;
      for (const { select } of selections) select.disabled = true;
    });
    const status = add(output, "p");
  }
  function compare({ documents, categories }) {
    add(output, "h3", "Сравнение смет");
    add(
      output,
      "p",
      "Сверьте объёмы и единицы. Пропуски не означают нулевую цену. Итог подрядчика показан отдельно.",
    );
    for (const key of [...categories, "total"]) {
      const section = add(output, "details");
      section.open = key === "total";
      add(section, "summary", labels[key] || "Итого по документу");
      for (const doc of documents) {
        const rows =
          key === "total"
            ? [doc.stated_total].filter(Boolean)
            : doc.categories[key];
        const line = add(section, "div");
        line.className = "line";
        add(line, "span", doc.document.title);
        add(
          line,
          "span",
          rows.length
            ? rows.map((x) => money(x.amount_minor)).join(" · ")
            : "Не указано",
        );
        if (rows.length)
          evidence(
            section,
            rows.map((x) => x.evidence),
            rows.length > 1
              ? "Несколько строк · проверить состав"
              : "Показать источник",
          );
      }
    }
    for (const doc of documents)
      if (doc.unmapped.length)
        evidence(
          output,
          doc.unmapped,
          "Без категории · " +
            doc.document.title +
            " (" +
            doc.unmapped.length +
            ")",
        );
  }
  function pdf(file) {
    if (!file.size || file.size > 750000 || !/\.pdf$/i.test(file.name))
      throw Error("Выберите непустые PDF не более 750 КБ каждый.");
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () =>
        resolve({
          title: file.name.slice(0, 120),
          pdf_base64: reader.result.split(",")[1],
        });
      reader.onerror = () =>
        reject(Error("Не удалось прочитать PDF. Выберите его заново."));
      reader.readAsDataURL(file);
    });
  }
  let revision = 0;
  function clear() {
    revision++;
    extract.disabled = false;
    output.replaceChildren();
  }
  output.style.overflowWrap = "anywhere";
  picker.addEventListener("change", clear);
  text.addEventListener("input", clear);
  form.addEventListener("reset", clear);
  const reset = button(
    form.querySelector("#import"),
    "Очистить документы",
    () => {
      picker.value = "";
      text.value = "";
      clear();
    },
  );
  extract.after(reset);
  extract.addEventListener("click", async () => {
    clear();
    const stamp = revision;
    const files = [...picker.files],
      raw = text.value.trim();
    extract.disabled = true;
    try {
      if (files.length && raw)
        throw Error(
          "Оставьте один источник. Удалите текст или снимите выбор файлов.",
        );
      if (files.length > 3)
        throw Error("Для сравнения выберите две или три сметы.");
      if (!raw && !files.length)
        throw Error("Вставьте текст обмера или выберите PDF.");
      output.textContent = "Читаем документы…";
      const docs = raw
        ? [{ title: "Текст обмера", text: raw }]
        : await Promise.all(files.map(pdf));
      if (stamp !== revision) return;
      const multiple = docs.length > 1;
      const response = await fetch(
        "/studio/api/documents/" + (multiple ? "compare" : "measure"),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(multiple ? { documents: docs } : docs[0]),
        },
      );
      const result = await response.json();
      if (stamp !== revision) return;
      if (!response.ok)
        throw Error(
          typeof result.detail === "string"
            ? result.detail
            : "Проверьте формат и объём документов.",
        );
      output.replaceChildren();
      if (multiple) compare(result);
      else {
        if (files.length && !result.fields["room.length_m"] && !result.fields["room.width_m"])
          add(output, "p", "Один PDF читается как обмер. Чтобы сравнить сметы, выберите два или три PDF одновременно.");
        dimensions(result);
      }
    } catch (error) {
      if (stamp === revision)
        output.textContent =
          error instanceof TypeError || error instanceof SyntaxError
            ? "Не удалось получить ответ сервера. Повторите разбор."
            : error.message;
    } finally {
      if (stamp === revision) extract.disabled = false;
    }
  });

  // Produce both exports from the same whitelisted fields. Never include the raw PDF or chat.
  function report(room) {
    const q = room.quote,
      schedule = room.schedule_view;
    const items = [
      [
        "Раздел",
        "Позиция",
        "Количество",
        "Ед.",
        "Сумма, ₽",
        "Примечание",
        "Источник",
        "Дата",
        "Артикул",
        "Ссылка",
      ],
    ];
    const number = (n) =>
      n == null ? "Уточняется" : (n / 100).toFixed(2).replace(".", ",");
    const groups = {
      material: "Материалы",
      labor: "Работы",
      delivery: "Доставка",
      furniture: "Мебель",
    };
    for (const row of q.lines)
      items.push([
        groups[row.kind],
        row.name,
        row.quantity ?? "—",
        row.unit,
        number(row.amount_minor),
        row.note,
        row.source,
        row.checked_on,
        row.sku ?? row.offer_id,
        row.url,
      ]);
    for (const [label, amount] of [
      ["Бюджет", room.budget_minor],
      ["Исходный ремонт", q.original_minor],
      ["До резерва", q.base_minor],
      [
        q.reserve_percent == null
          ? "Резерв"
          : "Резерв " + q.reserve_percent + "%",
        q.reserve_minor,
      ],
      ["Ремонт с резервом", q.total_minor],
      ["Мебель отдельно", q.furniture_minor],
      ["С учётом мебели", q.grand_total_minor],
    ])
      items.push(["Сводка", label, "", "", number(amount)]);
    const jobs = (schedule?.items || []).map((x) => [
      x.title,
      x.start_at,
      x.finish_at,
      x.labor_minutes,
      x.wait_minutes,
    ]);
    const conclusion = room.studio_conclusion || room.plan?.audit_conclusion;
    const notices = [
      "Резерв начисляется на ремонт с доставкой. Мебель считается отдельно.",
      ...(room.studio_audit?.findings || []).map((x) => "Проверка варианта · " + x.message),
      ...(q.warnings || []),
      ...(room.plan?.findings || []).map((x) => "Исходный план · " + x.message),
    ];
    if (conclusion) notices.unshift(conclusion.title, ...(conclusion.details || []));
    else if (room.plan?.audit !== "passed")
      notices.unshift("Аудит исходного плана не подтверждён. Перед заказом уточните ограничения.");
    if (q.partial) notices.unshift("Часть сумм или сроков ещё не рассчитана.");
    if (!jobs.length) notices.push("График пока недоступен.");
    else if (schedule.provisional)
      notices.push("График предварительный. Уточните даты поставок.");
    if (schedule?.finish_at)
      notices.push("Окончание с учётом пауз · " + schedule.finish_at);
    if (schedule?.deadline_status === "violated")
      notices.push("Расчётное окончание позже срока из брифа.");
    if (
      q.total_minor != null &&
      room.budget_minor != null &&
      q.total_minor > room.budget_minor
    )
      notices.push(
        "Ремонт с резервом превышает бюджет на " +
          money(q.total_minor - room.budget_minor),
      );
    return { items, jobs, notices };
  }
  function csv(room) {
    const { items, jobs, notices } = report(room);
    const rows = [
      items[0],
      ["Комната", room.name, "", "", "", window.StudioReport.versionLabel(room)],
      ...items.slice(1),
    ];
    for (const [title, start, end, minutes, wait] of jobs)
      rows.push([
        "График",
        title,
        minutes,
        "мин",
        "",
        start + " — " + end + " · Пауза " + wait + " мин",
      ]);
    for (const note of notices) rows.push(["Проверить", "", "", "", "", note]);
    function cell(value) {
      let s = String(value ?? "");
      if (/^[\s\u0000-\u001f]*[+=@-]/.test(s)) s = "'" + s;
      return '"' + s.replaceAll('"', '""') + '"';
    }
    return (
      "\uFEFF" +
      rows
        .map((row) =>
          Array.from({ length: 10 }, (_, i) => cell(row[i])).join(";"),
        )
        .join("\r\n")
    );
  }
  function html(room) {
    const { items, jobs, notices } = report(room);
    const doc = document.implementation.createHTMLDocument(
      "Смета · " + room.name,
    );
    doc.documentElement.lang = "ru";
    add(doc.head, "meta").setAttribute("charset", "utf-8");
    const meta = add(doc.head, "meta");
    meta.httpEquiv = "Content-Security-Policy";
    meta.content =
      "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'";
    add(
      doc.head,
      "style",
      "@page{size:A4 landscape;margin:12mm}body{font:14px/1.45 system-ui;color:#162d28;margin:2em}table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;vertical-align:top;padding:6px;border-bottom:1px solid #bbb;overflow-wrap:anywhere}tr{break-inside:avoid}th{background:#edf4ee}h2{break-after:avoid}@media print{body{margin:0}}",
    );
    const root = doc.body;
    add(root, "h1", room.name + " · " + window.StudioReport.versionLabel(room));
    add(
      root,
      "p",
      "Предварительная смета в рублях. Для печати нажмите Ctrl+P или ⌘P.",
    );
    function table(rows) {
      const t = add(root, "table"),
        head = add(t, "thead"),
        body = add(t, "tbody");
      for (const [i, row] of rows.entries()) {
        const tr = add(i ? body : head, "tr");
        for (let j = 0; j < rows[0].length; j++)
          add(tr, i ? "td" : "th", row[j] ?? "");
      }
    }
    table([
      ["Раздел", "Позиция", "Количество", "Сумма, ₽", "Расчёт и источник"],
      ...items
        .slice(1)
        .map(
          ([group, name, count, unit, value, note, source, date, sku, url]) => [
            group,
            name,
            [count, unit].filter((x) => x != null).join(" "),
            value,
            [note, source, date, sku, url].filter(Boolean).join(" · "),
          ],
        ),
    ]);
    add(root, "h2", "График работ");
    if (jobs.length)
      table([
        ["Работа", "Начало", "Окончание", "Минуты работы", "Пауза, мин"],
        ...jobs,
      ]);
    add(root, "h2", "Что уточнить");
    const list = add(root, "ul");
    for (const message of notices) add(list, "li", message);
    return "<!doctype html>\n" + doc.documentElement.outerHTML;
  }
  function download(value, extension) {
    const link = document.createElement("a");
    const blob = new Blob([value], {
      type: "text/" + extension + ";charset=utf-8",
    });
    link.href = URL.createObjectURL(blob);
    link.download = "room-estimate." + extension;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }
  window.StudioDocs = {
    actions(container, room) {
      if (!room?.quote) return;
      button(container, "HTML для печати", () => download(html(room), "html"));
      button(container, "Скачать CSV", () => download(csv(room), "csv"));
    },
  };
})();
