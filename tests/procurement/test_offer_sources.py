from fastapi.testclient import TestClient

from app.procurement.api import create_app
from oleg_helpers import bundle, EXAMPLE_CHOICES, FakeModel


def test_orphan_offer_cannot_be_recommended_or_manually_purchased():
    data = bundle()
    floor = next(o for o in data['offers'] if o['id'] == 'floor-s1-oak')
    floor['source_ids'].append('missing')
    model = FakeModel()
    client = TestClient(create_app(model))
    assert client.post('/oleg/api/run', json={'bundle': data}).status_code == 200
    options = model.requests[0].data['candidates']['floor-req']
    assert 'floor-s1-oak' not in {x['offer_id'] for x in options}
    choices = {**EXAMPLE_CHOICES, 'floor-req': 'floor-s1-oak'}
    assert client.post('/oleg/api/run', json={'bundle': data, 'choices': choices}).status_code == 422


def test_no_source_for_a_whole_category_stops_before_model():
    data = bundle()
    for offer in data['offers']:
        if offer['category'] == 'laminate':
            offer['source_ids'] = ['missing']
    model = FakeModel()
    response = TestClient(create_app(model)).post('/oleg/api/run', json={'bundle': data})
    assert response.status_code == 422
    assert 'floor-req' in response.json()['detail']
    assert model.requests == []
