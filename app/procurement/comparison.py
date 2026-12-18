"""Reprice a selection against one validated snapshot. No model or persistence."""
from math import prod

from app.procurement import agents, service
from app.procurement.calendar_preview import CalendarPreview
from app.procurement.stages import MinimumOrderError, artifact_of, build_estimate, build_procurement, load


def subtotal(lines, kind):
    amounts = [line['amount_minor'] for line in lines if line['kind'] == kind]
    return None if None in amounts else sum(amounts)


def priced_documents(context, rates, choices):
    procurement, _, _ = build_procurement(context, choices, rates)
    doc = {'kind': 'procurement', 'payload': procurement}
    estimate, _, _ = build_estimate({**context, 'input_artifacts': context['input_artifacts'] + [doc]}, rates)
    return procurement, estimate


def price(context, rates, choices):
    procurement, estimate = priced_documents(context, rates, choices)
    dates = [d['available_on'] for d in procurement['deliveries']]
    latest = max(dates) if dates and None not in dates else None
    deadline = artifact_of(context, 'brief')['payload']['deadline']
    return {'choices': choices, **procurement,
            'materials_minor': subtotal(estimate['lines'], 'material'),
            'delivery_minor': subtotal(estimate['lines'], 'delivery'),
            'labor_minor': subtotal(estimate['lines'], 'labor'),
            'reserve_minor': estimate['reserve_minor'], 'total_minor': estimate['total_minor'],
            'available_on': latest, 'late': any(d and d > deadline for d in dates)}


def alternatives(bundle, choices):
    rates = load('rates.json')
    *_, context = service.contexts_from(bundle, rates)
    calendar = CalendarPreview(context)
    current = calendar.add_schedule(price(context, rates, choices))
    result = []
    for rid, options in agents.candidates(context, rates).items():
        for option in options:
            oid = option['offer_id']
            if oid == choices[rid]:
                continue
            try:
                updated = calendar.add_schedule(price(context, rates, {**choices, rid: oid}))
            except MinimumOrderError:
                continue
            previous, total = current['total_minor'], updated['total_minor']
            result.append({'requirement_id': rid, 'option': option, 'basket': updated,
                           'delta_minor': total - previous if None not in (total, previous) else None})
    return {'current': current, 'alternatives': result}


MAX_COMPARISONS = 128


def sampled_choices(options, current, count, limit):
    """Include the current basket and single-supplier options before sampling the rest."""
    groups = {rid: sorted(x['offer_id'] for x in options[rid]) for rid in sorted(options)}
    seen = {tuple(current[rid] for rid in groups)}
    if count > limit:
        stores = {}
        for rid in groups:
            for item in options[rid]:
                if item['delivery_minor'] is None or item['available_on'] is None:
                    continue
                store = stores.setdefault(item['supplier_id'], {})
                score = (item['amount_minor'], item['available_on'], item['offer_id'])
                if rid not in store or score < store[rid]:
                    store[rid] = score
        for supplier in sorted(stores):
            if len(seen) >= limit:
                return
            store = stores[supplier]
            if len(store) == len(groups):
                key = tuple(store[rid][2] for rid in groups)
                if key not in seen:
                    seen.add(key)
                    yield dict(zip(groups, key))
    for i in range(limit):
        if len(seen) >= limit:
            return
        offset = i * (count - 1) // max(limit - 1, 1)
        candidate = {}
        for rid, group in groups.items():
            offset, position = divmod(offset, len(group))
            candidate[rid] = group[position]
        key = tuple(candidate.values())
        if key not in seen:
            seen.add(key)
            yield candidate


def baskets(bundle, choices):
    """Compare at most MAX_COMPARISONS baskets, including the current selection."""
    rates = load('rates.json')
    *_, context = service.contexts_from(bundle, rates)
    calendar = CalendarPreview(context)
    current = calendar.add_schedule(price(context, rates, choices))
    options = agents.candidates(context, rates)
    count = prod(len(group) for group in options.values())
    valid, incomplete = [], []
    checked = 1
    for candidate in sampled_choices(options, choices, count, min(count, MAX_COMPARISONS)):
        checked += 1
        try:
            result = calendar.add_schedule(price(context, rates, candidate))
        except MinimumOrderError:
            continue
        if result['total_minor'] is None or result['deadline_status'] == 'unknown':
            incomplete.append(result)
        else:
            valid.append(result)
    valid.sort(key=lambda x: (x['late'], x['total_minor'], x['available_on'], len(x['deliveries'])))
    ranked = valid[:3]
    timely = next((item for item in valid if item['deadline_status'] == 'satisfied'), None)
    if timely and timely not in ranked:
        ranked[-1] = timely
    return {'current': current, 'checked': checked, 'combinations': count,
            'ranked': ranked, 'incomplete_count': len(incomplete), 'incomplete': incomplete[:1]}
