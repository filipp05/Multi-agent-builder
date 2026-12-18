"""User-facing conclusion derived from an audit and the two plan constraints."""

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


def conclude(audit, budget, deadline, *, semantic_checked=True, extra_missing=False, extra_catalog=False):
    findings = audit['findings']
    codes = {finding['code'] for finding in findings}
    blocked = audit['status'] == 'failed' or any(f['severity'] == 'blocking' for f in findings)
    missing = (extra_missing or 'unknown' in (budget, deadline)
               or (audit['status'] == 'incomplete' and bool(codes - CATALOG_NOTES - CONSTRAINT_NOTES)))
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

    violations = [label for value, label in ((budget, 'бюджет'), (deadline, 'срок')) if value == 'violated']
    if violations:
        status, title = 'revise', 'Нужно пересмотреть ' + ' и '.join(violations)
    elif missing:
        status, title = 'missing', 'Нужно уточнить данные плана'
    elif catalog:
        status, title = 'advisory', 'Расчётные проверки пройдены. Есть уточнения перед закупкой'
    elif not semantic_checked:
        status, title = 'checks_only', 'Расчётные проверки пройдены'
    elif findings:
        status, title = 'advisory', 'Проверка пройдена. Есть рекомендации'
    else:
        status, title = 'passed', 'План прошёл проверку'
    return dict(status=status, title=title, details=details, data=data)


def plan_conclusion(bundle, *, semantic_checked):
    docs = {a['kind']: a['payload'] for a in bundle['artifacts']}
    if 'audit' not in docs:
        return None
    audit = docs['audit']
    unclassified = semantic_checked and audit['status'] == 'incomplete' and not audit['findings']
    return conclude(audit, docs.get('estimate', {}).get('budget_status', 'unknown'),
                    docs.get('schedule', {}).get('deadline_status', 'unknown'),
                    semantic_checked=semantic_checked, extra_missing=unclassified)


def studio_conclusion(variant, rooms):
    audit = variant['audit']
    base = [(r.get('plan') or {}).get('audit_conclusion') for r in rooms]
    needs_details = any(c and c['data'] == 'missing' for c in base)
    catalog = any(c and c['data'] == 'catalog' for c in base)
    # A base audit with no published conclusion is still reported as incomplete.
    known = {r['id'] for r, c in zip(rooms, base) if c}
    findings = [f for f in audit['findings']
                if not (f['code'] == 'BASE_INCOMPLETE' and f['room_id'] in known)]
    schedule = variant['schedule']
    result = conclude({**audit, 'findings': findings}, variant['budget_status'],
                      schedule['deadline_status'], extra_missing=needs_details, extra_catalog=catalog)
    # Keep the uncertainty in the contract. Even a provisional plan can already
    # show a missed target, including in just one room of a larger project.
    if result['status'] != 'blocked' and schedule['deadline_status'] == 'unknown':
        late = [r for r in schedule.get('rooms', []) if r['delay_days'] > 0]
        if late:
            result['status'] = 'revise'
            limits = 'бюджет и срок' if variant['budget_status'] == 'violated' else 'срок'
            result['title'] = 'Нужно пересмотреть ' + limits + ' по предварительному графику'
            for room in late:
                result['details'].append(
                    f"{room['room_name']} · по прогнозу позже срока на {room['delay_days']} дн."
                )
    return result
