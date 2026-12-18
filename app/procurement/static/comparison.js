'use strict';

$('expanded').onclick = () => loadExample('/oleg/api/example?expanded=true');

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
  bind('baskets', showBaskets);
}

function compareRow(box, title, details, basket, currency, label) {
  const article = document.createElement('article');
  const heading = document.createElement('h3');
  heading.textContent = title;
  article.append(heading);
  if (typeof details === 'string') {
    const info = document.createElement('p');
    info.textContent = details;
    article.append(info);
  } else {
    article.append(details);
  }
  const shipments = document.createElement('div');
  shipments.className = 'shipments';
  article.append(shipments);
  for (const delivery of basket.deliveries) {
    const line = document.createElement('div');
    const date = delivery.available_on ? delivery.available_on.split('-').reverse().join('.') : 'Дата неизвестна';
    const fee = delivery.amount_minor === null ? 'Тариф неизвестен' : money(delivery.amount_minor, currency);
    for (const text of [delivery.supplier_id, date, fee]) {
      const field = document.createElement('span');
      field.textContent = text;
      line.append(field);
    }
    if (delivery.available_on === null || delivery.amount_minor === null) line.className = 'warning';
    shipments.append(line);
  }
  const timing = document.createElement('p');
  timing.className = 'finish';
  if (basket.finish_at) {
    const day = basket.finish_at.slice(0, 10).split('-').reverse().join('.');
    const late = basket.deadline_status === 'violated';
    timing.textContent = 'Окончание работ ' + day +
      (late ? ' · позже срока на ' + basket.delay_days + ' дн.' : ' · в срок');
    timing.classList.add(late ? 'violated' : 'satisfied');
  } else {
    timing.textContent = basket.schedule_limit ? 'График выходит за пределы года.' : 'Срок работ пока неизвестен.';
    timing.classList.add('warning');
  }
  article.append(timing);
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
  return article;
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

function showBaskets(box, result, currency) {
  const info = document.createElement('p');
  info.className = 'notice';
  info.textContent = `Проверено ${result.checked} из ${result.combinations} сочетаний. ` +
    `У ${result.incomplete_count} альтернатив нет полной цены или графика. ` +
    'Если среди проверенных вариантов есть подходящий по сроку, в списке показан самый доступный из них. Даты предварительные.';
  box.append(info);
  function draw(basket, title, action) {
    const cost = key => money(basket[key + '_minor'], currency);
    const details = document.createElement('dl');
    for (const p of basket.purchases) term(details, p.offer_id, p.pack_count + ' уп.');
    term(details, 'Материалы', cost('materials'));
    term(details, 'Работы', cost('labor'));
    term(details, 'Доставка', cost('delivery'));
    term(details, 'Резерв', cost('reserve'));
    const card = compareRow(box, title + ' · ' + cost('total'), details, basket, currency, action);
    if (action && result.current.total_minor !== null && basket.total_minor !== null) {
      const delta = basket.total_minor - result.current.total_minor;
      const note = document.createElement('div');
      note.textContent = delta === 0 ? 'Та же сумма' :
        (delta < 0 ? 'Дешевле на ' : 'Дороже на ') + money(Math.abs(delta), currency);
      if (delta < 0) note.className = 'satisfied';
      details.before(note);
    }
  }
  draw(result.current, 'Текущая корзина');
  result.ranked.forEach((basket, i) => draw(basket, 'Вариант ' + (i + 1), 'Применить вариант ' + (i + 1)));
  if (result.incomplete.length) draw(result.incomplete[0], 'Пример с неполными данными');
}
