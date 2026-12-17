import base64
from copy import deepcopy
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.basket_revision import documents
from app.execution import Event, forecast, record_event, stress
from app.main import create_app
from evals.brief.tradeoffs import baseline
from evals.renovation.run import fixture, with_concept
from test_integration_repairs import confirmed, settled
from test_mvp import Model

ACTIVE = {'designing', 'planning', 'procurement', 'audit'}


def action(**kwargs):
    return {'action_id': str(uuid4()), **kwargs}


def pdf_containing(*lines):
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                             NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    stream = DecodedStreamObject()
    commands = ['BT /F1 14 Tf 40 350 Td']
    for line in lines:
        commands.append(f'({line}) Tj 0 -18 Td')
    stream.set_data((' '.join(commands) + ' ET').encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    out = BytesIO()
    writer.write(out)
    return base64.b64encode(out.getvalue()).decode()


def test_quote_and_measurement_routes_preserve_evidence_and_unknowns(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        dimensions = client.post('/api/evidence/measurements', json={
            'title': 'Signed measurements.pdf', 'pdf_base64': pdf_containing(
                'Length: 520 cm', 'Width: 4 m', 'Height: 2700 mm')}).json()
        assert {k: v['value'] for k, v in dimensions['fields'].items()} == {
            'room.length_m': '5.2', 'room.width_m': '4', 'room.height_m': '2.7'}
        assert dimensions['issues']['room.openings_m2']['status'] == 'missing'
        assert dimensions['fields']['room.length_m']['evidence'][0]['page'] == 1
        conflicting = client.post('/api/evidence/measurements', json={
            'title': 'Повторный обмер', 'text': 'Высота 2,7 м\nВысота 2,9 м\nПроёмы 3,2 м²'}).json()
        assert conflicting['issues']['room.height_m']['status'] == 'conflicting'
        assert 'room.height_m' not in conflicting['fields']
        assert conflicting['fields']['room.openings_m2']['value'] == '3.2'
        quotes = client.post('/api/evidence/quotes', json={'documents': [
            {'title': 'Смета А', 'text': 'Подготовка 8 000 ₽\nПокраска 10 200 ₽\nДоставка 1 200 ₽'},
            {'title': 'Estimate B', 'pdf_base64': pdf_containing(
                'Painting 9 100 RUB', 'Delivery and preparation 2 000 RUB', 'Total 11 100 RUB')},
        ]}).json()['documents']
        assert quotes[0]['categories']['painting'][0]['amount_minor'] == 1_020_000
        assert quotes[1]['categories']['painting'][0]['evidence']['page'] == 1
        assert quotes[1]['categories']['preparation'] == []
        assert quotes[1]['unmapped'][0]['text'] == 'Delivery and preparation 2 000 RUB'
        assert quotes[1]['stated_total']['amount_minor'] == 1_110_000
        assert client.post('/api/evidence/measurements', json={'title': 'Bad', 'pdf_base64': '%%'}).status_code == 422


@pytest.mark.asyncio
async def test_forecast_recovers_after_delay_and_never_moves_paid_or_completed_work():
    case = {'budget_minor': 8_500_000, 'deadline': '2026-10-28', 'start_date': '2026-10-26'}
    original, _, _ = await baseline(with_concept(fixture(case), 'calm'))
    saved = deepcopy(original)
    state = {'version': 0, 'events': [], 'forecast': None, 'selected': None}
    run = original['run_id']
    record_event(original, state, Event(run_id=run, version=0, action_id='done', kind='done', target='prepare'))
    record_event(original, state, Event(run_id=run, version=1, action_id='paid', kind='paid',
                                        target='paint-req', amount_minor=777_000))
    record_event(original, state, Event(run_id=run, version=2, action_id='late', kind='delayed',
                                        target='floor-req', available_on='2026-11-02'))
    first = state['events'][0]['slot']
    paid = state['events'][1]['offer_id']
    projected = await forecast(original, state)
    assert not projected['local_feasible']
    assert projected['status'] == 'feasible'
    assert all(option['items'][0] == first and option['choices']['paint-req'] == paid
               for option in projected['options'])
    assert all(option['paid_minor'] == 777_000 and option['paid_minor'] +
               option['remaining_with_reserve_minor'] == option['total_minor'] for option in projected['options'])
    assert all('floor-req' in option['changed_purchases'] for option in projected['options'])
    variants = await stress(original, state)
    assert {'delivery', 'prices', 'crew'} == {variant['kind'] for variant in variants}
    assert original == saved


def test_precomputed_concept_and_execution_state_survive_api_roundtrip(tmp_path):
    model = Model()
    with TestClient(create_app(data_dir=tmp_path, model=model)) as client:
        brief = confirmed(client, 8_000_000, '2026-10-30')
        url = '/api/projects/' + brief['project_id']
        assert client.post(url + '/plan', json=action(expected_version=brief['state_version'])).status_code == 202
        choices = settled(client, url + '/plan', ACTIVE)
        preview = next(value for value in choices['concept_previews'] if value['concept_id'] == 'calm')
        assert preview['status'] == 'feasible'
        response = client.post(url + '/plan', json=action(expected_version=brief['state_version'],
                               concept_id='calm', expected_run=choices['run_id'], use_preview=True))
        assert response.status_code == 202
        plan = settled(client, url + '/plan', ACTIVE)
        assert plan['basket_attempts'][0]['choices'] == preview['choices']
        assert plan['basket_attempts'][0]['total_minor'] == preview['total_minor']
        assert client.post(url + '/execution/events', json=action(run_id=choices['run_id'],
                           version=0, kind='done', target='prepare')).status_code == 409
        paid = action(run_id=plan['run_id'], version=0, kind='paid', target='paint-req', amount_minor=600000)
        first = client.post(url + '/execution/events', json=paid)
        assert first.status_code == 200 and first.json()['version'] == 1
        assert client.post(url + '/execution/events', json=paid).json()['events'] == first.json()['events']
        planned = client.post(url + '/execution/forecast', json={'run_id': plan['run_id'], 'version': 1})
        assert planned.status_code == 200
        proposal = planned.json()['forecast']['options'][0]
        accepted = client.post(url + '/execution/select', json={'run_id': plan['run_id'], 'version': 1,
                                                                'option_id': proposal['id']})
        assert accepted.status_code == 200 and accepted.json()['version'] == 2

    with TestClient(create_app(data_dir=tmp_path, model=model)) as client:
        assert client.get(url + '/execution').json()['selected']['id'] == proposal['id']
        assert client.get(url + '/plan').json()['bundle'] == plan['bundle']
        assert documents(plan['bundle'])['brief']['budget_minor'] == 8_000_000


def test_workspace_execution_and_import_in_mobile_browser(tmp_path):
    from urllib.parse import urlsplit
    from playwright.sync_api import expect, sync_playwright

    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client, sync_playwright() as pw:
        brief = confirmed(client, 8_500_000, '2026-10-28')
        url = '/api/projects/' + brief['project_id']
        initial = {'expected_version': brief['state_version']}
        assert client.post(url + '/plan', json=action(**initial)).status_code == 202
        design = settled(client, url + '/plan', ACTIVE)
        assert client.post(url + '/plan', json=action(**initial, concept_id='calm',
                           expected_run=design['run_id'], use_preview=True)).status_code == 202
        plan = settled(client, url + '/plan', ACTIVE)
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 390, 'height': 850})
        failures = []
        page.on('pageerror', lambda error: failures.append(str(error)))

        def route(r):
            req = r.request
            response = client.request(req.method, urlsplit(req.url).path, content=req.post_data,
                                      headers={'content-type': 'application/json'})
            r.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers.get('content-type', 'text/plain'))

        page.route('**/*', route)
        page.goto('http://localhost/plan?project=' + brief['project_id'])
        expect(page.get_by_role('heading', name='Исполнение ремонта')).to_be_visible(timeout=10000)
        page.get_by_label('Событие').select_option('done')
        page.get_by_role('button', name='Записать событие').click()
        expect(page.locator('#execution ol')).to_contain_text('Работа завершена по графику')
        page.get_by_role('button', name='Пересчитать оставшиеся работы').click()
        expect(page.get_by_role('button', name='Подтвердить продолжение').first).to_be_visible(timeout=10000)
        page.get_by_role('button', name='Подтвердить продолжение').first.click()
        expect(page.get_by_role('heading', name='Подтверждённое продолжение')).to_be_visible()
        assert client.get(url + '/plan').json()['run_id'] == plan['run_id']
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')

        page.goto('http://localhost/')
        page.get_by_role('button', name='Новый проект', exact=True).click()
        page.get_by_text('Обмер и сметы из документов', exact=True).click()
        page.locator('#measure-text').fill('Длина 4,25 м\nВысота 270 см')
        page.get_by_role('button', name='Прочитать обмер').click()
        page.get_by_role('button', name='Перенести прочитанные размеры в форму').click()
        expect(page.locator('[name="room.length_m"]')).to_have_value('4.25')
        assert not failures
        browser.close()
