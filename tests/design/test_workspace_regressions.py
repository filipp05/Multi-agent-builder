"""Regression coverage for applying actuals and resuming a revised plan."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.basket_revision import documents
from app.brief.repository import Conflict
from app.execution import Event, forecast, record_event
from app.main import create_app
from evals.brief.tradeoffs import baseline, fixture
from test_integration_repairs import confirmed, settled
from test_mvp import Model
from test_plan_tradeoffs import ACTIVE, start_plan


def journal():
    return {'version': 0, 'events': [], 'forecast': None, 'selected': None}


def record(bundle, state, kind, target, **fields):
    event = Event(run_id=bundle['run_id'], version=state['version'], action_id=str(uuid4()),
                  kind=kind, target=target, **fields)
    record_event(bundle, state, event)


@pytest.mark.asyncio
@pytest.mark.parametrize('budget,payment,total', [
    (6_600_000, 250_000, 6_600_000),  # Discount brings the forecast exactly to the limit.
    (6_600_000, 350_000, 6_710_000),  # Still over, but by a different amount.
    (7_000_000, 800_000, 7_205_000),  # Originally within budget.
])
async def test_payment_revises_only_the_budget_warning(budget, payment, total):
    bundle, _, _ = await baseline(fixture(budget, '2026-10-26', None))
    original = deepcopy(bundle)
    state = journal()
    record(bundle, state, 'paid', 'paint-req', amount_minor=payment)
    option, = (await forecast(bundle, state, search=False))['options']
    assert option['total_minor'] == total
    assert option['budget_status'] == ('satisfied' if total <= budget else 'violated')
    warnings = {f['code']: f['message'] for f in documents(bundle)['audit']['findings']
                if f['code'] != 'BUDGET_EXCEEDED'}
    assert {'UNVERIFIED_FINISH', 'UNDISCLOSED_PREPARATION_KIT', 'DEADLINE_EXCEEDED'} <= warnings.keys()
    assert option['audit_status'] == 'incomplete'
    assert set(warnings.values()) <= set(option['findings'])
    excess = [message for message in option['findings'] if 'Бюджет превышен' in message]
    if total > budget:
        assert len(excess) == 1 and f'{total - budget} коп.' in excess[0]
    else:
        assert excess == []
    assert bundle == original


@pytest.mark.asyncio
async def test_delayed_paint_blocks_only_the_conflicting_slot_until_schedule_changes():
    bundle, _, _ = await baseline(fixture(8_000_000, '2026-10-30', None))
    state = journal()
    record(bundle, state, 'delayed', 'paint-req', available_on='2026-10-28')
    record(bundle, state, 'done', 'prepare')
    original = deepcopy(state)
    with pytest.raises(Conflict, match='поставк'):
        record(bundle, state, 'done', 'paint-task')
    assert state == original
    option, = (await forecast(bundle, state, search=False))['options']
    assert option['items'][1]['start_at'][:10] == '2026-10-28'
    assert any('раздельную доставку' in message for message in option['findings'])
    state['selected'] = option
    record(bundle, state, 'done', 'paint-task')
    assert state['events'][-1]['slot'] == option['items'][1]


@pytest.mark.asyncio
@pytest.mark.parametrize('locked', [False, True])
async def test_year_end_delay_does_not_abort_the_search_or_hide_an_impossible_date(locked):
    bundle, _, _ = await baseline(fixture(8_000_000, '2026-10-30', None))
    state = journal()
    if locked:
        record(bundle, state, 'paid', 'prep-req', amount_minor=400_000)
    record(bundle, state, 'delayed', 'prep-req', available_on='2027-10-26')
    result = await forecast(bundle, state)
    assert not result['local_feasible']
    if locked:
        assert result['status'] == 'unresolved'
        assert not result['options']
    else:
        assert result['status'] == 'feasible'
        assert result['options']
        assert all('prep-req' in option['changed_purchases'] for option in result['options'])
        state['selected'] = result['options'][0]
        # The old offer's delay does not affect a replacement.
        record(bundle, state, 'done', 'prepare')


def test_revised_budget_refreshes_previews_without_rewriting_history(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        brief = confirmed(client, 1)
        url, old = start_plan(client, brief)
        first = next(p for p in old['concept_previews'] if p['concept_id'] == 'calm')
        assert first['status'] == 'requires_change'
        option = old['tradeoffs']['options'][0]
        draft = client.post(url + '/plan/resolve', json={
            'action_id': str(uuid4()), 'expected_version': brief['state_version'],
            'run_id': old['run_id'], 'option_id': option['id']}).json()
        accepted = client.post(url + '/confirm', json={
            'action_id': str(uuid4()), 'expected_version': draft['state_version']}).json()
        resumed = client.post(url + '/plan', json={
            'action_id': str(uuid4()), 'expected_version': accepted['state_version'],
            'resume_resolution': True})
        assert resumed.status_code == 202
        assert resumed.json().get('concept_previews') != old['concept_previews']
        latest = settled(client, url + '/plan', ACTIVE)
        previews = latest['concept_previews']
        assert len(previews) == len(old['concept_previews'])
        calm = next(p for p in previews if p['concept_id'] == 'calm')
        assert calm['status'] == 'feasible'
        assert calm['budget_gap_minor'] == 0
        assert calm['audit_status'] == 'incomplete'
        for preview in previews:
            if 'total_minor' in preview:
                assert preview['budget_gap_minor'] == max(0, preview['total_minor'] - option['patch']['budget_minor'])
        assert client.get(url + '/plan/history').json()[1]['concept_previews'] == old['concept_previews']
