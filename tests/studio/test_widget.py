"""An isolated parent frame drives the production widget. No LibreChat or API needed."""

import pytest
from playwright.sync_api import expect, sync_playwright

from app.studio.connector import widget

HOST = """
<!doctype html>
<style>body{margin:0}iframe{display:block;width:100%;height:860px;border:none}</style>
<iframe sandbox="allow-scripts"></iframe>
<script>
const frame = document.querySelector("iframe");
const messages = [];
const send = data => frame.contentWindow.postMessage({jsonrpc:'2.0',...data}, '*');
const show = structuredContent => send({method:'ui/notifications/tool-result',params:{structuredContent}});
addEventListener('message', event => {
  if (event.source !== frame.contentWindow) return;
  const m=event.data;
  messages.push(m);
  if (m.method==='ui/initialize') {
    send({id:m.id,result:{protocolVersion:'2026-01-26',
      hostCapabilities:{serverResources:{},message:{text:{}}}}});
  } else if (m.method==='ui/notifications/size-changed') {
    frame.style.height = m.params.height + 'px';
  }
});
</script>
"""

VIEW = {
    "id": "a" * 32,
    "version": 4,
    "name": "Моя гостиная",
    "label": "Требования подтверждены",
    "budget_minor": 7_300_000,
    "total_minor": 7_359_000,
    "scene": {
        "length": 5,
        "width": 4,
        "height": 2.7,
        "wall": "#7f8054",
        "floor": "#ca9b5b",
        "layout": "diagonal",
        "furniture": True,
    },
    "versions": [{"revision": 1, "note": "Светлый интерьер"}],
    "render": {"state": "ready", "id": "b" * 64},
    "shopping": {
        "items": [
            {
                "name": "Паркет",
                "shop": "Магазин",
                "quantity": 3,
                "price_minor": 39900,
                "total_minor": 119700,
                "note": "Артикул 123",
            }
        ],
        "subtotal_minor": 119700,
        "warnings": ["Проверьте наличие."],
    },
    "plan": {
        "audit": "incomplete",
        "steps": ["brief", "estimate", "audit"],
        "findings": [{"message": "Нет оттенка краски"}],
    },
}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        yield b
        b.close()


@pytest.fixture
def host(browser):
    html = widget()
    assert len(html.encode()) < 1024**2
    assert "/*THREE_BUNDLE*/" not in html and "/*ROOM_BUNDLE*/" not in html
    page = browser.new_page(viewport={"width": 666, "height": 900})
    requests, errors = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda r: requests.append(r.url))
    page.route("**/*", lambda route: route.abort())
    page.set_content(HOST)
    page.evaluate("html => {frame.srcdoc=html}", html)
    page.wait_for_function(
        "messages.some(m=>m.method==='ui/notifications/initialized')", timeout=7000
    )
    assert page.evaluate("messages[0].params.protocolVersion") == "2026-01-26"
    assert page.evaluate("messages[0].params.appCapabilities") == {}
    yield page, page.frame_locator("iframe")
    assert not page.evaluate("messages.some(m=>m.method==='tools/call')")
    page.close()
    assert not errors
    assert not requests


def test_chat_compares_the_saved_room_without_network_or_write_tools(host, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_linked import Model, act, create

    from app.main import create_app
    from app.studio.connector import call

    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        room = act(client, create(client, "Гостиная"), "product", "oak-natural")
        result = client.portal.call(
            call, client.app.state.studio, "local", "show_room", {"room_id": room["id"]}
        )
    page, frame = host
    assert all("key" not in item for item in result["structuredContent"]["basket_options"]["baskets"])
    page.evaluate("show", result["structuredContent"])
    frame.get_by_text("Сравнить корзины", exact=True).click()
    panel = frame.locator(".rr-picker")
    expect(panel).to_contain_text("Ламинат Дуб Натур")
    panel.get_by_role("button", name="Посмотреть вариант 1").click()
    expect(panel.locator(".rr-basket-preview")).to_contain_text("Предварительная смета")
    expect(panel.get_by_role("button", name="Сохранить новую смету")).to_have_count(0)
    frame.get_by_role("button", name="Визуализация", exact=True).click()
    revision = result["structuredContent"]["comparison_scene"]["revision"]
    frame.get_by_role("button", name=f"Вариант №{revision}").click()
    expect(frame.locator("#caption")).to_contain_text(f"Сравнение с вариантом №{revision}")
    expect(frame.locator("#history")).to_contain_text("для сравнения")
    frame.get_by_role("button", name="Текущий вид").click()
    expect(frame.locator("#planView")).to_be_hidden()
    page.evaluate("show", VIEW)
    expect(frame.locator(".rr-picker")).to_have_count(0)


def test_chat_shows_both_wallpaper_options_alongside_finish_notice(host, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_linked import Model, act, create

    from app.main import create_app
    from app.studio.connector import call

    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = act(c, create(c, "Зал", calculate=False), "product", "paper-leaves")
        room = act(c, act(c, room, "confirm"), "design")
        card = c.portal.call(call, c.app.state.studio, "local", "show_room",
                             {"room_id": room["id"], "panel": "estimate"})["structuredContent"]
    assert card["limits"] and len(card["plan"]["preview"]) == 2
    page, frame = host
    page.evaluate("show", card)
    report = frame.locator("#estimate")
    expect(report).to_contain_text(card["limits"])
    expect(report.locator(".rr-compare")).to_have_count(2)
    for option in card["plan"]["options"]:
        row = report.locator(".rr-compare").filter(has_text=option["name"])
        expect(row).to_be_visible()
        expect(row).to_contain_text("₽")
        expect(row).not_to_contain_text("Уточняется")


def test_chat_shopping_lists_materials_from_the_current_estimate(host, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_linked import Model, act, create

    from app.main import create_app
    from app.studio.connector import call

    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        def goods_card(room):
            return client.portal.call(
                call, client.app.state.studio, "local", "show_room",
                {"room_id": room["id"], "panel": "goods"},
            )["structuredContent"]

        base = create(client, "Гостиная без замен")
        original = goods_card(base)
        oak = act(client, base, "product", "oak-natural")
        with_oak = goods_card(oak)
        wallpaper = act(client, oak, "product", "paper-leaves")
        incomplete = goods_card(act(client, wallpaper, "product", "paper-leaves"))

    page, frame = host
    report = frame.locator("#estimate")
    rows = report.locator('.rr-item[data-kind="material"]')
    page.evaluate("show", original)
    expect(frame.locator("#purchases")).to_be_hidden()
    expect(frame.locator("#goods")).to_be_empty()
    expect(report.locator("#materials")).to_be_visible()
    for name in ("Комплект подготовки", "Краска", "Ламинат"):
        expect(rows.filter(has_text=name)).to_have_count(1)
    expect(report).to_contain_text("Учебная смета")
    laminate = next(line for line in original["quote"]["lines"]
                    if line["kind"] == "material" and line["category"] == "laminate")
    expect(rows.filter(has_text="Ламинат")).to_contain_text(f"{laminate['quantity']} уп.")
    expect(report.locator(".rr-row").filter(has_text="Материалы и товары")).to_contain_text("27 800 ₽")

    page.evaluate("show", with_oak)
    selected = rows.filter(has_text="Ламинат Дуб Натур")
    expect(selected).to_contain_text("12 уп.")
    expect(selected.locator("code")).to_have_count(1)
    expect(selected).to_contain_text("Наличие не проверено")
    expect(frame.locator("#goods")).to_be_empty()

    page.evaluate("show", incomplete)
    expect(rows.filter(has_text="Обои")).to_contain_text("Уточняется")
    expect(rows.filter(has_text="Kleo Extra")).to_have_count(1)
    expect(report.locator(".rr-row").filter(has_text="Материалы и товары")).to_contain_text("Уточняется")


def test_chat_plan_links_audit_to_replacements_and_calendar(host, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from test_linked import Model, act, create

    from app.main import create_app
    from app.studio.connector import call

    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        original = create(client, "Гостиная")
        room = act(client, original, "delay", "floor-req", "2027-02-16")
        result = client.portal.call(
            call, client.app.state.studio, "local", "show_room", {"room_id": room["id"]}
        )

    card = result["structuredContent"]
    original_conclusion = original["plan"]["audit_conclusion"]
    assert card["plan"]["audit_conclusion"] == original_conclusion
    title = "По графику ремонт опоздает на 1 день"
    page, frame = host
    page.evaluate("show", card)
    frame.get_by_role("button", name="План", exact=True).click()
    check = frame.locator("#estimate")
    expect(frame.get_by_text(title, exact=True)).to_have_count(1)
    expect(check.get_by_text(title, exact=True)).to_be_visible()
    expect(check).to_contain_text("Окончание по графику — 16.02.2027 в 17:00.")
    expect(check).to_contain_text("Дедлайн — 15.02.2027. Опоздание — 1 день.")
    expect(check).not_to_contain_text(original_conclusion["title"])
    expect(check).not_to_contain_text("Расчётный график укладывается в срок")
    expect(check).not_to_contain_text("Прогноз для исходной сметы")
    expect(frame.locator("#path")).to_be_hidden()
    frame.get_by_text("Технические подробности", exact=True).click()
    expect(frame.locator("#path .step")).to_have_count(8)
    expect(check.locator(".rr-compare")).to_contain_text("Ламинат · доставка 16 февраля")
    expect(check.get_by_text("Ламинат · доставка", exact=True)).to_be_visible()
    expect(check.get_by_text("16 февраля 2027 г.", exact=True)).to_be_visible()
    expect(check.locator(".rr-picker")).to_have_count(1)

    check.get_by_text("Найти замену", exact=True).click()
    options = check.locator(".rr-picker")
    cards = options.locator(".rr-basket")
    expect(cards.first).to_contain_text("Ламинат")
    expect(cards.first).to_contain_text("В срок")
    cards.first.get_by_role("button", name="Посмотреть вариант 1").click()
    expect(options.locator(".rr-basket-preview")).to_contain_text("Завершение работ")
    expect(options.get_by_role("button", name="Сохранить новую смету")).to_have_count(0)
    expect(options).to_contain_text("Сравнение доступно без замены плана")
    options.get_by_role("button", name="Исправить дату поставки").click()
    expect(check.get_by_label("Новая дата поставки")).to_be_focused()
    assert not page.evaluate("messages.some(m=>m.method==='ui/message')")

    check.get_by_text("Изменить дату поставки", exact=True).click()
    field = check.get_by_label("Новая дата поставки")
    expect(field).to_have_value("2027-02-16")
    field.fill("2027-02-12")
    plan = frame.locator("#requestPlan")
    submit = check.get_by_role("button", name="Отправить в чат")
    plan.click()
    expect(submit).to_be_disabled()
    expect(frame.locator("#requestStatus")).to_contain_text("запрос актуального плана")
    field.press("Enter")
    expect(check.get_by_role("status")).to_be_empty()
    page.wait_for_function("messages.some(m=>m.method==='ui/message')")
    assert page.evaluate("messages.filter(m=>m.method==='ui/message').length") == 1
    page.evaluate("send({id:messages.find(m=>m.method==='ui/message').id,result:{isError:true}})")
    expect(submit).to_be_enabled()
    expect(plan).to_be_enabled()
    expect(field).to_have_value("2027-02-12")
    submit.click()
    expect(plan).to_be_disabled()
    expect(field).to_be_disabled()
    expect(frame.locator("#requestStatus")).to_contain_text("изменение даты поставки")
    page.wait_for_function("messages.filter(m=>m.method==='ui/message').length===2")
    request = page.evaluate("messages.filter(m=>m.method==='ui/message').at(-1)")
    assert request["params"]["role"] == "user"
    text = request["params"]["content"][0]["text"]
    assert room["id"] in text and "floor-req" in text and "2027-02-12" in text
    page.evaluate("id=>send({id,result:{isError:true}})", request["id"])
    expect(check.get_by_role("status")).to_contain_text("Отправка не подтверждена.")
    check.get_by_role("button", name="Отправить в чат").click()
    assert page.evaluate("messages.filter(m=>m.method==='ui/message').length") == 2
    expect(plan).to_be_enabled()
    page.evaluate("frame.srcdoc=frame.srcdoc")
    page.wait_for_function("messages.filter(m=>m.method==='ui/notifications/initialized').length===2")
    page.evaluate("show", card)
    frame.get_by_role("button", name="План", exact=True).click()
    check.get_by_text("Изменить дату поставки", exact=True).click()
    field.fill("2027-02-12")
    check.get_by_role("button", name="Отправить в чат").click()
    page.wait_for_function("messages.filter(m=>m.method==='ui/message').length===3")
    page.evaluate("send({id:messages.filter(m=>m.method==='ui/message').at(-1).id,result:{}})")
    expect(check.get_by_role("status")).to_contain_text("Запрос отправлен.")


def test_chat_snapshot_requests_the_latest_plan_only_on_click(host):
    page, frame = host
    page.set_viewport_size({"width": 320, "height": 900})
    page.evaluate("show", VIEW)
    expect(frame.locator("#snapshot")).to_contain_text("На момент сообщения")
    expect(frame.locator("#source")).not_to_contain_text("Версия комнаты")
    assert not page.evaluate("messages.some(m=>m.method==='ui/message')")
    button = frame.get_by_role("button", name="Запросить план в чате")
    button.click()
    expect(button).to_be_disabled()
    page.wait_for_function("messages.some(m=>m.method==='ui/message')")
    req = page.evaluate("messages.find(m=>m.method==='ui/message')")
    text = req["params"]["content"][0]["text"]
    assert VIEW["id"] in text and "без изменений и пересчёта" in text
    page.evaluate("id=>send({id,result:{}})", req["id"])
    expect(frame.locator("#requestStatus")).to_contain_text("Запрос отправлен")
    expect(frame.locator("#title")).to_have_text(VIEW["name"])
    page.evaluate("show", {**VIEW, "id": "invalid"})
    expect(button).to_be_hidden()
    expect(frame.locator("#requestStatus")).to_contain_text("Попросите в чате")
    assert page.evaluate("messages.filter(m=>m.method==='ui/message').length") == 1


def test_room_in_chat_and_readonly_image(host):
    page, f = host
    view = {
        **VIEW, "plan": {
            **VIEW["plan"], "audit_conclusion": {
                "status": "revise",
                "title": "Нужно пересмотреть бюджет",
                "details": ["Расчётная смета превышает бюджет."],
            },
        },
    }
    page.evaluate("show", view)
    expect(f.locator("canvas")).to_be_visible()
    expect(f.locator("#summary")).to_be_hidden()
    f.get_by_role("button", name="План", exact=True).click()
    expect(f.locator("#summary")).to_contain_text("590 ₽")
    expect(f.locator("#planStatus")).to_contain_text("Нужно пересмотреть бюджет")
    f.get_by_text("Покупки", exact=True).click()
    expect(f.locator("#goods")).to_contain_text("Паркет")
    expect(f.locator("#goods")).to_contain_text("Проверьте наличие")
    expect(f.locator("#planStatus")).to_contain_text("Расчётная смета превышает бюджет.")
    expect(f.locator("#planStatus")).to_contain_text("Нет оттенка краски")
    f.get_by_role("button", name="Визуализация", exact=True).click()
    f.get_by_text("Иллюстрация", exact=True).click()
    page.wait_for_function("messages.some(m=>m.method==='resources/read')")
    request = page.evaluate("messages.find(m=>m.method==='resources/read')")
    assert request["params"]["uri"] == f"studio://images/{VIEW['id']}/{VIEW['render']['id']}.png"
    page.evaluate(
        """req=>{
        const blob=document.createElement('canvas').toDataURL().split(',')[1];
        send({id:req.id,result:{contents:[{uri:req.params.uri,mimeType:'image/png',blob}]}});
    }""",
        request,
    )
    expect(f.locator("#image")).to_be_visible()
    f.get_by_text("3D", exact=True).click()
    f.get_by_text("Иллюстрация", exact=True).click()
    assert page.evaluate("messages.filter(m=>m.method==='resources/read').length") == 1
    page.evaluate("send({id:'stop',method:'ui/resource-teardown'})")
    page.wait_for_function("messages.some(m=>m.id==='stop'&&m.result)")
    expect(f.locator("canvas")).to_have_count(0)


def test_missing_geometry_limits_and_safe_history(host):
    page, f = host
    page.set_viewport_size({"width": 320, "height": 900})
    unsafe = '<img src="https://invalid.test/" onerror="alert(1)">'
    page.evaluate(
        "show",
        {
            **VIEW,
            "scene": None,
            "render": None,
            "total_minor": None,
            "name": unsafe,
            "limits": "Смета устарела",
            "questions": [{"message": "Какая высота стен?"}],
            "versions": [{"revision": 1, "note": unsafe, "detail": "Обои · Диагональная укладка"}],
        },
    )
    expect(f.locator("#title")).to_have_text(unsafe)
    expect(f.locator("#planStatus")).to_contain_text("Какая высота стен?")
    expect(f.locator("#summary")).to_contain_text("Уточняется")
    expect(f.locator("#estimate")).to_contain_text("Смета устарела")
    f.get_by_role("button", name="Визуализация", exact=True).click()
    f.get_by_text("История оформления").click()
    expect(f.locator("#history")).to_contain_text(unsafe)
    expect(f.locator("#history")).to_contain_text("Обои · Диагональная укладка")
    assert f.locator("#title img,#history img,canvas").count() == 0
    assert f.locator("body").evaluate("b=>b.scrollWidth <= 320")
    f.get_by_text("Иллюстрация", exact=True).click()
    expect(f.locator("#renderState")).to_contain_text("иллюстрации пока нет")
    assert not page.evaluate("messages.some(m=>m.method==='resources/read')")
    page.evaluate("send({method:'ui/notifications/tool-result',params:{isError:true}})")
    expect(f.locator("#status")).to_contain_text("Не удалось")


def test_late_image_does_not_replace_current_revision(host):
    page, f = host
    page.evaluate("show", VIEW)
    f.get_by_text("Иллюстрация", exact=True).click()
    page.wait_for_function("messages.some(m=>m.method==='resources/read')")
    page.evaluate("show", {**VIEW, "name": "Версия 2", "render": {"state": "pending"}})
    expect(f.locator("#title")).to_have_text("Версия 2")
    page.evaluate("""()=>{
        const req=messages.find(m=>m.method==='resources/read');
        const blob=document.createElement('canvas').toDataURL().split(',')[1];
        send({id:req.id,result:{contents:[{uri:req.params.uri,mimeType:'image/png',blob}]}});
    }""")
    f.get_by_text("Иллюстрация", exact=True).click()
    expect(f.locator("#renderState")).to_contain_text("готовится")
    expect(f.locator("#image")).to_be_hidden()


def test_no_external_or_mismatched_images(host):
    page, f = host
    page.evaluate("show", {**VIEW, "render": {"state": "ready", "id": "../other/secret"}})
    f.get_by_text("Иллюстрация", exact=True).click()
    expect(f.locator("#renderState")).to_contain_text("недоступна")
    assert not page.evaluate("messages.some(m=>m.method==='resources/read')")
    page.evaluate("show", VIEW)
    expect(f.locator("canvas")).to_be_visible()
    f.get_by_text("Иллюстрация", exact=True).click()
    page.wait_for_function("messages.some(m=>m.method==='resources/read')")
    page.evaluate("""()=>{
        const req=messages.find(m=>m.method==='resources/read');
        const blob=document.createElement('canvas').toDataURL().split(',')[1];
        send({id:req.id,result:{contents:[{uri:'https://invalid.test/',mimeType:'image/png',blob}]}});
    }""")
    expect(f.locator("#renderState")).to_contain_text("недоступна")
    assert not f.locator("#image").get_attribute("src")


def test_priced_rooms_excluded_from_combined_purchase(host):
    page, frame = host
    rooms = [dict(id=str(i), name="Зал", version=3, total_minor=8119073) for i in range(2)]
    warning = "На квартиру нужно 4 рул., на распродаже было 2."
    selected = dict(total_minor=None, grand_total_minor=None, missing=["Зал", "Зал"],
                    missing_room_ids=["0", "1"], shortages=[warning], known_minor=0,
                    items=[], schedule={"items": []})
    page.evaluate("show", dict(view="apartment", rooms=rooms,
                               portfolio=dict(count=2, warnings=[warning], selected=selected)))
    report = frame.locator("#apartment")
    expect(report.locator(".rr-hero")).to_contain_text("Рассчитано комнат · 2 из 2")
    expect(report.locator(".rr-hero")).to_contain_text(warning)
    expect(report.locator(".rr-price")).to_have_count(0)
    expect(report.locator(".rr-row").filter(has_text="Не входит в сумму")).to_have_count(2)
    report.evaluate("""() => Object.defineProperty(navigator, "clipboard",
        {value: {writeText: async text => { window.copied = text }}})""")

    def copy():
        report.get_by_role("button", name="Скопировать сводку").click()
        return report.evaluate("() => window.copied").replace("\u00a0", " ")

    text = copy()
    assert text.count("Не входит в сумму") == 2 and text.count(warning) == 1
    assert "Итого" not in text and "Экономия" not in text
    rooms[0].update(repair_minor=7100000, furniture_minor=1019073)
    selected.update(total_minor=15219073, grand_total_minor=16238146, missing=[],
                    missing_room_ids=[], shortages=[], consolidated_minor=15059073, savings_minor=160000)
    page.evaluate("show", dict(view="apartment", rooms=rooms,
                               portfolio=dict(count=2, warnings=[], selected=selected)))
    text = copy()
    assert "Ремонт 71 000 ₽ · мебель 10 190,73 ₽" in text
    assert "При общей закупке без мебели · 150 590,73 ₽" in text
    assert "Экономия на упаковках · 1 600 ₽" in text


def test_apartment_report_does_not_show_previous_room(host):
    page, frame = host
    page.set_viewport_size({"width": 320, "height": 920})
    page.evaluate("show", VIEW)
    expect(frame.locator("#project")).to_be_visible()
    title = "<img src=x onerror=alert(1)>"
    page.evaluate(
        "show",
        {
            "view": "apartment",
            "rooms": [{"name": title, "version": 3, "total_minor": None}],
            "portfolio": {
                "count": 1,
                "budget_minor": 12000000,
                "warnings": [],
                "selected": {
                    "total_minor": None,
                    "grand_total_minor": None,
                    "missing": [title],
                    "known_minor": 0,
                    "items": [],
                    "schedule": {"items": []},
                },
            },
        },
    )
    expect(frame.locator("#project")).to_be_hidden()
    expect(frame.locator("#apartment")).to_contain_text(title)
    expect(frame.locator("#apartment img")).to_have_count(0)
    expect(frame.locator("#apartment")).to_contain_text("Рассчитано комнат · 0 из 1")
    expect(frame.locator("#apartment .rr-price")).to_have_count(0)
    expect(frame.locator("#apartment")).not_to_contain_text("Уточняется")
    expect(frame.locator("canvas")).to_have_count(0)
    page.evaluate("show", VIEW)
    expect(frame.locator("#apartment")).to_be_hidden()
    expect(frame.locator("#project")).to_be_visible()


def test_compare_room_keeps_one_viewer_and_camera_without_changing_the_plan(host):
    page, frame = host
    page.set_viewport_size({"width": 390, "height": 900})
    previous = {**VIEW["scene"], "wall": "#446677", "wallpaper": True, "layout": "straight"}
    page.evaluate("show", {**VIEW, "comparison_scene": {"revision": 1, "scene": previous}})
    current = frame.get_by_role("button", name="Текущий вид")
    alt = frame.get_by_role("button", name="Вариант №1")
    expect(current).to_have_attribute("aria-pressed", "true")
    room = frame.locator("canvas")
    expect(room).to_be_visible()
    initial = room.screenshot()
    frame.get_by_title("Повернуть вправо").click()
    frame.get_by_title("Приблизить", exact=True).click()
    moved = room.screenshot()
    assert moved != initial
    alt.click()
    expect(alt).to_have_attribute("aria-pressed", "true")
    expect(frame.locator("#caption")).to_contain_text("Обои")
    expect(frame.get_by_title("Стена · #446677")).to_be_visible()
    expect(frame.locator("#summary")).to_be_hidden()
    assert moved != room.screenshot()
    current.click()
    assert moved == room.screenshot()
    expect(frame.locator("#summary")).to_contain_text("590 ₽")
    expect(frame.locator("#caption")).to_contain_text("Окраска")
    expect(room).to_have_count(1)
    alt.click()
    frame.get_by_role("button", name="План", exact=True).click()
    frame.get_by_text("Покупки", exact=True).click()
    expect(frame.get_by_title("Стена · #7f8054")).to_be_hidden()
    expect(frame.locator("#summary")).to_contain_text("590 ₽")
    expect(frame.locator("#goods")).to_contain_text("Паркет")
    page.evaluate("show", {**VIEW, "id": "d" * 32})
    expect(alt).to_be_hidden()
    expect(frame.locator("#caption")).to_contain_text("Окраска")
    assert not page.evaluate("messages.some(m=>m.method==='resources/read')")


def test_mobile_tabs_fit_without_breaking_words(host):
    page, frame = host
    page.evaluate("show", VIEW)
    primary = frame.get_by_role("navigation", name="Разделы комнаты").get_by_role("button")
    secondary = frame.get_by_role("navigation", name="Вид визуализации").get_by_role("button")
    expect(primary).to_have_text(["Визуализация", "План"])
    expect(secondary).to_have_text(["3D", "Иллюстрация"])
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        for buttons in (primary, secondary):
            rows = buttons.evaluate_all("""buttons => buttons.map(button => {
                const range = document.createRange();
                range.selectNodeContents(button);
                const rect = button.getBoundingClientRect();
                return [rect.top, rect.right, range.getClientRects().length];
            })""")
            assert all(right <= width and lines == 1 for _, right, lines in rows)
            assert len({top for top, _, _ in rows}) == 1


def test_compare_room_in_svg_fallback(host):
    page, frame = host
    other = {**VIEW["scene"], "wall": "#446677", "wallpaper": True}
    page.evaluate("show", {**VIEW, "comparison_scene": {"revision": 3, "scene": other}})
    frame.locator("canvas").dispatch_event("webglcontextlost")
    room = frame.locator("#room svg")
    expect(room).to_be_visible()
    before = room.inner_html()
    frame.get_by_role("button", name="Вариант №3").click()
    assert "#446677" in room.inner_html()
    frame.get_by_role("button", name="Текущий вид").click()
    assert room.inner_html() == before


def test_host_theme_switch_preserves_scene_and_open_tab(host):
    page, f = host
    page.evaluate("show", VIEW)
    doc = f.locator("html")
    canvas = f.locator("canvas")
    expect(canvas).to_be_visible()
    f.get_by_title("Повернуть вправо").click()
    canvas.evaluate("el => window.savedCanvas = el")
    page.evaluate("send({method:'ui/notifications/host-context-changed',params:{theme:'dark'}})")
    expect(doc).to_have_css("background-color", "rgb(32, 33, 34)")
    expect(f.locator("#title")).to_have_css("color", "rgb(241, 243, 242)")
    assert canvas.evaluate("el => window.savedCanvas === el")
    expect(f.get_by_title("Повернуть вправо")).to_have_css("color", "rgb(242, 244, 243)")
    f.get_by_text("План", exact=True).click()
    expect(f.locator("#estimate")).to_be_visible()
    page.evaluate("send({method:'ui/notifications/host-context-changed',params:{theme:'other'}})")
    page.evaluate(
        "send({method:'ui/notifications/host-context-changed',params:{containerDimensions:{width:320}}})"
    )
    expect(doc).to_have_attribute("data-theme", "dark")
    page.evaluate("send({method:'ui/notifications/host-context-changed',params:{theme:'light'}})")
    expect(doc).to_have_css("background-color", "rgb(255, 255, 255)")
    expect(f.locator("#estimate")).to_be_visible()
    page.emulate_media(color_scheme="dark")
    expect(doc).to_have_attribute("data-theme", "light")


@pytest.mark.parametrize("theme", ["light", "dark", None])
def test_initial_theme_precedes_system_setting(browser, theme):
    system = "dark" if theme != "dark" else "light"
    page = browser.new_page(color_scheme=system)
    try:
        page.set_content(
            HOST.replace(
                "hostCapabilities:",
                "hostContext:{theme:" + repr(theme or "") + "},hostCapabilities:",
            )
        )
        page.evaluate("html => {frame.srcdoc=html}", widget())
        page.wait_for_function("messages.some(m=>m.method==='ui/notifications/initialized')")
        doc = page.frame_locator("iframe").locator("html")
        expect(doc).to_have_attribute("data-theme", theme or system)
        page.emulate_media(color_scheme="light" if system == "dark" else "dark")
        expect(doc).to_have_attribute("data-theme", theme or "light")
    finally:
        page.close()


def test_product_source_is_selectable_and_never_opens_untrusted_urls(host):
    from app.studio.catalog import product_list

    page, f = host
    product = next(p for p in product_list() if p["id"] == "paper-leaves")
    good = {**product, "quantity": 2, "total_minor": product["price_minor"] * 2}
    forged = {**good, "url": "https://invalid.test/", "name": "Чужая ссылка"}
    page.evaluate("show", {**VIEW, "shopping": {"items": [good, forged]}})
    f.get_by_role("button", name="План", exact=True).click()
    f.get_by_text("Покупки", exact=True).click()
    expect(f.locator("#goods")).to_contain_text("Цена на 16.12.2026 · Наличие не проверено")
    f.get_by_text("Адрес товара у продавца", exact=True).click()
    expect(f.locator("#goods code")).to_have_text(product["url"])
    expect(f.locator("#goods a")).to_have_count(0)
    expect(f.locator("#goods")).not_to_contain_text("invalid.test")


def test_sofa_measurements_follow_preview_on_mobile_and_both_themes(host):
    page, frame = host
    page.set_viewport_size({"width": 390, "height": 900})
    fit = {
        "name": "Диван Лён <img>",
        "dimensions_cm": [177, 86, 85],
        "wall_axis": "length",
        "fits": True,
        "message": "Перед диваном 314 см. Проверьте двери и проходы.",
        "clearance_cm": 314,
    }
    blocked = {
        **fit,
        "name": "Диван XL",
        "dimensions_cm": [510, 86, 85],
        "fits": False,
        "message": "Не хватает 10 см вдоль стены.",
    }
    scene = {**VIEW["scene"], "sofa_fit": fit}
    previous = {"scene": {**scene, "sofa_fit": blocked}, "revision": 1}
    page.evaluate("show", {**VIEW, "scene": scene, "comparison_scene": previous})
    info = frame.locator("#sofaFit")
    expect(info).to_contain_text("Диван Лён <img>")
    expect(info.locator("img")).to_have_count(0)
    expect(info).to_contain_text("177 × 86 × 85 см")
    expect(info).to_contain_text(fit["message"])
    expect(info).to_have_css("background-color", "rgb(237, 243, 235)")
    frame.get_by_role("button", name="Вариант №1").click()
    expect(info).to_contain_text("Диван XL")
    expect(info).to_contain_text(blocked["message"])
    expect(info).not_to_contain_text("314 см")
    expect(info).to_have_css("background-color", "rgb(251, 240, 222)")
    page.set_viewport_size({"width": 320, "height": 900})
    page.evaluate(
        "send({method:'ui/notifications/host-context-changed',params:{theme:'dark'}})"
    )
    expect(info).to_have_css("background-color", "rgb(67, 50, 36)")
    assert frame.locator("html").evaluate("el => el.scrollWidth <= el.clientWidth")
    frame.get_by_role("button", name="Текущий вид").click()
    expect(info).to_have_css("background-color", "rgb(36, 61, 53)")
    expect(info).to_contain_text(fit["message"])
    frame.get_by_role("button", name="План", exact=True).click()
    expect(info).to_be_hidden()
    page.evaluate("show", VIEW)
    expect(frame.locator("#space")).to_be_visible()
    expect(info).to_be_hidden()


def test_requested_panel_and_preview_before_selection(host, tmp_path, monkeypatch):
    from test_linked import Model, TestClient, create, create_app
    from app.studio.connector import call

    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    page, frame = host
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        room = create(client, "Примерка")
        for extra in ({"panel":"space"}, {"preview_product_id":"sofa-arklow"}):
            result = client.portal.call(call, client.app.state.studio, "local","show_room",{"room_id":room["id"], **extra})
            page.evaluate("show",result["structuredContent"])
            expect(frame.locator("#space")).to_be_visible()
            expect(frame.locator("#planView")).to_be_hidden()
            if "preview_product_id" in extra:
                expect(frame.locator("#sofaFit")).to_contain_text("Арклоу")
                expect(frame.locator("#caption")).to_contain_text("Смета не изменилась")
                frame.locator("#selected").click()
                expect(frame.locator("#planView")).to_be_hidden()
                expect(frame.locator("#sofaFit")).to_be_hidden()
