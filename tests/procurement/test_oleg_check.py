import asyncio
from copy import deepcopy

from contracts.validate import validate_bundle
from app.procurement import calc, service
from oleg_helpers import EXAMPLE_CHOICES, RATES, bundle, raw_example


def control():
    data = bundle()
    out = asyncio.run(service.run(data, choices=EXAMPLE_CHOICES))
    return data, out['procurement'], out['estimate'], out['sources']


def codes(data, proc, est):
    return {f['code'] for f in service.verify(data, proc, est, RATES)}


def retotal(est, percent=None):
    """Согласованно пересчитать итоги после подмены, чтобы подмена не выдала себя арифметикой."""
    est['payload'].update(calc.totals(est['payload']['lines'], percent or est['payload']['reserve_percent'], 8000000))


def test_correct_documents_have_no_findings():
    data, proc, est, _ = control()
    assert service.verify(data, proc, est, RATES) == []


def test_detects_packs_rounded_down():
    data, proc, est, _ = control()
    floor = next(p for p in proc['payload']['purchases'] if p['offer_id'] == 'floor')
    floor.update(pack_count=9, purchased_quantity={'value': '19.8', 'unit': 'm2'}, amount_minor=1800000)
    next(x for x in est['payload']['lines'] if x['reference_id'] == floor['id'])['amount_minor'] = 1800000
    retotal(est)
    assert 'PACKS_ROUNDED_DOWN' in codes(data, proc, est)


def test_detects_repeated_delivery():
    data, proc, est, _ = control()
    extra = {**deepcopy(proc['payload']['deliveries'][0]), 'id': 'delivery-store-1-again'}
    proc['payload']['deliveries'].append(extra)
    est['payload']['lines'].append({'id': 'line-again', 'kind': 'delivery', 'reference_id': extra['id'], 'amount_minor': 250000, 'source_ids': extra['source_ids']})
    retotal(est)
    assert 'DUPLICATE_DELIVERY' in codes(data, proc, est)


def test_detects_reserve_lowered_without_rule_change():
    data, proc, est, sources = control()
    retotal(est, '5')
    assert est['payload']['total_minor'] == 7087500
    assert 'RESERVE_RULE' in codes(data, proc, est)
    # Общий валидатор проверяет только согласованность арифметики со ставкой из документа, поэтому подмену не видит.
    assembled = service.assemble_bundle(raw_example() | {'offers': data['offers']}, proc, est, sources)
    validate_bundle(assembled)


def test_detects_changed_line_amount_and_double_count():
    data, proc, est, _ = control()
    labor = next(x for x in est['payload']['lines'] if x['kind'] == 'labor')
    labor['amount_minor'] -= 100000
    est['payload']['lines'].append(deepcopy(labor))
    retotal(est)
    assert {'LINE_AMOUNT', 'DOUBLE_COUNT'} <= codes(data, proc, est)


def test_checks_dates_and_provenance_even_when_totals_match():
    data, proc, est, _ = control()
    delivery = proc['payload']['deliveries'][0]
    delivery.update(available_on='2099-12-31', source_ids=['wrong'])
    est['payload']['lines'][0]['source_ids'] = ['wrong']
    est['source_ids'] = proc['source_ids'] = ['wrong']
    assert codes(data, proc, est) == {
        'DELIVERY_DATE', 'DELIVERY_SOURCES', 'LINE_SOURCES', 'PROCUREMENT_SOURCES', 'ESTIMATE_SOURCES'}


def test_broken_references_to_unchanged_lines():
    data, proc, est, _ = control()
    proc['payload']['purchases'][0]['id'] = 'renamed'
    proc['payload']['deliveries'][0]['id'] = 'other'
    assert codes(data, proc, est) == {'PURCHASE_REFERENCE', 'DELIVERY_REFERENCE'}


def test_same_line_id_for_different_articles_is_not_a_valid_estimate():
    data, proc, est, _ = control()
    lines = est['payload']['lines']
    lines[1]['id'] = lines[0]['id']
    findings = service.verify(data, proc, est)
    assert [(f['code'], f['path']) for f in findings] == [('DUPLICATE_ID', 'estimate.lines[1].id')]


def test_duplicate_ids_do_not_mask_double_count_and_other_errors():
    data, proc, est, _ = control()
    proc['payload']['deliveries'].append(deepcopy(proc['payload']['deliveries'][0]))
    proc['payload']['purchases'][1]['id'] = proc['payload']['purchases'][0]['id']
    findings = service.verify(data, proc, est)
    assert {f['path'] for f in findings if f['code'] == 'DUPLICATE_ID'} == {
        'procurement.deliveries[1].id', 'procurement.purchases[1].id'}
    assert 'DUPLICATE_DELIVERY' in {f['code'] for f in findings}
