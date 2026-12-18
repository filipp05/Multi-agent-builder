from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from app.procurement.api import create_app
from oleg_helpers import FakeModel


@pytest.fixture
def page():
    model = FakeModel()
    errors = []
    with TestClient(create_app(model)) as client, sync_playwright() as pw:
        browser = pw.chromium.launch()
        tab = browser.new_page()
        tab.on('pageerror', lambda error: errors.append(str(error)))

        def route(r):
            req = r.request
            url = urlsplit(req.url)
            response = client.request(req.method, url.path, params=url.query, content=req.post_data,
                                      headers={'content-type': 'application/json'})
            r.fulfill(status=response.status_code, body=response.content,
                      headers={'content-type': response.headers['content-type']})

        tab.route('**/*', route)
        tab.goto('http://localhost/oleg/')
        expect(tab.locator('#label')).to_be_visible()
        yield tab
        browser.close()
    assert not errors
    assert not model.requests


def test_edits_and_rejected_choices_hide_previous_estimate(page):
    page.click('#manual')
    expect(page.locator('.total')).to_be_visible()
    for value in ['{}', 'null', '{']:
        page.fill('#choices', value)
        expect(page.locator('#result')).to_be_hidden()
        page.click('#manual')
        expect(page.locator('#status')).to_have_class('error')
        expect(page.locator('#result')).to_be_hidden()
    page.click('#load')
    expect(page.locator('#choices')).not_to_have_value('{')
    page.click('#manual')
    expect(page.locator('.total')).to_be_visible()
    page.fill('#bundle', '{}')
    expect(page.locator('#result')).to_be_hidden()


def test_late_response_cannot_restore_previous_estimate(page):
    pending = []
    page.route('**/api/run', lambda route: pending.append(route))
    with page.expect_request('**/api/run'):
        page.click('#manual')
    expect(page.locator('#manual')).to_be_disabled()
    page.fill('#choices', '{}')
    with page.expect_response('**/api/run'):
        pending.pop().fallback()
    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    expect(page.locator('#result')).to_be_hidden()
    expect(page.locator('#status')).to_be_empty()


def test_compare_deadlines_before_applying(page):
    page.click('#expanded')
    expect(page.locator('#label')).to_contain_text('24 предложениями')
    page.click('#manual')
    page.click('#baskets')
    cards = page.locator('#comparison article')
    expect(cards.nth(1).locator('.finish')).to_contain_text('02.11.2026 · позже срока на 3 дн.')
    expect(page.locator('#comparison article:has(button) .finish.satisfied').first).to_contain_text('в срок')
    cards.nth(1).locator('button').click()
    expect(page.locator('#totals')).to_contain_text('02.11.2026 · позже срока на 3 дн.')
    page.click('#alternatives')
    expect(page.locator('#comparison')).to_contain_text('Срок работ пока неизвестен')


def test_choose_compatible_floor(page):
    import re
    page.click('#manual')
    page.click('#alternatives')
    expect(page.locator('#comparison')).to_contain_text('Разница неизвестна')
    expect(page.locator('#comparison')).not_to_contain_text('floor-s1-wet')
    page.get_by_role('button', name='Выбрать floor-s1-oak').click()
    expect(page.locator('.total')).to_have_text(re.compile(r'69\s*850,00\s*₽'))
    expect(page.locator('#purchases')).to_contain_text('floor-s1-oak')
    expect(page.locator('#comparison')).to_be_empty()


def test_compare_and_apply_expanded_basket(page):
    page.set_viewport_size({'width': 320, 'height': 780})
    page.click('#expanded')
    expect(page.locator('#label')).to_contain_text('24 предложениями')
    page.click('#manual')
    page.click('#baskets')
    expect(page.locator('#comparison')).to_contain_text('Проверено 128')
    expect(page.locator('#comparison')).to_contain_text('неполными данными')
    first = page.locator('#comparison article').nth(1)
    expect(first).to_contain_text('Дешевле на')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    expect(first.locator('.shipments')).to_contain_text('10.2026')
    expected = first.locator('h3').text_content().split(' · ')[1]
    first.locator('button').click()
    expect(page.locator('.total')).to_have_text(expected)
