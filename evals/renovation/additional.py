"""Measure execution, stress, quote and measurement behavior on readable fixtures."""
from copy import deepcopy

from app.basket_revision import baskets
from app.execution import Event, calculate, delivery_snapshot, facts, forecast, priority, record_event, stress
from app.project_evidence import Document, measurements, quote
from evals.brief.tradeoffs import fixture as tradeoff_fixture
from evals.brief.tradeoffs import baseline
from evals.renovation.run import fixture, with_concept

EXECUTION = (
    ('normal-after-payment', '2026-10-30', 8_500_000, ('pay-paint',)),
    ('replacement-saves-deadline', '2026-10-28', 8_500_000, ('done-prep', 'pay-paint', 'late-floor')),
    ('paid-late-material-cannot-be-replaced', '2026-10-28', 8_500_000, ('done-prep', 'pay-floor', 'late-floor')),
    ('late-floor-with-buffer', '2026-11-06', 8_500_000, ('done-prep', 'late-floor')),
    ('two-missing-deliveries', '2026-10-28', 8_500_000, ('done-prep', 'late-paint', 'late-floor')),
    ('payment-wipes-out-budget', '2026-10-30', 8_500_000, ('done-prep', 'expensive-paint')),
)

COMMANDS = {
    'pay-paint': {'kind': 'paid', 'target': 'paint-req', 'amount_minor': 650_000},
    'pay-floor': {'kind': 'paid', 'target': 'floor-req', 'amount_minor': 1_850_000},
    'expensive-paint': {'kind': 'paid', 'target': 'paint-req', 'amount_minor': 4_000_000},
    'done-prep': {'kind': 'done', 'target': 'prepare'},
    'late-floor': {'kind': 'delayed', 'target': 'floor-req', 'available_on': '2026-11-02'},
    'late-paint': {'kind': 'delayed', 'target': 'paint-req', 'available_on': '2026-10-29'},
}


async def execution():
    rows = []
    for case, deadline, budget, updates in EXECUTION:
        initial = with_concept(fixture({'budget_minor': budget, 'deadline': deadline,
                                       'start_date': '2026-10-26'}), 'calm')
        bundle, _, _ = await baseline(initial)
        original = deepcopy(bundle)
        state = {'version': 0, 'events': [], 'forecast': None, 'selected': None}
        for update in updates:
            event = Event(run_id=bundle['run_id'], version=state['version'], action_id=update, **COMMANDS[update])
            record_event(bundle, state, event)
        local = await forecast(bundle, state, search=False)
        improved = await forecast(bundle, state)
        source, current, fixed, paid, locked, delays = facts(bundle, state)
        actual = sum(event['amount_minor'] for event in paid.values())
        oracle = None
        async for candidate in baskets(delivery_snapshot(source, delays), locked=locked):
            checked = await calculate(source, candidate.choices, fixed, paid, current, False, delays=delays)
            if checked and priority(checked)[0] == 0:
                if oracle is None or priority(checked) < priority(oracle):
                    oracle = checked
        simulated = await stress(bundle, state)
        for option in improved['options']:
            assert option['items'][:len(fixed)] == fixed
            assert option['paid_minor'] == actual
            assert all(option['choices'][key] == sku for key, sku in locked.items())
            assert option['paid_minor'] + option['remaining_with_reserve_minor'] == option['total_minor']
        assert bundle == original
        rows.append({'id': case, 'oracle_feasible': oracle is not None, 'local_feasible': local['status'] == 'feasible',
                     'workspace_feasible': improved['status'] == 'feasible', 'search_limited': improved['limited'],
                     'reported_options': len(improved['options']), 'paid_minor': actual,
                     'stress_cases': len(simulated), 'stress_violations': sum(
                         not entry['forecast'] or priority(entry['forecast'])[0] != 0 for entry in simulated)})
    return rows


def evidence():
    measurements_cases = [
        ('plain-metric', 'Длина 5 м; ширина 4 м; высота 2,7 м; проёмы 3 м²',
         {'room.length_m': '5', 'room.width_m': '4', 'room.height_m': '2.7', 'room.openings_m2': '3'}, {}),
        ('mixed-units', 'Длина 480 см\nШирина 3600 мм\nВысота 265 см\nПлощадь проёмов 2,25 м²',
         {'room.length_m': '4.8', 'room.width_m': '3.6', 'room.height_m': '2.65', 'room.openings_m2': '2.25'}, {}),
        ('needs-remeasure', 'Длина 4,2 м\nВысота 2,68 м\nВысота 2,78 м',
         {'room.length_m': '4.2'}, {'room.height_m': 'conflicting', 'room.width_m': 'missing'}),
        ('area-is-not-dimension', 'Площадь пола 22 м²\nДлина 5 м\nПроёмы 0 м²',
         {'room.length_m': '5', 'room.openings_m2': '0'}, {'room.width_m': 'missing'}),
    ]
    measurement_rows = []
    for name, text, expected, issues in measurements_cases:
        result = measurements(Document(title=name, text=text))
        actual = {field: value['value'] for field, value in result['fields'].items()}
        exact = all(location['text'] in text.splitlines() for row in result['fields'].values() for location in row['evidence'])
        success = actual == expected and all(result['issues'][key]['status'] == value for key, value in issues.items())
        measurement_rows.append({'id': name, 'correct_fields_and_status': success, 'source_lines_exact': exact})
    quote_cases = [
        ('full-breakdown', 'Подготовка 8 000 ₽\nОкраска 12 300 ₽\nУкладка 19 000 ₽\nДоставка 2500 ₽',
         {'preparation': [800000], 'painting': [1230000], 'installation': [1900000], 'delivery': [250000]}, 0),
        ('scope-bundled', 'Окраска и подготовка 17 200 ₽\nЛаминат 19350 ₽\nИтого 36 550 ₽',
         {'laminate': [1935000]}, 1),
        ('several-lines', 'Покраска 13 000 ₽\nПокраска откосов 3 400 ₽\nДоставка 1 800 ₽',
         {'painting': [1300000, 340000], 'delivery': [180000]}, 0),
        ('unit-vs-total', 'Краска 990 ₽, итого 2 970 ₽\nЛаминат 23 200 ₽', {'laminate': [2320000]}, 1),
    ]
    quote_rows = []
    for name, text, expected, unmapped in quote_cases:
        result = quote(Document(title=name, text=text))
        actual = {key: [item['amount_minor'] for item in rows] for key, rows in result['categories'].items() if rows}
        exact = all(item['evidence']['text'] in text.splitlines()
                    for items in result['categories'].values() for item in items)
        quote_rows.append({'id': name, 'correct_alignment_and_amounts': actual == expected and len(result['unmapped']) == unmapped,
                           'source_lines_exact': exact})
    return {'measurements': measurement_rows, 'quotes': quote_rows}


def scenario_failures(scenarios):
    return sum(not case['forecast'] or priority(case['forecast'])[0] != 0 for case in scenarios)


async def robustness():
    """Select under one shock size, evaluate under unseen, larger shocks."""
    rows = []
    for case, deadline, budget in (
        ('late-discount-narrow-window', '2026-11-02', 8_000_000),
        ('late-discount-few-days-buffer', '2026-11-04', 8_000_000),
        ('late-discount-budget-pressure', '2026-11-03', 7_500_000),
    ):
        bundle, _, _ = await baseline(tradeoff_fixture(budget, deadline, 'late_discount'))
        source, current, fixed, paid, _, _ = facts(bundle, {'events': [], 'selected': None})
        compatible = [candidate async for candidate in baskets(source)
                      if not candidate.budget_gap and not candidate.delay_seconds]
        if not compatible:
            continue
        cheapest = min(compatible, key=lambda x: (x.total_minor, x.finish_at))
        fastest = min(compatible, key=lambda x: (x.finish_at, x.total_minor))
        compared = {tuple(sorted(candidate.choices.items())): candidate for candidate in (cheapest, fastest)}
        evaluated = {}
        for key, candidate in compared.items():
            selected = await calculate(source, candidate.choices, fixed, paid, current, False)
            state = {'events': [], 'selected': selected}
            tuning = await stress(bundle, state)
            held_back = await stress(bundle, state, delay_days=3, price_percent=15, crew_days=2)
            evaluated[key] = {'total_minor': candidate.total_minor, 'finish_at': candidate.finish_at,
                              'selection_violations': scenario_failures(tuning),
                              'unseen_violations': scenario_failures(held_back), 'unseen_cases': len(held_back)}
        robust = min(evaluated.values(), key=lambda row: (row['selection_violations'], row['total_minor']))
        rows.append({'id': case, 'cheapest': evaluated[tuple(sorted(cheapest.choices.items()))], 'robust': robust})
    return rows
