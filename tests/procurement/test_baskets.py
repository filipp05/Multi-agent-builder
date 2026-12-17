from fastapi.testclient import TestClient

from app.procurement.api import create_app


def expanded(client):
    data = client.get('/oleg/api/example?expanded=true').json()
    assert len(data['bundle']['offers']) == 24
    return {'bundle': data['bundle'], 'choices': data['choices']}


def test_minimum_counts_only_goods_from_the_same_supplier():
    client = TestClient(create_app())
    data = expanded(client)
    data['choices']['paint-req'] = 'paint-s4'
    response = client.post('/oleg/api/run', json=data)
    assert response.status_code == 422 and 'Минимальный заказ' in response.json()['detail']
    data['choices']['floor-req'] = 'floor-s4'
    view = client.post('/oleg/api/run', json=data).json()['view']
    assert view['subtotals']['delivery'] == 700000
    assert len(view['deliveries']) == 2


def test_search_is_bounded_and_incomplete_prices_are_separate():
    client = TestClient(create_app())
    data = expanded(client)
    result = client.post('/oleg/api/baskets', json=data).json()
    assert result['checked'] == 128 < result['combinations']
    assert result['incomplete_count'] and result['incomplete'][0]['total_minor'] is None
    assert len(result['ranked']) == 3
    for candidate in result['ranked']:
        assert candidate['available_on'] and candidate['total_minor']
        actual = client.post('/oleg/api/run', json={**data, 'choices': candidate['choices']}).json()
        assert actual['view']['total_minor'] == candidate['total_minor']


def test_lower_material_cost_can_lose_after_delivery():
    client = TestClient(create_app())
    data = expanded(client)
    data['bundle']['offers'] = [x for x in data['bundle']['offers']
                                if x['id'] in {'primer-s2', 'paint-s2', 'floor-s2-light', 'floor-s1-oak'}]
    data['choices'] = {'prep-req': 'primer-s2', 'paint-req': 'paint-s2', 'floor-req': 'floor-s1-oak'}
    result = client.post('/oleg/api/baskets', json=data).json()
    before, after = result['current'], result['ranked'][0]
    assert before['materials_minor'] < after['materials_minor']
    assert after['delivery_minor'] == 0 < before['delivery_minor']
    assert after['total_minor'] < before['total_minor']
