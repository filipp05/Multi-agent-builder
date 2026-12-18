from fastapi.testclient import TestClient

from app.procurement.api import create_app
from oleg_helpers import bundle, EXAMPLE_CHOICES, FakeModel


def test_compatible_replacements_reprice_all_lines():
    model = FakeModel()
    client = TestClient(create_app(model))
    payload = {'bundle': bundle(), 'choices': EXAMPLE_CHOICES}
    result = client.post('/oleg/api/alternatives', json=payload).json()
    assert result['current']['total_minor'] == 7425000
    items = {x['option']['offer_id']: x for x in result['alternatives']}
    assert not {'floor-s1-wet', 'paint-s1-facade', 'paint-s2-kg'} & items.keys()
    oak = items['floor-s1-oak']
    assert oak['delta_minor'] == -440000
    assert oak['basket']['total_minor'] == 6985000
    assert items['paint-s3']['delta_minor'] is None
    assert items['paint-s3']['basket']['delivery_minor'] is None
    for item in items.values():
        updated = item['basket']
        out = client.post('/oleg/api/run', json={**payload, 'choices': updated['choices']}).json()
        assert out['view']['total_minor'] == updated['total_minor']
    assert not model.requests


def test_comparison_requires_valid_explicit_choices():
    client = TestClient(create_app())
    for choices in [None, {}, {**EXAMPLE_CHOICES, 'floor-req': 'floor-s1-wet'}]:
        r = client.post('/oleg/api/alternatives', json={'bundle': bundle(), 'choices': choices})
        assert r.status_code == 422
