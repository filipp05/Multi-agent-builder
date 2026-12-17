import pytest
from fastapi.testclient import TestClient

from app.procurement.api import create_app
from oleg_helpers import bundle, EXAMPLE_CHOICES


@pytest.mark.parametrize('fault', ['quantity', 'reserve', 'version', 'parent', 'duplicate', 'kind'])
def test_malformed_or_unrelated_documents(fault):
    client = TestClient(create_app())
    data = bundle()
    result = client.post('/oleg/api/run', json={'bundle': data, 'choices': EXAMPLE_CHOICES}).json()
    proc, est = result['procurement'], result['estimate']
    if fault == 'quantity':
        proc['payload']['purchases'][0]['purchased_quantity']['value'] = 'bad'
    elif fault == 'reserve':
        est['payload']['reserve_percent'] = 'NaN'
    elif fault == 'version':
        est['revision'] += 1
    elif fault == 'parent':
        est['input_artifact_ids'][0] = 'missing'
    elif fault == 'duplicate':
        est['artifact_id'] = proc['artifact_id']
    else:
        est = proc
    response = client.post('/oleg/api/check', json={'bundle': data, 'procurement': proc, 'estimate': est})
    assert response.status_code == 422
    assert response.json()['detail']
    if fault == 'quantity':
        assert 'procurement.payload.purchases[0].purchased_quantity.value' in response.json()['detail']
        assert 'artifact_id' not in response.json()['detail']
