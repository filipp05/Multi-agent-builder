"""Reprice a selection against one validated snapshot. No model or persistence."""
from app.procurement import agents, service
from app.procurement.stages import artifact_of, build_estimate, build_procurement, load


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
            updated = price(context, rates, {**choices, rid: oid})
            previous, total = current['total_minor'], updated['total_minor']
            result.append({'requirement_id': rid, 'option': option, 'basket': updated,
                           'delta_minor': total - previous if None not in (total, previous) else None})
    return {'current': current, 'alternatives': result}
