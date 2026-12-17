'use strict';

function setupComparison(data) {
  const box = $('comparison');
  box.replaceChildren();
  const input = {bundle: parse('bundle', 'Комплект'), choices: data.choices};
  const current = revision;
  let request = 0;
  function bind(id, draw) {
    $(id).onclick = async () => {
      const seq = ++request;
      box.textContent = 'Сравниваю варианты…';
      try {
        const response = await fetch('/oleg/api/' + id, {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(input)
        });
        const result = await response.json();
        if (revision !== current || request !== seq) return;
        if (!response.ok) throw new Error(result.detail);
        box.replaceChildren();
        draw(box, result, data.view.currency);
      } catch (error) {
        if (revision === current && request === seq) box.textContent = 'Ошибка сравнения — ' + error.message;
      }
    };
  }
  bind('alternatives', showAlternatives);
}

function compareRow(box, title, details, basket, currency, label) {
  const article = document.createElement('article');
  const heading = document.createElement('h3');
  heading.textContent = title;
  article.append(heading);
  const info = document.createElement('p');
  info.textContent = details;
  article.append(info);
  for (const delivery of basket.deliveries) {
    const line = document.createElement('div');
    line.textContent = `${delivery.supplier_id} · Доставка ${money(delivery.amount_minor, currency)} · Доступно с ${delivery.available_on || 'неизвестной даты'}`;
    if (delivery.available_on === null || delivery.amount_minor === null) line.className = 'warning';
    article.append(line);
  }
  if (basket.late) {
    const warning = document.createElement('p');
    warning.className = 'violated';
    warning.textContent = 'Поставка позже срока из брифа.';
    article.append(warning);
  }
  if (label) {
    const action = document.createElement('button');
    action.type = 'button';
    action.textContent = label;
    action.onclick = () => {
      $('choices').value = JSON.stringify(basket.choices, null, 2);
      send(true);
    };
    article.append(action);
  }
  box.append(article);
}

function showAlternatives(box, result, currency) {
  if (!result.alternatives.length) box.textContent = 'Совместимых аналогов в каталоге нет.';
  const before = result.current;
  for (const {option, requirement_id, basket, delta_minor} of result.alternatives) {
    const title = `${before.choices[requirement_id]} → ${option.offer_id} · ${option.supplier_id}`;
    const details = `${option.pack_count} уп. по ${qty(option.pack_quantity)} за ${money(option.amount_minor, currency)} всего. ` +
      `Смета ${money(before.total_minor, currency)} → ${money(basket.total_minor, currency)}. ` +
      (delta_minor === null ? 'Разница неизвестна.' : `Разница ${money(delta_minor, currency)}.`);
    compareRow(box, title, details, basket, currency, 'Выбрать ' + option.offer_id);
  }
}
