"""User-facing conclusion derived from an audit and the two plan constraints."""

from datetime import date, datetime

CATALOG_NOTES = frozenset({
    'UNVERIFIED_FINISH', 'UNDISCLOSED_PREPARATION_KIT', 'LLM_CATALOG_ADVISORY',
})
CONSTRAINT_NOTES = frozenset({
    'BUDGET_EXCEEDED', 'DEADLINE_EXCEEDED', 'LLM_BUDGET_EXCEEDED', 'LLM_DEADLINE_CONSTRAINT',
})

BUDGET_TEXT = {
    'satisfied': 'Расчётная смета укладывается в бюджет.',
    'violated': 'Расчётная смета превышает бюджет.',
    'unknown': 'Бюджет пока нельзя проверить.',
}
DEADLINE_TEXT = {
    'satisfied': 'Расчётный график укладывается в срок.',
    'violated': 'Расчётный график выходит за согласованный срок.',
    'unknown': 'Дата окончания требует подтверждения.',
}
DELIVERY_NAMES = {
    'laminate': 'ламината',
    'paint': 'краски',
    'preparation': 'комплекта подготовки',
}


def _missing_reasons(audit):
    if audit['status'] != 'incomplete':
        return []
    return [f['message'] for f in audit['findings']
            if f['code'] not in CATALOG_NOTES | CONSTRAINT_NOTES]


def conclude(audit, budget, deadline, *, semantic_checked=True, extra_missing=False,
             extra_catalog=False, recheck=False, inherited_reasons=()):
    findings = audit['findings']
    codes = {finding['code'] for finding in findings}
    blocked = audit['status'] == 'failed' or any(f['severity'] == 'blocking' for f in findings)
    reasons = list(dict.fromkeys([*_missing_reasons(audit), *inherited_reasons]))
    missing = extra_missing or 'unknown' in (budget, deadline) or bool(reasons)
    catalog = extra_catalog or bool(codes & CATALOG_NOTES)
    data = 'missing' if missing else 'catalog' if catalog else 'sufficient'
    if blocked:
        return dict(status='blocked', title='Найдены блокирующие ошибки',
                    details=['Исправьте ошибки и повторите проверку.'], data=data)

    details = [BUDGET_TEXT[budget], DEADLINE_TEXT[deadline]]
    if catalog:
        details.append('Перед закупкой подтвердите характеристики материалов и комплектность.')
    if not semantic_checked:
        details.append('Смысловая проверка моделью не запускалась.')
    details.extend(reason for reason in reasons if reason not in details)
    if recheck:
        details.append('Повторите расчёт плана, чтобы получить итог проверки.')

    if deadline == 'violated':
        status, title = 'revise', 'Расчётное окончание позже согласованного срока'
        if budget == 'violated':
            title = 'Бюджет превышен. Расчётное окончание позже согласованного срока'
    elif budget == 'violated':
        status, title = 'revise', 'Нужно пересмотреть бюджет'
    elif missing:
        status, title = 'missing', 'Нужно уточнить данные плана'
        if budget == deadline == 'satisfied':
            details.append('В выполненных расчётных проверках блокирующих ошибок не найдено.')
    elif recheck:
        status, title = 'recheck', 'Расчёт готов. Нужна повторная проверка'
    elif catalog:
        status, title = 'advisory', 'Расчётные проверки пройдены. Есть уточнения перед закупкой'
    elif not semantic_checked:
        status, title = 'checks_only', 'Расчётные проверки пройдены'
    elif findings:
        status, title = 'advisory', 'Проверка пройдена. Есть рекомендации'
    else:
        status, title = 'passed', 'План прошёл проверку'
    return dict(status=status, title=title, details=details, data=data,
                recheck_required=recheck, missing_reasons=reasons)


def _days(count):
    if 11 <= count % 100 <= 14:
        word = 'дней'
    else:
        word = {1: 'день', 2: 'дня', 3: 'дня', 4: 'дня'}.get(count % 10, 'дней')
    return f'{count} {word}'


def _show_lateness(result, late, budget, *, single_room, provisional):
    if not late or result['status'] == 'blocked':
        return
    prefix = 'По предварительному графику' if provisional else 'По графику'
    if single_room:
        title = f"{prefix} ремонт опоздает на {_days(late[0]['delay_days'])}"
    else:
        title = f'{prefix} есть опоздание по комнатам'
    if budget == 'violated':
        title = 'Бюджет превышен. ' + title
    result.update(status='revise', title=title)
    descriptions = []
    for row in late:
        finish = datetime.fromisoformat(row['finish_at']).strftime('%d.%m.%Y в %H:%M')
        deadline = date.fromisoformat(row['deadline']).strftime('%d.%m.%Y')
        room = '' if single_room else row['room_name'] + ' · '
        forecast = 'по прогнозу' if provisional else 'по графику'
        descriptions.append(f"{room}Окончание {forecast} — {finish}. "
                            f"Дедлайн — {deadline}. Опоздание — {_days(row['delay_days'])}.")
    if provisional:
        descriptions.insert(0, DEADLINE_TEXT['unknown'])
    result['details'][1:2] = descriptions


def plan_conclusion(bundle, *, semantic_checked):
    docs = {a['kind']: a['payload'] for a in bundle['artifacts']}
    if 'audit' not in docs:
        return None
    audit = docs['audit']
    recheck = semantic_checked and audit['status'] == 'incomplete' and not audit['findings']
    budget = docs.get('estimate', {}).get('budget_status', 'unknown')
    schedule = docs.get('schedule', {})
    deadline_status = schedule.get('deadline_status', 'unknown')
    result = conclude(audit, budget, deadline_status, semantic_checked=semantic_checked, recheck=recheck)
    deadline = docs.get('brief', {}).get('deadline')
    finish = schedule.get('finish_at')
    if result['status'] != 'blocked' and deadline and finish:
        days = (datetime.fromisoformat(finish).date() - date.fromisoformat(deadline)).days
        if days > 0:
            _show_lateness(result, [dict(deadline=deadline, finish_at=finish, delay_days=days)], budget,
                           single_room=True, provisional=deadline_status == 'unknown')
    return result


def studio_conclusion(variant, rooms, *, selected, affected_deliveries=()):
    audit = variant['audit']
    base = [(r.get('plan') or {}).get('audit_conclusion') for r in rooms]
    needs_details = any(c and c['data'] == 'missing' for c in base)
    catalog = any(c and c['data'] == 'catalog' for c in base)
    recheck = any(c and c.get('recheck_required') for c in base)
    inherited_reasons = [
        f"{room['name']} · {reason}" if len(rooms) > 1 else reason
        for room, conclusion in zip(rooms, base) if conclusion
        for reason in conclusion.get('missing_reasons', [])
    ]
    # Older snapshots lack the reason that led to BASE_INCOMPLETE.
    known = {r['id'] for r, c in zip(rooms, base) if c}
    findings = []
    for finding in audit['findings']:
        if finding['code'] == 'BASE_INCOMPLETE':
            recheck |= finding['room_id'] not in known
        else:
            findings.append(finding)
    schedule = variant['schedule']
    result = conclude({**audit, 'findings': findings}, variant['budget_status'],
                      schedule['deadline_status'], extra_missing=needs_details, extra_catalog=catalog,
                      recheck=recheck, inherited_reasons=inherited_reasons)
    if result['status'] == 'blocked':
        return result
    late = [r for r in schedule['rooms'] if r['delay_days'] > 0]
    _show_lateness(result, late, variant['budget_status'], single_room=len(rooms) == 1,
                   provisional=schedule['deadline_status'] == 'unknown')
    room_by_id = {room['id']: room for room in rooms}
    for row in late:
        room = room_by_id[row['room_id']]
        quote = (room.get('quote') or {}) if selected else {}
        replacements = {line['category'] for line in quote.get('lines', [])
                        if line['kind'] == 'material' and line.get('product_id')}
        for requirement in room['plan']['work_plan']['requirements']:
            delivery = (room.get('delays') or {}).get(requirement['id'])
            if not delivery or requirement['category'] in replacements:
                continue
            if delivery > row['deadline'] or requirement['id'] in affected_deliveries:
                date_label = date.fromisoformat(delivery).strftime('%d.%m.%Y')
                material = DELIVERY_NAMES.get(requirement['category'], 'материалов')
                prefix = '' if len(rooms) == 1 else row['room_name'] + ' · '
                reason = ('позже дедлайна' if delivery > row['deadline'] else
                          'после неё не хватает времени на оставшиеся работы')
                result['details'].append(f'{prefix}Поставка {material} запланирована на {date_label}, {reason}.')
                if len(rooms) == 1:
                    result.setdefault('late_deliveries', {})[requirement['id']] = delivery
    return result
