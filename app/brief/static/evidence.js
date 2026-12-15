(() => {
    const byId = id => document.getElementById(id);
    const labels = {'room.length_m': 'Длина', 'room.width_m': 'Ширина', 'room.height_m': 'Высота',
        'room.openings_m2': 'Площадь проёмов'};
    const categories = {preparation: 'Подготовка', painting: 'Покраска', paint: 'Краска',
        installation: 'Укладка', laminate: 'Ламинат', delivery: 'Доставка'};
    const money = value => new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB'}).format(value / 100);

    function add(parent, tag, content) {
        const node = document.createElement(tag);
        node.textContent = content;
        parent.append(node);
        return node;
    }

    async function documentInput(key, fallback) {
        const file = byId(key + '-file').files[0];
        const text = byId(key + '-text').value.trim();
        if (file && text) throw Error('Для каждого документа выберите PDF или вставьте текст.');
        if (text) return {title: fallback, text};
        if (!file || file.size > 750000) throw Error('Добавьте текст или PDF до 750 КБ.');
        const bytes = new Uint8Array(await file.arrayBuffer());
        let binary = '';
        for (let offset = 0; offset < bytes.length; offset += 8192) {
            binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
        }
        return {title: file.name.slice(0, 120), pdf_base64: btoa(binary)};
    }

    async function post(path, body) {
        const response = await fetch('/api/evidence/' + path, {method: 'POST',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
        const result = await response.json();
        if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Проверьте документ.');
        return result;
    }

    function bind(buttonId, resultId, action) {
        const button = byId(buttonId);
        const result = byId(resultId);
        button.onclick = async () => {
            result.replaceChildren();
            button.disabled = true;
            try { await action(result); }
            catch (error) { add(result, 'p', error.message); }
            finally { button.disabled = false; }
        };
    }

    const source = line => 'Стр. ' + line.page + ', строка ' + line.line + ' · ' + line.text;

    bind('read-measure', 'measure-result', async result => {
        const report = await post('measurements', await documentInput('measure', 'Подписанные размеры'));
        const confirmed = Object.entries(report.fields);
        for (const [field, measurement] of confirmed) {
            add(result, 'p', labels[field] + ' · ' + measurement.value + (field.endsWith('_m2') ? ' м²' : ' м'));
            add(result, 'small', source(measurement.evidence[0]));
        }
        for (const [field, issue] of Object.entries(report.issues)) {
            add(result, 'p', labels[field] + ' · ' + (issue.status === 'conflicting' ?
                'найдены разные значения, проверьте вручную' : 'подписанный размер не найден'));
        }
        if (!confirmed.length) return;
        const apply = add(result, 'button', 'Перенести прочитанные размеры в форму');
        apply.type = 'button';
        apply.onclick = () => {
            const form = byId('brief-form');
            if (form.getClientRects().length === 0) {
                add(result, 'p', 'Сначала откройте новый проект или режим «Изменить данные».');
                return;
            }
            const conflicting = confirmed.filter(([key, measure]) => {
                const prior = form.elements.namedItem(key).value.trim();
                return prior && Number(prior.replace(',', '.')) !== Number(measure.value);
            });
            if (conflicting.length) {
                add(result, 'p', 'В форме уже есть другие значения. Сверьте их с документом и внесите правку вручную.');
                return;
            }
            for (const [key, measure] of confirmed) form.elements.namedItem(key).value = measure.value;
            const text = form.elements.namedItem('text');
            const references = confirmed.map(([key, measure]) => labels[key] + ' · ' + source(measure.evidence[0]));
            const note = 'Источник замеров: ' + report.document.title + '.\n' + references.join('\n');
            if (!text.value.includes(note) && text.value.length + note.length < 15900) {
                text.value = text.value ? text.value + '\n\n' + note : note;
            }
            form.scrollIntoView({block: 'center'});
        };
    });

    bind('read-quotes', 'quote-result', async result => {
        const documents = await Promise.all([documentInput('quote-a', 'Первая смета'),
            documentInput('quote-b', 'Вторая смета')]);
        const report = await post('quotes', {documents});
        for (const quote of report.documents) {
            add(result, 'h3', quote.document.title);
            if (quote.stated_total) add(result, 'p', 'Итог из документа · ' + money(quote.stated_total.amount_minor));
            for (const category of report.categories) {
                const rows = quote.categories[category];
                add(result, 'p', categories[category] + ' · ' + (rows.length === 0 ? 'не указано отдельной строкой' :
                    rows.length === 1 ? money(rows[0].amount_minor) : 'несколько строк, требуется сверка'));
                for (const row of rows) add(result, 'small', source(row.evidence));
            }
            if (quote.unmapped.length) {
                const details = add(result, 'details', '');
                add(details, 'summary', 'Строки, которые не удалось однозначно сопоставить');
                for (const line of quote.unmapped) add(details, 'p', source(line));
            }
        }
    });
})();
