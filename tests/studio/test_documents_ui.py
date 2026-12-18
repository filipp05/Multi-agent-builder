"""Offline Studio document import and print/export through the actual browser and API."""

import csv
from io import BytesIO, StringIO
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.main import create_app


def pdf(name, *lines):
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): writer._add_object(font)}
            )
        }
    )
    stream = DecodedStreamObject()
    data = ["BT /F1 14 Tf 40 350 Td", *[f"({s}) Tj 0 -18 Td" for s in lines], "ET"]
    stream.set_data(" ".join(data).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return {"name": name, "mimeType": "application/pdf", "buffer": output.getvalue()}


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    app = create_app(data_dir=tmp_path, model=object(), images=object())
    with TestClient(app) as client, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        failures = []
        page.on("pageerror", lambda error: failures.append(str(error)))

        def route(r):
            req = r.request
            url = urlsplit(req.url)
            assert url.hostname == "localhost"
            res = client.request(
                req.method,
                url.path,
                content=req.post_data_buffer,
                headers={"content-type": req.headers.get("content-type", "")},
            )
            r.fulfill(
                status=res.status_code, body=res.content, headers=dict(res.headers)
            )

        page.route("**/*", route)
        page.goto("http://localhost/studio")
        page.locator("#import summary").first.click()
        yield page
        browser.close()
        assert failures == []


def test_measure_conflict_and_existing_value_need_consent(page):
    length = page.locator('[name="room.length_m"]')
    height = page.locator('[name="room.height_m"]')
    width = page.locator('[name="room.width_m"]')
    page.locator("#dimensions summary").click()
    width.fill("3")
    page.locator("#measures").fill(
        "Длина 425 см <img src=bad>\nШирина 4 м\nВысота 2,7 м\nВысота 2,9 м"
    )
    page.locator("#extract").click()
    results = page.locator("#extracted")
    expect(results).to_contain_text("разные значения")
    expect(results).to_contain_text("Проёмы · не найдено")
    expect(length).to_have_value("")
    expect(height).to_have_value("")
    results.locator("summary").first.click()
    expect(results).to_contain_text("Стр. 1, строка 1")
    assert results.locator("img").count() == 0
    expect(page.get_by_label("Перенести · Высота")).to_have_value("")
    expect(page.get_by_label("Перенести · Ширина")).to_have_value("")
    page.get_by_label("Перенести · Высота").select_option("2.9")
    page.get_by_role("button", name="Перенести выбранные размеры").click()
    expect(length).to_have_value("4.25")
    expect(height).to_have_value("2.9")
    expect(width).to_have_value("3")
    expect(page.locator('[name="room.openings_m2"]')).to_have_value("")
    assert page.evaluate(
        '!JSON.stringify(Object.fromEntries(new FormData(document.getElementById("create")))).includes("425 см")'
    )
    page.locator("#measures").fill("Длина 4 м")
    expect(results).to_be_empty()


def test_example_keeps_import_until_confirmed(page):
    page.locator("#measures").fill("Длина 425 см\nШирина 3 м")
    page.locator("#extract").click()
    page.get_by_text("Перенести выбранные размеры").click()
    length = page.locator('[name="room.length_m"]')
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#example").click()
    expect(length).to_have_value("4.25")
    expect(page.locator("#extracted")).not_to_be_empty()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#example").click()
    expect(length).to_have_value("5")
    expect(page.locator("#extracted")).to_be_empty()
    expect(page.locator("#measures")).to_have_value("")


def test_one_pdf_explains_how_to_compare_quotes(page):
    page.locator("#files").set_input_files(pdf("Quote.pdf", "Painting 1234 RUB", "Total 1234 RUB"))
    page.locator("#extract").click()
    expect(page.locator("#extracted")).to_contain_text("Чтобы сравнить сметы")


def test_pdf_comparison_and_ambiguous_prices_remain_separate(page):
    page.locator("#files").set_input_files(
        [
            pdf(
                "One.pdf",
                "Painting 1234 RUB",
                "Delivery and preparation 450 RUB",
                "Total 1684 RUB",
            ),
            pdf("Two.pdf", "Painting 930 RUB", "Painting 230 RUB"),
        ]
    )
    page.locator("#extract").click()
    results = page.locator("#extracted")
    expect(results).to_contain_text("Сравнение смет")
    group = results.locator("details").filter(
        has=page.get_by_text("Окраска", exact=True)
    )
    group.locator("summary").first.click()
    expect(group).to_contain_text("One.pdf")
    expect(group).to_contain_text("930,00")
    expect(group).to_contain_text("230,00")
    expect(group).to_contain_text("Несколько строк")
    results.get_by_text("Без категории", exact=False).first.click()
    expect(results).to_contain_text("Delivery and preparation 450 RUB")
    expect(results).to_contain_text("Итого по документу")
    expect(results).to_contain_text("Не указано")
    expect(page.locator('[name="rub"]')).to_have_value("")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_invalid_document_and_mixed_inputs_are_rejected(page):
    page.locator("#files").set_input_files(
        {"name": "bad.pdf", "mimeType": "application/pdf", "buffer": b"bad"}
    )
    page.locator("#extract").click()
    expect(page.locator("#extracted")).to_contain_text("Нужен PDF")
    page.locator("#measures").fill("Длина 5 м")
    page.locator("#extract").click()
    expect(page.locator("#extracted")).to_contain_text("Оставьте один источник")
    page.locator("#measures").fill("")
    page.locator("#files").set_input_files(pdf("Measures.pdf", "Length 450 cm"))
    page.locator("#extract").click()
    expect(page.get_by_label("Перенести · Длина")).to_have_value("4.5")
    page.locator("#dimensions summary").click()
    page.locator('[name="room.length_m"]').fill("3")
    page.get_by_text("Перенести выбранные размеры").click()
    expect(page.locator("#extracted")).to_contain_text("Форма изменилась")
    expect(page.locator('[name="room.length_m"]')).to_have_value("3")
    page.get_by_role("button", name="Очистить документы").click()
    expect(page.locator("#extracted")).to_be_empty()
    expect(page.locator("#files")).to_have_value("")
    expect(page.locator('[name="room.length_m"]')).to_have_value("3")


def test_csv_print_escape_and_include_schedule(page):
    room = {
        "name": "=1+1",
        "version": 4,
        "budget_minor": 10000,
        "quote": {
            "partial": True,
            "total_minor": None,
            "warnings": ["<img src=bad>"],
            "lines": [
                {
                    "name": 'Краска; "Белая"',
                    "kind": "material",
                    "amount_minor": 12345,
                    "quantity": 2,
                    "unit": "л",
                    "source": "Поставщик",
                    "sku": " +4",
                    "checked_on": "2026-12-16",
                    "note": "</td><script>window.bad=1</script>",
                }
            ],
        },
        "schedule_view": {
            "provisional": True,
            "items": [
                {
                    "title": "Окраска",
                    "labor_minutes": 480,
                    "start_at": "2026-10-28T09:00:00+03:00",
                    "finish_at": "2026-10-28T17:00:00+03:00",
                    "wait_minutes": 960,
                }
            ],
        },
        "studio_audit": {"findings": [{"message": "Нарушена пауза после оклейки."}]},
        "studio_conclusion": {
            "title": "Найдены блокирующие ошибки",
            "details": ["Исправьте ошибки и повторите проверку."],
        },
        "chat": "hidden-text",
    }
    page.evaluate(
        'room=>StudioDocs.actions(document.getElementById("extracted"),room)', room
    )

    def export(label):
        with page.expect_download() as downloaded:
            page.get_by_role("button", name=label).click()
        return downloaded.value.path().read_text(encoding="utf-8-sig")

    csv_text = export("Скачать CSV")
    rows = list(csv.reader(StringIO(csv_text), delimiter=";"))
    assert all(len(r) == 10 for r in rows)
    assert rows[1][1] == "'=1+1" and rows[2][8] == "' +4"
    assert rows[2][1] == 'Краска; "Белая"' and rows[2][4] == "123,45"
    html = export("HTML для печати")
    assert "<img" not in html and "<script" not in html
    assert "Content-Security-Policy" in html and "График работ" in html
    preview = page.context.browser.new_page()
    preview.set_content(html)
    preview.emulate_media(media="print")
    assert rows[1][5] == "Версия комнаты 4"
    expect(preview.locator("h1")).to_contain_text("Версия комнаты 4")
    expect(preview.locator("table")).to_have_count(2)
    assert preview.evaluate("typeof window.bad === 'undefined'")
    preview.close()
    for report in [html, csv_text]:
        assert "Нарушена пауза после оклейки." in report
        assert "Найдены блокирующие ошибки" in report
        assert "Исправьте ошибки и повторите проверку." in report
        assert "Резерв начисляется на ремонт с доставкой." in report
        assert "Окраска" in report and "2026-10-28" in report and "Поставщик" in report
        assert "Уточняется" in report and "hidden-text" not in report
