from types import SimpleNamespace

import pytest

from app.brief.repository import Conflict
from app.pipeline import Pipeline
from app.procurement.comparison import alternatives
from test_mvp import Model, Repo, drain


@pytest.mark.asyncio
async def test_basket_change_is_validated_idempotent_and_reaudited(tmp_path):
    repo = Repo()
    pid = repo.project['project_id']
    pipeline = Pipeline(repo, Model(), tmp_path/'plans.db')
    design = await pipeline.start(pid, 'design', 2)
    await drain(pipeline)
    selected = await pipeline.start(pid, 'pick', 2, 'calm', design['run_id'])
    await drain(pipeline)
    run = selected['run_id']
    before = pipeline.current(pid)
    original = before['basket_attempts'][-1]['choices']
    options = alternatives(before['bundle'], original)['alternatives']
    option = next(x for x in options if x['basket']['total_minor'] and x['delta_minor'])
    choices = option['basket']['choices']
    for bad in [original, {}, {**choices, option['requirement_id']: 'missing'}]:
        with pytest.raises(Conflict):
            await pipeline.revise_basket(pid, 'bad', run, bad)
    assert len(pipeline.store.history(pid)) == 2
    started = await pipeline.revise_basket(pid, 'apply', run, choices)
    repeat = await pipeline.revise_basket(pid, 'apply', run, choices)
    assert repeat['run_id'] == started['run_id']
    await drain(pipeline)
    after = pipeline.current(pid)
    assert after['revision'] == before['revision'] + 1
    assert after['basket_attempts'][0]['choices'] == choices
    assert after['purchases']['total_minor'] == option['basket']['total_minor']
    assert after['bundle']['artifacts'][-1]['kind'] == 'audit'
    assert pipeline.store.get(pid, run)['bundle'] == before['bundle']
    with pytest.raises(Conflict):
        await pipeline.revise_basket(pid, 'late', run, choices)
    assert len(pipeline.store.history(pid)) == 3


def test_http_cannot_fork_away_execution_facts(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from test_integration_repairs import confirmed, settled

    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        brief = confirmed(client, 8000000)
        url = '/api/projects/' + brief['project_id']
        command = {'expected_version': brief['state_version'], 'action_id': 'design'}
        client.post(url + '/plan', json=command).raise_for_status()
        design = settled(client, url + '/plan', {'designing'})
        command.update(expected_run=design['run_id'], concept_id='calm', action_id='select')
        client.post(url + '/plan', json=command).raise_for_status()
        plan = settled(client, url + '/plan', {'planning', 'procurement', 'audit'})
        original = plan['basket_attempts'][-1]['choices']
        option = next(x for x in alternatives(plan['bundle'], original)['alternatives']
                      if x['basket']['total_minor'])
        request = {'action_id': 'replace', 'expected_run': plan['run_id'], 'choices': option['basket']['choices']}
        state = client.app.state
        if hasattr(state, 'execution'):
            event = {'action_id': 'payment', 'kind': 'paid', 'run_id': plan['run_id'], 'version': 0,
                     'target': option['requirement_id'], 'amount_minor': 230000}
            client.post(url + '/execution/events', json=event).raise_for_status()
            journal = state.execution.load(plan['run_id'])
        else:
            journal = {'events': [{'kind': 'paid'}], 'selected': None}
            state.execution = SimpleNamespace(load=lambda run: journal)
        rejected = client.post(url + '/plan/basket', json=request)
        assert rejected.status_code == 409 and 'Исполнение ремонта' in rejected.json()['detail']
        assert client.get(url + '/plan').json()['run_id'] == plan['run_id']
        assert len(client.get(url + '/plan/history').json()) == 2
        assert state.execution.load(plan['run_id']) == journal
        journal = {'events': [], 'selected': {'choices': original}}
        state.execution = SimpleNamespace(load=lambda run: journal)
        assert client.post(url + '/plan/basket', json=request).status_code == 409
        journal['selected'] = None
        assert client.post(url + '/plan/basket', json=request).status_code == 202
        journal['events'] = [{'kind': 'delayed'}]
        assert client.post(url + '/plan/basket', json=request).status_code == 202
        assert len(client.get(url + '/plan/history').json()) == 3
