"""Reprice a selection against one validated snapshot. No model or persistence."""
from math import prod

from app.procurement import agents, service
from app.procurement.stages import MinimumOrderError, artifact_of, build_estimate, build_procurement, load


def subtotal(lines, kind):
    amounts = [line['amount_minor'] for line in lines if line['kind'] == kind]
    return None if None in amounts else sum(amounts)


def price(context, rates, choices):
    procurement, _, _ = build_procurement(context, choices, rates)
    doc = {'kind': 'procurement', 'payload': procurement}
    estimate, _, _ = build_estimate({**context, 'input_artifacts': context['input_artifacts'] + [doc]}, rates)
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
    current = price(context, rates, choices)
    result = []
    for rid, options in agents.candidates(context, rates).items():
        for option in options:
            oid = option['offer_id']
            if oid == choices[rid]:
                continue
            try:
                updated = price(context, rates, {**choices, rid: oid})
            except MinimumOrderError:
                continue
            previous, total = current['total_minor'], updated['total_minor']
            result.append({'requirement_id': rid, 'option': option, 'basket': updated,
                           'delta_minor': total - previous if None not in (total, previous) else None})
    return {'current': current, 'alternatives': result}


MAX_COMPARISONS = 128


def baskets(bundle, choices):
    """Evenly sample the Cartesian product without building all combinations."""
    rates = load('rates.json')
    *_, context = service.contexts_from(bundle, rates)
    current = price(context, rates, choices)
    options = agents.candidates(context, rates)
    groups = {rid: sorted(x['offer_id'] for x in options[rid]) for rid in sorted(options)}
    count = prod(len(group) for group in groups.values())
    valid, incomplete = [], []
    checked = min(count, MAX_COMPARISONS)
    for i in range(checked):
        offset = i * (count - 1) // max(checked - 1, 1)
        candidate = {}
        for rid, group in groups.items():
            offset, position = divmod(offset, len(group))
            candidate[rid] = group[position]
        if candidate == choices:
            continue
        try:
            result = price(context, rates, candidate)
        except MinimumOrderError:
            continue
        if result['total_minor'] is None or result['available_on'] is None:
            incomplete.append(result)
        else:
            valid.append(result)
    valid.sort(key=lambda x: (x['late'], x['total_minor'], x['available_on'], len(x['deliveries'])))
    return {'current': current, 'checked': checked, 'combinations': count,
            'ranked': valid[:3], 'incomplete_count': len(incomplete), 'incomplete': incomplete[:1]}
