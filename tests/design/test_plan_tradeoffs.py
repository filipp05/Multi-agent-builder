from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.basket_revision import documents, limits
from app.main import create_app
from app.plan_tradeoffs import checked_preview, search
from contracts.validate import validate_bundle
from evals.brief.tradeoffs import baseline, fixture
from test_integration_repairs import confirmed, settled
from test_mvp import Model

ACTIVE = {'designing', 'planning', 'procurement', 'audit'}


def start_plan(client, brief):
    url = '/api/projects/' + brief['project_id']
    start = {'action_id': str(uuid4()), 'expected_version': brief['state_version']}
    assert client.post(url + '/plan', json=start).status_code == 202
    concepts = settled(client, url + '/plan', ACTIVE)
    assert concepts['status'] == 'choosing'
    command = {**start, 'action_id': str(uuid4()), 'expected_run': concepts['run_id'], 'concept_id': 'calm'}
    assert client.post(url + '/plan', json=command).status_code == 202
    return url, settled(client, url + '/plan', ACTIVE)


@pytest.mark.asyncio
async def test_two_real_tradeoffs_and_preview_preserves_original_documents():
    original, _, _ = await baseline(fixture(7_000_000, '2026-10-28', 'late_discount'))
    saved = deepcopy(original)
    result = await search(original)
    assert result['state'] == 'options'
    assert [option['patch'] for option in result['options']] == [
        {'deadline': '2026-11-02'}, {'budget_minor': 7_425_000},
    ]
    assert [option['total_minor'] for option in result['options']] == [6_963_000, 7_425_000]
    for option in result['options']:
        preview = await checked_preview(original, option['patch'], option['choices'])
        validate_bundle(preview)
        assert limits(preview) == (0, 0)
        assert documents(preview)['audit']['status'] == option['audit_status'] == 'incomplete'
        assert documents(preview)['design_selection'] == documents(original)['design_selection']
        assert preview['status'] == 'constraints_unresolved'
    assert original == saved


@pytest.mark.asyncio
@pytest.mark.parametrize('variation, state', [
    ('hard_preference', 'blocked_by_design'), ('unknown_delivery', 'missing_data'),
])
async def test_does_not_offer_to_relax_requirements_for_unrelated_issues(variation, state):
    original, _, _ = await baseline(fixture(6_000_000, '2026-10-26', variation))
    result = await search(original)
    assert result['state'] == state
    assert not result['options']
    assert result['checked_baskets'] == 0


def test_http_select_confirm_then_recalculate_exact_basket_after_restart(tmp_path):
    model = Model()
    with TestClient(create_app(data_dir=tmp_path, model=model)) as client:
        brief = confirmed(client, 1)
        url, old_plan = start_plan(client, brief)
        option = old_plan['tradeoffs']['options'][0]
        request = {'action_id': str(uuid4()), 'expected_version': brief['state_version'],
                   'run_id': old_plan['run_id'], 'option_id': option['id']}
        assert client.get(url).json()['artifact'] == brief['artifact']
        assert client.post(url + '/plan/resolve', json={**request, 'option_id': 'invented'}).status_code == 409
        draft = client.post(url + '/plan/resolve', json=request).json()
        replay = client.post(url + '/plan/resolve', json=request)
        assert replay.status_code == 200 and replay.json() == draft
        assert draft['status'] == 'ready_to_confirm'
        assert draft['artifact'] is None
        assert draft['revision'] == 2
        assert {item['field']: item['after'] for item in draft['revision_changes']} == option['patch']
        assert client.post(url + '/plan/resolve', json={**request, 'action_id': str(uuid4())}).status_code == 409
        assert client.get(url + '/plan').json()['stale']
        resume = {'action_id': str(uuid4()), 'expected_version': draft['state_version'], 'resume_resolution': True}
        assert client.post(url + '/plan', json=resume).status_code == 409

    with TestClient(create_app(data_dir=tmp_path, model=model)) as client:
        confirmed_draft = client.post(url + '/confirm', json={'action_id': str(uuid4()),
                                      'expected_version': draft['state_version']}).json()
        assert confirmed_draft['status'] == 'confirmed'
        resume.update(expected_version=confirmed_draft['state_version'])
        before = len(model.calls)
        assert client.post(url + '/plan', json=resume).status_code == 202
        recalculated = settled(client, url + '/plan', ACTIVE)
        assert len(model.calls) == before + 2  # Explanations and semantic audit, without new design or basket choice.
        assert not recalculated['stale']
        assert recalculated['run_id'] != old_plan['run_id']
        assert recalculated['revision'] > old_plan['revision']
        assert recalculated['selected_concept_id'] == old_plan['selected_concept_id']
        assert recalculated['basket_attempts'][0]['choices'] == option['choices']
        assert recalculated['basket_attempts'][0]['total_minor'] == option['total_minor']
        assert recalculated['basket_attempts'][0]['finish_at'] == option['finish_at']
        assert limits(recalculated['bundle']) == (0, 0)
        assert recalculated['status'] == 'constraints_unresolved'
        assert client.get(url + '/plan/history').json()[1]['bundle'] == old_plan['bundle']
        validate_bundle(recalculated['bundle'])


def test_late_selection_is_rejected_after_manual_brief_edit(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        brief = confirmed(client, 1)
        url, plan = start_plan(client, brief)
        option = plan['tradeoffs']['options'][0]
        edit = client.post(url + '/edit', json={'action_id': str(uuid4()), 'expected_version': brief['state_version'],
                          'input': {'text': 'Уточняю бюджет', 'fields': {'budget_minor': 8_000_000}}})
        assert edit.status_code == 202
        revised = settled(client, url, {'running', 'queued'})
        reply = client.post(url + '/plan/resolve', json={'action_id': str(uuid4()), 'run_id': plan['run_id'],
                            'expected_version': revised['state_version'], 'option_id': option['id']})
        assert reply.status_code == 409
        assert client.get(url).json()['draft']['values']['budget_minor'] == 8_000_000
