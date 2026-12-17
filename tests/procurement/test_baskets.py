import asyncio

from fastapi.testclient import TestClient

from app.procurement.api import create_app
from app.basket_revision import baskets
from oleg_helpers import EXAMPLE_CHOICES, FakeModel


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


def test_search_includes_lowest_cost_single_store_and_counts_current_once(monkeypatch):
    from app.procurement import comparison

    client = TestClient(create_app())
    data = expanded(client)
    seen = []
    price = comparison.price

    def record(context, rates, choices):
        seen.append(tuple(sorted(choices.items())))
        return price(context, rates, choices)

    monkeypatch.setattr(comparison, 'price', record)
    result = comparison.baskets(**data)
    assert len(set(seen)) == len(seen) == result['checked'] == 128
    assert result['ranked'][0]['total_minor'] == 6710000
    assert result['ranked'][0]['delivery_minor'] == 0
    data['bundle']['offers'].reverse()
    assert comparison.baskets(**data) == result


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


def test_search_skips_under_minimum_instead_of_aborting():
    data = expanded(TestClient(create_app()))['bundle']
    allowed = {'primer', 'paint', 'floor', 'paint-s4', 'floor-s4'}
    data['offers'] = [x for x in data['offers'] if x['id'] in allowed]

    async def collect():
        return [b.choices async for b in baskets(data)]

    results = asyncio.run(collect())
    assert len(results) == 3
    assert EXAMPLE_CHOICES in results
    assert {**EXAMPLE_CHOICES, 'paint-req': 'paint-s4'} not in results
    assert {**EXAMPLE_CHOICES, 'paint-req': 'paint-s4', 'floor-req': 'floor-s4'} in results


def test_model_sees_minimum_and_invalid_selection_stops_before_explanation():
    model = FakeModel({**EXAMPLE_CHOICES, 'paint-req': 'paint-s4'})
    client = TestClient(create_app(model))
    data = expanded(client)
    response = client.post('/oleg/api/run', json={'bundle': data['bundle']})
    assert response.status_code == 503 and response.json()['code'] == 'invalid_choice'
    assert len(model.requests) == 1
    options = model.requests[0].data['candidates']['paint-req']
    assert next(x for x in options if x['offer_id'] == 'paint-s4')['minimum_minor'] == 1200000
