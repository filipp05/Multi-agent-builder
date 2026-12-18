from app.brief.brief import LABELS, format_field_value, payload_from
from app.design.scope import room_limit

STATUS_LABELS={'queued':'Ожидает обработки','running':'Уточняем требования','waiting_input':'Нужны уточнения',
 'ready_to_confirm':'Проверьте сводку','confirmed':'Требования подтверждены','failed':'Не удалось получить ответ',
 'cancelled':'Расчёт остановлен','interrupted':'Расчёт был прерван','blocked_scope':'Есть неподдерживаемые работы'}

EXTRA_LABELS={'start_date':'Дата начала','deadline':'Крайний срок (включительно)', 'room.surface_condition':'Состояние основания','currency':'Валюта','hard_preferences':'Обязательные пожелания',
 'soft_preferences':'Желательные пожелания','excluded_work':'Исключённые работы','calendar.timezone':'Часовой пояс',
 'calendar.work_weekdays':'Рабочие дни','calendar.day_start_hour':'Начало рабочего дня',
 'calendar.hours_per_day':'Часов в день','calendar.crew_count':'Бригад'}

REVISION_IMPACT = {
    'budget_minor': 'Смета и проверка бюджета',
    'region': 'Закупки, цены и доставка',
    'room.length_m': 'Объёмы работ, закупки, смета и график',
    'room.width_m': 'Объёмы работ, закупки, смета и график',
    'room.height_m': 'Площадь стен, расход краски, смета и график',
    'room.openings_m2': 'Площадь стен, расход краски, смета и график',
    'room.surface_condition': 'Технология, объёмы работ, смета и график',
    'hard_preferences': 'Концепция и проверка ограничений',
    'soft_preferences': 'Концепция',
    'excluded_work': 'Объём работ и проверка плана',
    'start_date': 'График работ и поставок',
    'deadline': 'График и проверка срока',
}


def revision_changes(snapshot):
    previous = snapshot.get('previous_confirmed_values')
    if previous is None:
        return []
    draft = snapshot['draft']
    labels = {**LABELS, **EXTRA_LABELS}
    inputs = {item['id']: item for item in snapshot['inputs']}
    changes = []
    for field, value in draft['values'].items():
        if field in draft['conflicts'] or (field in previous and previous[field] == value):
            continue
        before = previous.get(field)
        impact = REVISION_IMPACT.get(field, 'График работ' if field.startswith('calendar.') else None)
        origin = inputs.get(draft['origins'].get(field))
        source = None
        if origin:
            source = ('Поле формы' if field in origin['fields'] and not origin.get('plan_resolution')
                      else origin['text'])
        changes.append({
            'field': field, 'label': labels.get(field, field), 'before': before, 'after': value,
            'before_display': format_field_value(field, before) if field in previous else 'Не указано',
            'after_display': format_field_value(field, value), 'impact': impact,
            'source': source,
        })
    return changes


def present(s):
    result={key: value for key, value in s.items() if key != 'previous_confirmed_values'}
    result['revision_changes'] = revision_changes(s)
    result['status_label']=STATUS_LABELS[s['status']]
    result['warnings']=['Электрику пока не можем реализовать. Она исключена из обрабатываемых работ; остальные требования сохраняются.'] if s['draft'].get('ignored_requests') else []
    result['review']=[{'field':key,'label':{**LABELS,**EXTRA_LABELS}.get(key,key),'value':value,
                       'proposed':s['draft']['origins'].get(key)=='proposal'} for key,value in s['draft']['values'].items()]
    result['scope_notice']='Поддерживаемый объём: покраска стен и ламинат в одной прямоугольной сухой комнате.'
    result['next_action']={
        'blocked_scope':'Этот запрос нельзя подтвердить. Можно начать новый проект в поддерживаемых границах. Его поля нужно заполнить заново; данные автоматически не переносятся.',
        'waiting_input':'Ответьте на вопросы, чтобы уточнить требования.',
        'ready_to_confirm':'Проверьте сводку, включая предложенный календарь, и подтвердите требования.',
        'confirmed':'Требования сохранены. Перейдите к концепциям и плану ремонта.',
        'failed':'Ввод сохранён, обработка не завершена. Нажмите «Повторить», чтобы обработать сохранённый ввод.',
        'cancelled':'Можно повторить расчёт или изменить требования.',
        'interrupted':'Можно повторить прерванный расчёт.'}.get(s['status'],'Дождитесь окончания обработки или остановите расчёт.')
    result['plan_limit'] = None
    if s['status'] in ('ready_to_confirm', 'confirmed'):
        result['plan_limit'] = room_limit(payload_from(s['draft']).get('room', {}))
        if result['plan_limit']:
            result['next_action'] = result['plan_limit']
    if s['status']=='failed':
        code=(s.get('error') or {}).get('code')
        if code in ('auth','quota','cli_missing'):
            action={'auth':'Войдите у выбранного провайдера или обновите ключ, затем нажмите «Повторить».',
                    'quota':'Проверьте квоту провайдера модели и повторите позже.',
                    'cli_missing':'Установите Codex CLI и войдите через ChatGPT перед повтором.'}[code]
            result['next_action']='Ввод сохранён, обработка не завершена. '+action
    if s['draft']['unsupported_requests']:
        result['warnings'].append('Пока не поддерживаем: '+ '; '.join(s['draft']['unsupported_requests'])+'.')
    for row in result['review']:
        key=row['field'];conflict=s['draft']['conflicts'].get(key)
        row['conflicted']=bool(conflict)
        row['display_value']=format_field_value(key,row['value'])
        if conflict:
            row['display_value']='Нужно уточнить: '+format_field_value(key,conflict['previous'])+' или '+format_field_value(key,conflict['candidate'])
        elif row['proposed'] and key in ('calendar.work_weekdays','calendar.day_start_hour','calendar.hours_per_day'):
            row['display_value']+=' — принято' if s['status']=='confirmed' else ' — предложение'
    return result
