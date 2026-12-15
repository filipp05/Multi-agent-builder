(() => {
    const host = document.getElementById('execution');
    let activeRun = null;
    let activeProject = null;
    let state = null;

    function add(parent, tag, content) {
        const node = document.createElement(tag);
        node.textContent = content;
        parent.append(node);
        return node;
    }
    const money = value => new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB'}).format(value / 100);
    const day = value => value.slice(0, 10).split('-').reverse().join('.');
    const names = {paid: 'Материал оплачен', delayed: 'Поставка перенесена', done: 'Работа завершена по графику'};

    async function call(path = '', data) {
        const url = '/api/projects/' + encodeURIComponent(activeProject) + '/execution' + path;
        const response = await fetch(url, data === undefined ? {} : {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
        });
        const result = await response.json();
        if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Проверьте введённые данные.');
        return result;
    }

    function button(parent, title, action, error) {
        const element = add(parent, 'button', title);
        element.type = 'button';
        element.onclick = async () => {
            const run = activeRun;
            element.disabled = true;
            error.textContent = '';
            try {
                await action(run);
            } catch (reason) {
                if (activeRun === run) error.textContent = reason.message;
            } finally {
                element.disabled = false;
            }
        };
        return element;
    }

    function render(plan, simulations) {
        host.replaceChildren();
        const docs = Object.fromEntries(plan.bundle.artifacts.map(item => [item.kind, item.payload]));
        const work = docs.work_plan.tasks;
        const taskName = id => work.find(task => task.id === id)?.title || id;
        const material = {preparation: 'Комплект подготовки', paint: 'Краска', laminate: 'Ламинат'};
        const reqs = docs.work_plan.requirements;
        const materialName = id => material[reqs.find(req => req.id === id)?.category] || id;
        const current = state.selected || docs.schedule;
        const completed = new Set(state.events.filter(event => event.kind === 'done').map(event => event.target));
        const next = current.items.find(slot => !completed.has(slot.task_id));
        const receipt = () => ({run_id: plan.run_id, version: state.version});

        add(host, 'h2', 'Исполнение ремонта');
        add(host, 'p', state.selected ? 'Действует подтверждённый прогноз исполнения. Исходный расчёт сохранён.' :
            'Отмечайте выполненные работы, расходы и задержки. Исходный расчёт останется в истории.');
        const error = add(host, 'p', '');
        error.setAttribute('role', 'alert');

        const form = add(host, 'fieldset', '');
        const kind = add(add(form, 'label', 'Событие'), 'select', '');
        for (const [value, label] of Object.entries(names)) add(kind, 'option', label).value = value;
        const target = add(add(form, 'label', 'Позиция или работа'), 'select', '');
        const valueLabel = add(form, 'label', '');
        const value = add(valueLabel, 'input', '');
        const refreshTarget = () => {
            target.replaceChildren();
            const choices = kind.value === 'done' ? (next ? [[next.task_id, taskName(next.task_id)]] : []) :
                reqs.map(req => [req.id, materialName(req.id)]);
            for (const [id, label] of choices) add(target, 'option', label).value = id;
            valueLabel.hidden = kind.value === 'done';
            valueLabel.firstChild.nodeValue = kind.value === 'paid' ? 'Оплачено, ₽' : 'Новая дата';
            value.type = kind.value === 'paid' ? 'number' : 'date';
            value.min = kind.value === 'paid' ? '0' : '';
            value.step = kind.value === 'paid' ? '0.01' : '1';
            value.value = '';
        };
        valueLabel.prepend(document.createTextNode(''));
        kind.onchange = refreshTarget;
        refreshTarget();
        const messagePanel = add(host, 'details', '');
        add(messagePanel, 'summary', 'Разобрать сообщение поставщика');
        const supplier = add(add(messagePanel, 'label', 'Сообщение с новой датой'), 'textarea', '');
        const evidence = add(messagePanel, 'p', '');
        let suggestion = null;
        button(messagePanel, 'Извлечь дату и позицию', async run => {
            if (!supplier.value.trim()) throw Error('Вставьте сообщение поставщика.');
            const output = await call('/interpret', {...receipt(), text: supplier.value.trim()});
            if (activeRun !== run) return;
            if (output.status !== 'candidate') {
                suggestion = null;
                evidence.textContent = 'Уточните позицию и новую дату вручную.';
                return;
            }
            suggestion = output;
            evidence.textContent = 'Источник · ' + output.quote + '. Проверьте поля и запишите событие.';
            kind.value = 'delayed';
            refreshTarget();
            target.value = output.target;
            value.value = output.available_on;
        }, error);
        button(form, 'Записать событие', async run => {
            if (!target.value || (kind.value !== 'done' && !value.value)) throw Error('Заполните данные события.');
            const event = {...receipt(), action_id: crypto.randomUUID(), kind: kind.value, target: target.value};
            if (kind.value === 'paid') {
                if (!/^\d+(?:\.\d{1,2})?$/.test(value.value)) throw Error('Укажите сумму в рублях и копейках.');
                const [whole, fraction=''] = value.value.split('.');
                event.amount_minor = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
            }
            if (kind.value === 'delayed') {
                event.available_on = value.value;
                if (suggestion?.target === target.value && suggestion.available_on === value.value) {
                    event.note = suggestion.quote.slice(0, 300);
                }
            }
            const updated = await call('/events', event);
            if (activeRun === run) { state = updated; render(plan); }
        }, error);

        if (state.events.length) {
            const log = add(host, 'ol', '');
            for (const event of state.events) {
                const description = event.kind === 'done' ? taskName(event.target) + ', ' + day(event.slot.finish_at) :
                    materialName(event.target) + ', ' + (event.kind === 'paid' ? money(event.amount_minor) : day(event.available_on));
                const row = add(log, 'li', names[event.kind] + ' · ' + description);
                if (event.note) add(row, 'small', ' · ' + event.note);
            }
        }
        const actions = add(host, 'div', '');
        actions.className = 'actions';
        button(actions, 'Пересчитать оставшиеся работы', async run => {
            const updated = await call('/forecast', receipt());
            if (activeRun === run) { state = updated; render(plan); }
        }, error);
        button(actions, 'Проверить риски поставок, цен и бригады', async run => {
            const result = await call('/stress', receipt());
            if (activeRun === run && state.version === result.version) render(plan, result.cases);
        }, error).className = 'secondary';

        function details(parent, candidate) {
            add(parent, 'p', 'Прогноз ' + money(candidate.total_minor) + ' · завершение ' + day(candidate.finish_at));
            add(parent, 'p', 'Оплачено ' + money(candidate.paid_minor) + ' · остаток с резервом ' +
                money(candidate.remaining_with_reserve_minor));
            if (candidate.changed_tasks.length) add(parent, 'p', 'Перенос работ · ' + candidate.changed_tasks.map(taskName).join(', '));
            if (candidate.changed_purchases.length) add(parent, 'p', 'Замена материалов · ' + candidate.changed_purchases.map(materialName).join(', '));
            if (candidate.findings.length) {
                const panel = add(parent, 'details', '');
                add(panel, 'summary', 'Оставшиеся замечания аудита');
                for (const finding of candidate.findings) add(panel, 'p', finding);
            }
        }
        if (state.selected) {
            add(host, 'h3', 'Подтверждённое продолжение');
            if (state.selected_at_version !== state.version) {
                add(host, 'p', 'После подтверждения были записаны новые события. Пересчитайте прогноз.');
            }
            details(host, state.selected);
        }
        if (state.forecast) {
            add(host, 'h3', 'Варианты продолжения');
            if (state.forecast.status !== 'feasible') add(host, 'p', 'В проверенных вариантах бюджет и срок вместе не сходятся.');
            if (state.forecast.limited) add(host, 'p', 'Поиск ограничен. Показаны результаты проверенных корзин.');
            const cards = add(host, 'div', '');
            cards.className = 'tradeoff-grid';
            for (const candidate of state.forecast.options) {
                const card = add(cards, 'article', '');
                card.className = 'tradeoff';
                details(card, candidate);
                if (candidate.budget_status === 'satisfied' && candidate.deadline_status === 'satisfied') {
                    button(card, 'Подтвердить продолжение', async run => {
                        const updated = await call('/select', {...receipt(), option_id: candidate.id});
                        if (activeRun === run) { state = updated; render(plan); }
                    }, error);
                }
            }
        }
        if (simulations) {
            add(host, 'h3', 'Стресс-тест утверждённого варианта');
            if (!simulations.length) add(host, 'p', 'Недостаточно данных для сценарного расчёта.');
            for (const item of simulations) {
                const title = item.kind === 'delivery' ? materialName(item.requirement) + ', поставка ' + day(item.available_on) :
                    item.kind === 'prices' ? 'Цены оставшихся материалов +10%' :
                    'Бригада доступна с ' + day(item.available_at);
                const outcome = item.forecast ? money(item.forecast.total_minor) + ' · ' +
                    day(item.forecast.finish_at) + ' · ' +
                    (item.forecast.budget_status === 'satisfied' && item.forecast.deadline_status === 'satisfied' ?
                        'условия сохраняются' : 'есть нарушение условий') : 'результат не подтверждён';
                add(host, 'p', title + ' · ' + outcome);
            }
        }
    }

    window.renderExecution = (project, plan) => {
        if (!project || !plan || plan.stale || !['completed', 'constraints_unresolved'].includes(plan.status)) {
            host.hidden = true;
            activeRun = null;
            return;
        }
        host.hidden = false;
        if (activeRun === plan.run_id) return;
        activeRun = plan.run_id;
        activeProject = project.project_id;
        host.replaceChildren();
        add(host, 'p', 'Загружаем журнал исполнения…');
        const run = activeRun;
        call().then(result => {
            if (run === activeRun) { state = result; render(plan); }
        }).catch(error => {
            if (run === activeRun) {
                host.replaceChildren();
                add(host, 'p', error.message);
            }
        });
    };
})();
