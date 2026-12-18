import asyncio

from app.basket_revision import documents
from app.plan_tradeoffs import checked_preview
from app.procurement import comparison, service
from oleg_helpers import bundle, EXAMPLE_CHOICES


def test_price_rank_includes_a_timely_option_and_accounts_for_weekends():
    data = bundle()
    extra = service.load('comparison.json')
    data['offers'].extend(extra['offers'])
    data['sources'].extend(extra['sources'])
    result = comparison.baskets(data, EXAMPLE_CHOICES)
    first = result['ranked'][0]
    assert first['total_minor'] == 6710000
    assert first['available_on'] == '2026-10-29' and not first['late']
    assert first['deadline_status'] == 'violated' and first['delay_days'] == 3
    assert first['finish_at'].startswith('2026-11-02')
    assert any(x['deadline_status'] == 'satisfied' for x in result['ranked'])
    for candidate in [result['current'], *result['ranked']]:
        plan = asyncio.run(checked_preview(data, {}, candidate['choices']))
        schedule = documents(plan)['schedule']
        assert candidate['finish_at'] == schedule['finish_at']
        assert candidate['deadline_status'] == schedule['deadline_status']


def test_selected_basket_keeps_calendar_without_replacing_audit_or_contract():
    from fastapi.testclient import TestClient
    from app.procurement.api import create_app

    client = TestClient(create_app())
    data = client.get('/oleg/api/example?expanded=true').json()
    request = {'bundle': data['bundle'], 'choices': data['choices']}
    options = client.post('/oleg/api/baskets', json=request).json()
    for candidate in [*options['ranked'], *options['incomplete']]:
        result = client.post('/oleg/api/run', json={**request, 'choices': candidate['choices']}).json()
        preview = result['view']['schedule']
        assert preview['deadline'] == '2026-10-30'
        for field in ('finish_at', 'deadline_status', 'delay_days'):
            assert preview[field] == candidate[field]
        assert 'schedule' not in result['estimate']['payload']
        assert len(result['results']) == 2


def test_unknown_dates_and_unreachable_schedule_are_not_promised():
    data = bundle()
    next(o for o in data['offers'] if o['id'] == 'floor-s2')['available_on'] = '2032-01-01'
    result = comparison.alternatives(data, EXAMPLE_CHOICES)
    items = {x['option']['offer_id']: x['basket'] for x in result['alternatives']}
    for key in ['floor-s2', 'floor-s3']:
        assert items[key]['deadline_status'] == 'unknown'
        assert items[key]['finish_at'] is None and items[key]['delay_days'] is None
    assert items['floor-s2']['schedule_limit']
    assert items['floor-s1-oak']['deadline_status'] == 'satisfied'
