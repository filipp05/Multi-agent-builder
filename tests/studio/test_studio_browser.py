"""Offline Studio E2E. Real HTTP routes, persistence and planner, deterministic models."""

import asyncio
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
import pytest

from app.brief.model import ModelReply
from app.main import create_app
from app.studio.schema import Finish

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "design"))
try:
    from test_mvp import Model
finally:
    sys.path.pop(0)


class StudioModel(Model):
    async def generate(self, request):
        if "candidates" in request.schema["properties"]:
            for item in request.data["inputs"]:
                if item["text"] == "Бюджет теперь 80 000 рублей":
                    candidate = dict(field_path="budget_minor", value="8000000",
                                     input_id=item["id"], quote="80 000")
                    return ModelReply(dict(candidates=[candidate], ambiguities=[], unsupported_requests=[]), {})
        if "wallpaper" not in request.schema["properties"]:
            return await super().generate(request)
        assert request.data["edit"] == "Сделай стену зелёной, оставь пол"
        finish = {key: request.data["scene"][key] for key in Finish.model_fields}
        finish.update(wall="#8e9a73", description="Шалфейная стена и прежнее покрытие пола")
        return ModelReply(finish, {"provider": "fixture"})


class LocalIllustrator:
    """Return the actual 3D frame. Deliberately never contacts Gemini."""

    model = "echo-png"
    configured = True

    def __init__(self):
        self.calls = []
        self.pause = False

    async def generate(self, prompt, references):
        while self.pause:
            await asyncio.sleep(0.05)
        self.calls.append(references)
        assert references[0].startswith(b"\x89PNG\r\n\x1a\n")
        return references[0]


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    images = LocalIllustrator()
    app = create_app(data_dir=tmp_path, model=StudioModel(), images=images)
    with TestClient(app) as client, sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport={"width": 1350, "height": 940}, reduced_motion="reduce")
        page.set_default_timeout(12000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def route(r):
            req = r.request
            url = urlsplit(req.url)
            if url.hostname != "localhost":
                errors.append("Unexpected network request")
                r.abort()
                return
            response = client.request(
                req.method,
                url.path,
                params=url.query,
                content=req.post_data_buffer,
                headers={"content-type": "application/json"},
            )
            if response.status_code >= 400:
                errors.append((response.status_code, url.path))
            r.fulfill(
                status=response.status_code, body=response.content, headers=dict(response.headers)
            )

        page.route("**/*", route)
        page.goto("http://localhost/studio")
        yield page, images
        browser.close()
        assert not errors, errors


def capture(page, name):
    """Keep offline screenshots with disposable browser artifacts."""
    folder = ROOT / ".scratch" / "studio-browser"
    folder.mkdir(parents=True, exist_ok=True)
    page.evaluate("window.scrollTo(0,0)")
    page.screenshot(path=str(folder / (name + ".png")), animations="disabled")


def fits(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width


def button(page, title):
    return page.get_by_role("button", name=title, exact=True)


def apply_product(card):
    button(card, "Примерить").click()
    button(card, "Применить к смете").click()


def test_simple_start_uses_selected_room_name(studio):
    page, _ = studio
    expect(page.locator("#dimensions .data")).to_be_hidden()
    expect(page.locator("#files")).to_be_hidden()
    button(page, "Попробовать пример").click()
    expect(page.locator("[name=rub]")).to_be_visible()
    page.locator("[name=name]").fill("")
    page.locator("[name=kind]").select_option("bedroom")
    button(page, "Начать расчёт").click()
    expect(page.locator("#name")).to_have_text("Спальня")
    page.locator("#new").click()
    page.locator("#example").click()
    page.locator("[name=name]").fill("")
    page.locator("[name=kind]").select_option("bedroom")
    button(page, "Начать расчёт").click()
    expect(page.locator("#name")).to_have_text("Спальня 2")
    expect(page.locator("#nav")).to_contain_text("Спальня 2")
    page.locator("#new").click()
    expect(page.locator("#dimensions .data")).to_be_hidden()


def example(page, name="Гостиная"):
    page.locator("#example").click()
    expect(page.locator("[name=rub]")).to_have_value("73000")
    page.locator("[name=name]").fill(name)
    page.locator("#create button.primary").click()
    expect(page.locator("#name")).to_have_text(name)
    expect(button(page, "Подтвердить требования")).to_be_visible(timeout=12000)


def test_budget_proposal_retains_oak_and_requires_confirmation(studio):
    page, _ = studio
    page.locator("#example").click()
    page.locator("[name=rub]").fill("65000")
    page.locator("#create button.primary").click()
    confirm = button(page, "Подтвердить требования")
    expect(confirm).to_be_visible(timeout=12000)
    button(page, "Товары").click()
    button(page, "Пол").click()
    apply_product(page.locator("#shop article").filter(has_text="Дуб Натур"))
    expect(page.locator("#shop")).to_contain_text("Дуб Натур × 12")
    confirm.click()
    button(page, "Рассчитать две концепции").click()
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    flow = page.locator("#flow")
    offer = flow.get_by_role("button", name=re.compile("Предложить лимит ремонта"))
    expect(offer.first).to_be_visible(timeout=20000)
    expect(offer.first).to_contain_text(re.compile(r"112\s*283,60"))
    expect(flow).to_contain_text("Останутся в смете · Ламинат Дуб Натур")
    offer.first.click()
    expect(confirm).to_be_visible()
    expect(flow).to_contain_text(re.compile(r"112\s*283,60"))
    confirm.click()
    button(page, "Пересчитать согласованный вариант").click()
    expect(page.locator("#results .rr-balance")).to_contain_text("Остаток на ремонт 0 ₽", timeout=20000)
    expect(page.locator("#amount strong")).to_have_text(re.compile(r"112\s*283,60\s*₽"))
    expect(page.locator("#shop")).to_contain_text("Дуб Натур × 12")


def test_compare_room_baskets_without_changing_estimate_or_history(studio):
    page, _ = studio
    example(page)
    button(page, "Подтвердить требования").click()
    button(page, "Рассчитать две концепции").click()
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    start = button(page.locator("#amount"), "Сравнить корзины")
    expect(start).to_be_visible(timeout=15000)
    original = page.locator("#amount strong").inner_text()
    history = page.locator("#history button").count()
    start.click()
    panel = page.locator(".rr-picker")
    expect(panel.locator("article:visible")).to_have_count(3)
    prep = panel.locator("article").filter(has_text="Комплект подготовки")
    expect(prep.first).to_contain_text("+220 ₽")
    expect(prep.nth(1)).to_be_hidden()
    expect(panel.locator("article:visible").filter(has_text="Комплект подготовки")).to_have_count(1)
    expect(panel.locator("article:visible").filter(has_text="Ламинат")).to_have_count(1)
    sections = page.locator("#results .rr-report > details > summary").all_text_contents()
    estimate = next(index for index, title in enumerate(sections) if title.startswith("Смета ·"))
    assert estimate < sections.index("Сравнить корзины")
    expect(panel).to_contain_text("В карточках показаны только заменяемые товары")
    expect(panel).to_contain_text("Сумма за весь ремонт")
    expect(panel.locator("article").first).to_contain_text("В срок · в бюджете")
    expect(panel.locator("article").first).to_contain_text("Окончание")
    button(panel, "Меняется один товар").click()
    expect(button(panel, "Меняется один товар")).to_have_attribute("aria-pressed", "true")
    button(panel, "Посмотреть вариант 1").click()
    expect(panel.locator(".rr-basket-preview")).to_contain_text("Предварительная смета")
    expect(panel.locator(".rr-basket-preview")).to_contain_text("Магазин")
    fits(page, 320)
    button(panel, "Закрыть просмотр").click()
    expect(panel.locator(".rr-basket-preview")).to_be_empty()
    button(panel, "Меняется один товар").click()
    expect(panel.locator("article:visible")).to_have_count(3)
    expect(panel.locator("summary").filter(has_text="Другие предложения")).to_be_visible()
    page.reload()
    expect(page.locator("#amount strong")).to_have_text(original)
    expect(page.locator("#history button")).to_have_count(history)
    expect(panel.locator("article")).to_have_count(0)


def test_save_material_in_studio_updates_price_and_keeps_the_look(studio):
    page, _ = studio
    example(page)
    button(page, "Подтвердить требования").click()
    button(page, "Рассчитать две концепции").click()
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    start = button(page.locator("#amount"), "Сравнить корзины")
    expect(start).to_be_visible(timeout=15000)
    button(page, "Товары").click()
    paper = page.locator("#shop article").filter(has_text="Victoria Stenova Green")
    apply_product(paper)
    expect(button(paper, "Убрать из покупок")).to_be_visible()
    history = page.locator("#history button").count()
    fits(page, 320)
    start.click()
    panel = page.locator(".rr-picker")
    button(panel, "Посмотреть вариант 1").click()
    expect(panel).to_contain_text("Экономия 440")
    with page.expect_response("**/baskets") as response:
        button(panel, "Сохранить новую смету").click()
    assert response.value.status == 202
    status = page.locator("#basket-status")
    expect(status).to_contain_text("Новая смета сохранена", timeout=20000)
    expect(page.locator("#amount strong")).to_have_text(re.compile(r"80\s*750,73\s*₽"))
    fits(page, 320)
    page.reload()
    expect(status).to_contain_text("Новая смета сохранена")
    expect(page.locator("#history button")).to_have_count(history)
    expect(page.locator("#shop")).to_contain_text("Victoria Stenova Green")


def test_edit_choice_before_accepting_over_budget_plan(studio):
    page, _ = studio
    page.locator("#example").click()
    page.locator("[name=rub]").fill("65000")
    page.locator("#create button.primary").click()
    button(page, "Подтвердить требования").click()
    button(page, "Рассчитать две концепции").click()
    expect(page.locator("#flow .room-line .warn")).to_have_count(2, timeout=20000)
    button(page, "Изменить требования").click()
    expect(page.locator("#mode")).to_have_value("edit")
    expect(page.locator("#message")).to_be_focused()
    page.locator("#message").fill("Бюджет теперь 80 000 рублей")
    with page.expect_response(lambda r: r.request.method == "POST" and "/rooms/" in r.url) as reply:
        page.locator("#send").click()
    assert reply.value.ok
    assert reply.value.request.post_data_json["action"] == "edit"
    expect(button(page, "Подтвердить требования")).to_be_visible(timeout=12000)
    expect(page.locator("#flow")).to_contain_text(re.compile(r"80\s*000,00"))
    expect(button(page, "Выбрать вариант")).to_have_count(0)


def test_studio_room_to_purchase_restore_and_reload(studio):
    page, images = studio
    example(page)
    summary = page.locator("#flow > .line")
    for value in ("Москва", "3 м²", "Подготовлено", "09:00 мск", "8 ч/день"):
        expect(summary.filter(has_text=value)).to_be_visible()
    expect(page.locator("#flow")).to_contain_text("15.02.2027")
    expect(page.locator("#flow details")).not_to_have_attribute("open", "")
    expect(page.locator("#mode")).to_have_value("edit")
    expect(page.locator("#mode option[value=style]")).to_have_count(0)
    expect(page.locator("#stage canvas")).to_be_visible()
    button(page, "Повернуть влево").click()
    button(page, "Исходный ракурс").click()
    button(page, "Подтвердить требования").click()
    button(page, "Рассчитать две концепции").click()
    expect(page.locator("#state")).to_have_text("Выберите вариант", timeout=15000)
    expect(page.locator("#flow .room-line")).to_have_count(2)
    expect(button(page, "Выбрать вариант")).to_have_count(2)
    expect(page.locator("#chat")).to_be_hidden()
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    expect(page.locator("#results")).to_contain_text("С резервом", timeout=20000)
    expect(page.locator("#results .pill:not(.wait)")).to_have_count(8)
    expect(page.locator("#results")).to_contain_text("Остаток")
    expect(page.locator("#chat")).to_be_visible()
    expect(page.locator("#flow .room-line")).to_be_hidden()
    page.get_by_text("Сменить вариант", exact=True).click()
    expect(page.locator("#flow .room-line")).to_contain_text("Диагональная")
    expect(page.locator("#amount strong")).to_have_text(re.compile(r"71\s*830(?:,00)?\s*₽"))
    lines = page.locator("#results .rr-item")
    expect(lines).to_have_count(7)
    expect(lines.first).not_to_have_attribute("open", "")
    expect(lines.first).to_contain_text("Комплект подготовки · 1 уп.")
    expect(page.locator("#results .rr-group-label")).to_have_text(
        ["Материалы", "Работы", "Доставка и резерв"]
    )
    expect(page.locator("#results")).to_contain_text("Подготовка · 8 ч")
    lines.first.locator("summary").click()
    expect(lines.first.get_by_text("Исходная учебная закупка.")).to_be_visible()
    expect(page.locator("#results")).to_contain_text("Контроль")
    expect(page.locator("#results")).to_contain_text("График")
    check = page.locator("#results summary").filter(has_text="Проверка сметы и графика")
    expect(page.locator("#results")).to_contain_text("Расчётные проверки пройдены. Есть уточнения перед закупкой")
    check.click()
    expect(page.get_by_text("В каталоге не подтверждены оттенки", exact=False).first).to_be_visible()
    check.click()
    assert not images.calls
    page.locator("#message").fill("Сделай стену зелёной, оставь пол")
    page.locator("#send").click()
    expect(page.locator("#visual")).to_contain_text("Шалфейная стена")
    expect(page.locator("#history button")).to_have_count(3)
    capture(page, "studio-plan")
    button(page, "Создать фото · платный вызов Gemini").click()
    expect(page.locator("#stage img")).to_be_visible(timeout=12000)
    page.wait_for_function('document.querySelector("#stage img")?.naturalWidth > 0')
    assert len(images.calls) == len(images.calls[0]) == 1
    button(page, "3D").click()
    expect(page.locator("#stage canvas")).to_be_visible()
    button(page, "Товары").click()
    button(page, "Пол").click()
    product = page.locator("#shop article").filter(has_text="Дуб Натур")
    current_price = page.locator("#amount strong").inner_text()
    current_verdict = page.locator("#state").inner_text()
    history_count = page.locator("#history button").count()
    button(product, "Примерить").click()
    preview = product.get_by_role("region", name="Предпросмотр сметы")
    expect(preview).to_contain_text(re.compile(r"112\s*283,6(?:0)?\s*₽"))
    expect(preview).to_contain_text(re.compile(r"\+40\s*453,6(?:0)?\s*₽"))
    expect(preview).to_contain_text("Наличие не подтверждено")
    expect(preview).to_contain_text("Бюджет ремонта будет превышен")
    expect(page.locator("#state")).to_have_text(current_verdict)
    fits(page, 320)
    button(preview, "Закрыть просмотр").click()
    expect(preview).to_have_count(0)
    expect(page.locator("#amount strong")).to_have_text(current_price)
    expect(page.locator("#history button")).to_have_count(history_count)
    expect(page.locator("#shop")).not_to_contain_text("Дуб Натур × 12")
    apply_product(product)
    expect(page.locator("#shop")).to_contain_text("Дуб Натур × 12")
    expect(page.locator("#amount strong")).to_have_text(re.compile(r"112\s*283,6(?:0)?\s*₽"))
    expect(page.locator("#state")).to_have_text("Нужно пересмотреть бюджет")
    expect(button(product, "Убрать из покупок")).to_be_visible()
    button(page, "Обои").click()
    apply_product(page.locator("#shop article").filter(has_text="Stenova"))
    expect(page.locator("#visual")).to_contain_text("Обои")
    expect(page.locator("#shop")).to_contain_text("Stenova Green × 2")
    expect(page.locator("#amount strong")).to_have_count(1)
    expect(page.locator("#results")).to_contain_text("Kleo Extra")
    expect(page.locator("#results")).to_contain_text("Сравнение")
    page.locator("#shop").screenshot(path=str(ROOT / ".scratch/studio-browser/studio-shopping.png"))
    page.locator("#results").screenshot(
        path=str(ROOT / ".scratch/studio-browser/studio-results.png")
    )
    expect(page.locator("#flow")).to_contain_text("Для обоев")
    expect(page.locator("#shop")).to_contain_text("Оформление комнаты сохранится")
    paper = page.locator("#shop article").filter(has_text="Stenova")
    expect(page.locator("#history button:disabled")).to_contain_text("Обои · Прямая укладка")
    button(paper, "Убрать из покупок").click()
    expect(button(paper, "Примерить")).to_be_visible()
    removal = page.locator("#shop").get_by_role("status")
    expect(removal).to_contain_text("В оформлении остались обои на одной стене")
    expect(removal).to_contain_text("ценой, шириной, длиной и раппортом")
    expect(page.locator("#history button:disabled")).to_contain_text("Без «Victoria Stenova Green»")
    expect(page.locator("#shop")).not_to_contain_text("Stenova Green ×")
    expect(page.locator("#visual")).to_contain_text("Обои")
    expect(page.locator("#amount strong")).to_have_count(0)
    expect(page.locator("#results")).to_contain_text("Выберите рулон")
    expect(page.locator("#results")).to_contain_text("Сравнение")
    button(page, "Иллюстрация").click()
    expect(page.locator("#visual")).to_contain_text("предыдущей версии")
    history = page.locator("#history button")
    labels = history.all_text_contents()
    green = history.filter(has_text="Сделай стену зелёной")
    green.click()
    expect(green).to_be_disabled()
    expect(history).to_have_text(labels)
    expect(page.locator("#amount strong")).to_have_text(re.compile(r"71\s*830(?:,00)?\s*₽"))
    expect(page.locator("#shop")).not_to_contain_text("Выбрано на")
    expect(button(page, "Открыть готовую иллюстрацию")).to_be_visible()
    assert len(images.calls) == 1
    page.reload()
    expect(page.locator("#visual")).to_contain_text("Шалфейная стена")
    expect(green).to_be_disabled()
    expect(history).to_have_text(labels)
    history.first.click()
    expect(history.first).to_be_disabled()
    green.click()
    expect(green).to_be_disabled()
    expect(history).to_have_text(labels)
    expect(button(page, "Скачать сводку JSON")).to_be_hidden()
    page.get_by_text("Технические подробности", exact=True).click()
    with page.expect_download() as downloaded:
        button(page, "Скачать сводку JSON").click()
    data = json.loads(downloaded.value.path().read_text())
    assert data["total_minor"] == 7_183_000
    assert data["shopping"]["items"] == []
    assert data["scene"]["wall"] == "#8e9a73"
    for width in (320, 768, 390):
        fits(page, width)
    capture(page, "studio-plan-mobile")
    page.locator("#new").click()
    example(page, "Вторая комната")
    button(page, "Вся квартира").click()
    expect(page.locator("#flat")).to_contain_text("Вторая комната")
    flat = page.locator("#flat")
    expect(flat.locator(".rr-hero")).to_contain_text("Рассчитано комнат · 1 из 2")
    expect(flat.locator(".rr-price")).to_have_text(re.compile(r"71\s*830(?:,00)?\s*₽"))
    expect(flat.locator(".room-line")).to_have_count(2)
    assert "Уточняется" not in flat.inner_text()
    expect(flat.get_by_text("Предварительная закупка", exact=False)).to_be_visible()
    expect(flat.locator(".rr-task").first).to_be_hidden()
    button(flat, "Рассчитать · Вторая комната").click()
    expect(button(page, "Подтвердить требования")).to_be_visible()
    button(page, "Вся квартира").click()
    button(page.locator("#flat"), "Гостиная").click()
    expect(page.locator("#visual")).to_contain_text("Шалфейная стена")
    expect(page.locator("#alert")).to_be_hidden()


def test_exports_match_current_api_quote_and_incomplete_selection(studio):
    import csv
    import io
    from decimal import Decimal

    page, _ = studio
    example(page, "=1+2 <b>Зал</b>")
    button(page, "Подтвердить требования").click()
    button(page, "Рассчитать две концепции").click()
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    expect(page.locator("#results")).to_contain_text("С резервом", timeout=20000)
    button(page, "Товары").click()
    button(page, "Пол").click()
    apply_product(page.locator("#shop article").filter(has_text="Дуб Натур"))
    expect(page.locator("#shop")).to_contain_text("Дуб Натур × 12")
    button(page, "Обои").click()
    card = page.locator("#shop article").filter(has_text="Stenova")

    page.evaluate("""Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: async text => { window.copied = text } }
    })""")

    def download(label):
        with page.expect_download() as downloaded:
            button(page, label).click()
        return downloaded.value.path().read_text(encoding="utf-8-sig")

    def rubles(minor):
        return "Уточняется" if minor is None else format(Decimal(minor) / 100, ".2f").replace(".", ",")

    for partial in (False, True):
        with page.expect_response(lambda r: "/api/rooms/" in r.url and r.request.method == "POST") as response:
            if partial:
                button(card, "Убрать из покупок").click()
            else:
                apply_product(card)
        api = response.value.json()
        quote = api["quote"]
        assert (quote["total_minor"] is None) == partial
        results = page.locator("#results")
        expect(results.locator(".pill").first).to_be_hidden()
        base = f"Базовая смета под окраску · №{api['plan']['revision']}"
        expect(results.get_by_text(base, exact=True)).to_be_visible()
        results.get_by_text("Экспорт", exact=True).click()
        button(results, "Скопировать сводку").click()
        copied = page.evaluate("window.copied")
        assert api["studio_conclusion"]["title"] in copied
        assert ("Известная часть" in copied) == partial
        assert ("Сверх бюджета на ремонт" in copied) != partial
        assert "Ремонт с резервом ·" not in copied
        if not partial:
            assert results.locator(".rr-balance").inner_text() in copied
        assert "Сравнить корзины" not in copied and "История" not in copied
        results.get_by_text("Технические подробности", exact=True).click()
        data = json.loads(download("Скачать сводку JSON"))
        assert data["version"] == api["version"] and data["quote"] == quote
        rows = list(csv.reader(io.StringIO(download("Скачать CSV")), delimiter=";"))
        label = f"Смета №{api['plan']['revision']} · версия комнаты {api['version']}"
        expect(page.locator("#results .rr-eyebrow")).to_have_text(api["name"])
        history = page.locator("#results .rr-compare details")
        expect(history.locator("summary")).to_have_text("История изменений комнаты")
        expect(results.locator(".rr-hero")).to_contain_text(label)
        assert not history.evaluate("node => node.open")
        assert rows[1][1].startswith("'=1+2") and rows[1][5] == label
        assert all(len(row) == 10 for row in rows)
        printed = page.context.browser.new_page()
        printed.set_content(download("HTML для печати"))
        expect(printed.locator("h1 b")).to_have_count(0)
        expect(printed.locator("h1")).to_contain_text(label)
        table = printed.locator("table").first.locator("tbody tr").evaluate_all(
            "rows => rows.map(row => Array.from(row.cells, cell => cell.textContent))"
        )
        printed.close()
        for i, line in enumerate(quote["lines"]):
            quantity = str(line["quantity"]) if line["quantity"] is not None else "—"
            assert rows[i+2][1:5] == [line["name"], quantity, line["unit"], rubles(line["amount_minor"])]
            assert table[i][1:4] == [line["name"], quantity + " " + line["unit"], rubles(line["amount_minor"])]
        for report, column in [(rows, 4), (table, 3)]:
            total = next(row[column] for row in report if row[1] == "Ремонт с резервом")
            assert total == rubles(quote["total_minor"])


def test_studio_mobile_creation_and_safe_text(studio):
    page, images = studio
    expect(page.locator("#welcome")).to_be_visible()
    capture(page, "studio-start")
    for width in (320, 768, 390):
        fits(page, width)
    capture(page, "studio-start-mobile")
    example(page, "<img src=x onerror=alert(1)>")
    assert not page.locator("#name img,#nav img").count()
    expect(page.locator("#stage canvas")).to_be_visible()
    button(page, "Приблизить").click()
    for width in (390, 320):
        fits(page, width)
    expect(page.locator("#tabs button")).to_have_text(["3D", "Иллюстрация"])
    button(page, "Иллюстрация").click()
    expect(page.locator("#stage")).to_contain_text("ракурс")
    assert page.locator("#stage").bounding_box()["height"] < 160
    button(page, "Товары").click()
    expect(page.locator("#shop")).to_be_focused()
    expect(button(page, "Иллюстрация")).to_have_attribute("aria-pressed", "true")
    assert not images.calls


def test_missing_geometry_does_not_expose_other_rooms_history(studio):
    page, _ = studio
    example(page)
    button(page, "Подтвердить требования").click()
    expect(page.locator("#mode")).to_have_value("style")
    page.locator("#message").fill("Сделай стену зелёной, оставь пол")
    page.locator("#send").click()
    expect(page.locator("#visual")).to_contain_text("Шалфейная стена")
    page.locator("#new").click()
    page.locator("#example").click()
    page.locator("[name=name]").fill("Вторая")
    page.locator('[name="room.height_m"]').fill("")
    page.locator("#create button.primary").click()
    expect(page.locator("#name")).to_have_text("Вторая")
    expect(page.locator("#stage")).to_contain_text("Уточните")
    expect(page.locator("#history")).not_to_contain_text("Сделай стену зелёной")


@pytest.mark.parametrize("surface", ["", "unknown"])
def test_surface_is_submitted_only_when_selected(studio, surface):
    page, _ = studio
    page.locator('[name="brief"]').fill("Основание подготовлено")
    if surface:
        page.locator("#dimensions summary").click()
        page.locator('[name="room.surface_condition"]').select_option(surface)
    with page.expect_request(lambda r: r.url.endswith("/rooms") and r.method == "POST") as req:
        page.locator("#create button.primary").click()
    fields = req.value.post_data_json["brief"]["fields"]
    assert fields.get("room.surface_condition") == (surface or None)


def test_style_draft_is_separate_from_brief_through_concept_selection(studio):
    page, _ = studio
    example(page)
    button(page, "Подтвердить требования").click()
    start = button(page, "Рассчитать две концепции")
    expect(start).to_be_visible()
    message = page.locator("#message")
    mode = page.locator("#mode")
    text = "Сделай стену зелёной, оставь пол"
    message.fill(text)
    start.click()
    button(page, "Изменить требования").click()
    expect(mode).to_have_value("edit")
    expect(message).to_have_value("")
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    expect(page.locator("#results")).to_contain_text("С резервом", timeout=20000)
    expect(mode).to_have_value("style")
    expect(message).to_have_value(text)
    mode.select_option("edit")
    message.fill("Бюджет 82 000 рублей")
    mode.select_option("style")
    expect(message).to_have_value(text)
    with page.expect_request(lambda r: r.method == "POST" and "/rooms/" in r.url) as sent:
        page.locator("#send").click()
    assert sent.value.post_data_json["action"] == "style"
    expect(page.locator("#visual")).to_contain_text("Шалфейная стена")
    expect(message).to_have_value("")
    mode.select_option("edit")
    expect(message).to_have_value("Бюджет 82 000 рублей")


def test_background_render_preserves_draft_mode(studio):
    page, images = studio
    images.pause = True
    example(page)
    button(page, "Создать фото · платный вызов Gemini").click()
    expect(page.locator("#visual")).to_contain_text("готовит")
    page.locator("#mode").select_option("edit")
    page.locator("#message").fill("Бюджет 82 000 рублей")
    images.pause = False
    expect(page.locator("#stage img")).to_be_visible(timeout=12000)
    expect(page.locator("#mode")).to_have_value("edit")
    expect(page.locator("#message")).to_have_value("Бюджет 82 000 рублей")


def test_history_keeps_equal_price_replacements(studio):
    page, _ = studio
    example(page)
    button(page, "Подтвердить требования").click()
    button(page, "Рассчитать две концепции").click()
    page.locator("#flow .room-line").filter(has_text="Прямая").locator("button").click()
    expect(page.locator("#results")).to_contain_text("С резервом", timeout=20000)
    button(page, "Товары").click()
    button(page, "Пол").click()
    for oak in ("Дуб Натур", "Дуб Кашемир", "Дуб Смоук"):
        apply_product(page.locator("#shop article").filter(has_text=oak))
        expect(page.locator("#shop")).to_contain_text(oak + " ×")
    history = page.locator("#results .rr-compare details")
    history.locator("summary").click()
    expect(history).to_contain_text("Дуб Натур → Ламинат Дуб Кашемир")
    expect(history).to_contain_text("Самая ранняя показанная версия")
    expect(history).not_to_contain_text("Начало истории")


def test_history_distinguishes_the_same_paint_on_different_floors(studio):
    page, _ = studio
    example(page)
    button(page, "Товары").click()
    shop = page.locator("#shop article")
    paint = shop.filter(has_text="Finncolor Oasis")
    for floor in ("Дуб Натур", "Дуб Смоук"):
        product = shop.filter(has_text=floor)
        apply_product(product)
        expect(button(product, "Убрать из покупок")).to_be_visible()
        apply_product(paint)
        expect(button(paint, "Убрать из покупок")).to_be_visible()
        if floor == "Дуб Натур":
            button(paint, "Убрать из покупок").click()
            expect(button(paint, "Примерить")).to_be_visible()
    versions = page.locator("#history button").filter(has_text="Finncolor Oasis")
    expect(versions).to_have_count(2)
    expect(versions.first).to_contain_text("Дуб Смоук")
    expect(versions.last).to_contain_text("Дуб Натур")
    fits(page, 320)
    assert versions.last.locator("span").evaluate("el => el.scrollWidth <= el.clientWidth")
    versions.last.click()
    expect(versions.last).to_be_disabled()
    expect(button(shop.filter(has_text="Дуб Натур"), "Убрать из покупок")).to_be_visible()
    page.reload()
    expect(versions.last).to_be_disabled()
    expect(versions).to_have_count(2)
