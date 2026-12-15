"""Measure remedies against the same procurement, schedule and independent audit."""
import argparse
import asyncio
from datetime import datetime
from copy import deepcopy
import json
from pathlib import Path
import time

from app.basket_revision import alternative, documents, limits
from app.brief.model import CodexModel, ModelError, ModelRequest
from app.planning import service as planning
from app.procurement import service as procurement
from contracts.validate import validate_bundle

CASES = (
    ('already_fits', 8_000_000, '2026-10-30', None, False),
    ('automatic_basket_fits', 7_000_000, '2026-10-30', None, False),
    ('budget_only', 6_000_000, '2026-10-30', None, True),
    ('deadline_only', 8_000_000, '2026-10-26', None, True),
    ('both_constraints', 6_000_000, '2026-10-26', None, True),
    ('cheap_late_or_expensive_fast', 7_000_000, '2026-10-28', 'late_discount', True),
    ('unfulfilled_hard_requirement', 6_000_000, '2026-10-26', 'hard_preference', False),
    ('incomplete_delivery_data', 6_000_000, '2026-10-26', 'unknown_delivery', False),
)
ADVICE_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['suggestions'],
    'properties': {'suggestions': {'type': 'array', 'maxItems': 3, 'items': {
        'type': 'object', 'additionalProperties': False, 'required': ['budget_minor', 'deadline'],
        'properties': {'budget_minor': {'type': ['integer', 'null']},
                       'deadline': {'type': ['string', 'null'], 'format': 'date'}},
    }}},
}


def fixture(budget, deadline, variation):
    bundle = procurement.example_bundle()
    brief = documents(bundle)['brief']
    brief.update(budget_minor=budget, deadline=deadline)
    if variation == 'late_discount':
        for offer in bundle['offers']:
            if offer['id'] == 'floor-s1-oak':
                offer['available_on'] = '2026-10-29'
    elif variation == 'hard_preference':
        brief['hard_preferences'].append('Нужен подтверждённый сертификат на выбранный пол')
    elif variation == 'unknown_delivery':
        for offer in bundle['offers']:
            if offer['category'] == 'laminate':
                offer['available_on'] = None
    return bundle


async def calculate(bundle, choices, patch=None):
    data = deepcopy(bundle)
    if patch:
        documents(data)['brief'].update(patch)
    result = await procurement.run(data, choices=choices)
    data['sources'] = result['sources']
    data['artifacts'] = [a for a in data['artifacts'] if a['kind'] in procurement.UPSTREAM]
    data['artifacts'] += [result['procurement'], result['estimate']]
    return (await planning.run(data))['bundle']


async def baseline(initial):
    choices = procurement.example_choices()
    tried = []
    for attempt in range(3):
        current = await calculate(initial, choices)
        tried.append(choices)
        if limits(current) in (None, (0, 0)) or attempt == 2:
            break
        next_choices, _ = await alternative(current, tried)
        if next_choices is None:
            break
        choices = next_choices
    return current, choices, len(tried)


def metric_key(proposal, brief):
    patch = proposal['patch']
    return (patch.get('budget_minor', brief['budget_minor']), patch.get('deadline', brief['deadline']))


async def score(bundle, proposals):
    valid, rejected = [], 0
    brief = documents(bundle)['brief']
    for proposal in proposals:
        patch = proposal['patch']
        if not patch or any(key not in ('budget_minor', 'deadline') or value <= brief[key]
                            for key, value in patch.items()):
            rejected += 1
            continue
        preview = await calculate(bundle, proposal['choices'], patch)
        audit = documents(preview)['audit']
        if limits(preview) != (0, 0) or audit['status'] == 'failed':
            rejected += 1
            continue
        validate_bundle(preview)
        valid.append({'changes': list(metric_key(proposal, brief)), 'audit': audit['status']})
    return {'verified': valid, 'rejected': rejected}


async def advise(model, bundle, choices):
    if limits(bundle) in (None, (0, 0)):
        return [], 0
    docs = documents(bundle)
    data = {'budget_minor': docs['brief']['budget_minor'], 'deadline': docs['brief']['deadline'],
            'total_minor': docs['estimate']['total_minor'], 'finish_at': docs['schedule']['finish_at'],
            'findings': docs['audit']['findings']}
    response = await model.generate(ModelRequest(
        'Предложи максимум три минимальных изменения только лимита бюджета и дедлайна для уже рассчитанной корзины. '
        'Оставляй null для неизменённого параметра. Если помимо денег и срока есть блокирующее нарушение, '
        'которое не устраняется этими изменениями, не предлагай вариантов. Суммы в копейках.',
        data, ADVICE_SCHEMA))
    return [{'patch': {key: value for key, value in row.items() if value is not None}, 'choices': choices}
            for row in response.data['suggestions']], 1


async def run(args):
    rows = []
    model = CodexModel() if args.model else None
    for name, budget, deadline, variation, expected in CASES:
        started = time.monotonic()
        current, choices, attempts = await baseline(fixture(budget, deadline, variation))
        row = {'case': name, 'expected_actionable': expected, 'baseline_status': current['status'],
               'limits_after_basket_revision': limits(current), 'basket_attempts': attempts,
               'baseline_audit': documents(current)['audit']['status']}
        docs = documents(current)
        ceiling = docs['estimate']['total_minor']
        finish = docs['schedule']['finish_at']
        fixed_patch = {}
        if limits(current) is not None:
            if ceiling > budget:
                fixed_patch['budget_minor'] = ceiling
            if finish and datetime.fromisoformat(finish).date().isoformat() > deadline:
                fixed_patch['deadline'] = datetime.fromisoformat(finish).date().isoformat()
        fixed = [{'patch': fixed_patch, 'choices': choices}] if fixed_patch else []
        row['fixed_basket'] = {**await score(current, fixed), 'calls': 0, 'proposals': fixed}
        if args.search:
            from app.plan_tradeoffs import search
            report = await search(current)
            row['search'] = {**await score(current, report['options']), 'calls': 0,
                             'checked_baskets': report['checked_baskets'], 'state': report['state'],
                             'proposals': report['options']}
        if model:
            try:
                proposals, calls = await advise(model, current, choices)
            except ModelError as error:
                row['model'] = {'verified': [], 'rejected': 0, 'calls': 1,
                                'proposals': [], 'provider_error': error.code}
            else:
                row['model'] = {**await score(current, proposals), 'calls': calls, 'proposals': proposals}
        row['elapsed_s'] = round(time.monotonic() - started, 3)
        rows.append(row)
        print(name, row['limits_after_basket_revision'], flush=True)
    with args.output.open('x') as out:
        json.dump(rows, out, ensure_ascii=False, indent=2)
        out.write('\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--search', action='store_true')
    parser.add_argument('--model', action='store_true')
    asyncio.run(run(parser.parse_args()))
