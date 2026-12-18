import pytest
from fastapi.testclient import TestClient

from app.procurement.api import create_app
from oleg_helpers import FakeModel, bundle


@pytest.mark.parametrize('fault', ['selection', 'task', 'requirements', 'tasks', 'zero', 'parent'])
def test_invalid_plan_rejected_before_model(fault):
    data = bundle()
    docs = {a['kind']: a for a in data['artifacts']}
    work = docs['work_plan']['payload']
    if fault == 'selection':
        docs['design_selection']['payload']['concept_id'] = 'missing'
    elif fault == 'task':
        work['requirements'][0]['task_ids'] = ['missing']
    elif fault == 'zero':
        work['requirements'][0]['base_quantity']['value'] = '0'
    elif fault == 'parent':
        docs['work_plan']['input_artifact_ids'] = [docs['brief']['artifact_id']]
    else:
        work[fault].append(work[fault][0])
    model = FakeModel()
    response = TestClient(create_app(model)).post('/oleg/api/run', json={'bundle': data})
    assert response.status_code == 422
    assert not model.requests


@pytest.mark.parametrize('fault', ['dates', 'room', 'zero_hours', 'cycle', 'unknown', 'duplicate'])
def test_invalid_conditions_rejected_before_both_model_calls(fault):
    data = bundle()
    docs = {a['kind']: a['payload'] for a in data['artifacts']}
    tasks = docs['work_plan']['tasks']
    if fault == 'dates':
        docs['brief']['deadline'] = '2020-01-01'
    elif fault == 'room':
        docs['brief']['room']['openings_m2'] = '999'
    elif fault == 'zero_hours':
        tasks[0]['labor_hours'] = '0'
    elif fault == 'cycle':
        tasks[0]['predecessor_ids'] = [tasks[1]['id']]
        tasks[1]['predecessor_ids'] = [tasks[0]['id']]
    elif fault == 'unknown':
        tasks[1]['predecessor_ids'] = ['missing']
    else:
        tasks[1]['predecessor_ids'] = [tasks[0]['id']] * 2
    model = FakeModel()
    response = TestClient(create_app(model)).post('/oleg/api/run', json={'bundle': data})
    assert response.status_code == 422
    assert not model.requests
