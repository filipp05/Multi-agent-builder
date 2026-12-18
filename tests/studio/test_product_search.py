import pytest

from app.studio.catalog import product_list
from app.studio.product_search import search_products


def test_snapshot_is_returned_intact_and_independent():
    result = search_products()
    assert result["products"] == product_list()
    assert "единицу" in result["note"] and "наличие" in result["note"]
    sofa = search_products(query="Арклоу")["products"][0]
    sofa["dimensions_cm"].clear()
    assert search_products(query="Арклоу")["products"][0]["dimensions_cm"] == [
        177,
        86,
        72,
    ]


@pytest.mark.parametrize("item", product_list(), ids=lambda p: p["id"])
def test_card_lookup_returns_original_fields(item):
    for filters in (
        {"url": item["url"]},
        {"query": item["sku"]},
        {"query": item["id"]},
    ):
        result = search_products(**filters)
        assert result["products"] == [item]
        assert "question" not in result


@pytest.mark.parametrize(
    "query,expected",
    [
        ("  P-1002 ", "oak-natural"),
        ("Артикул № р1001", "oak-cashmere"),
        ("а 1015", "oak-smoke"),
        ("A1015", "oak-smoke"),
        ("2154‑61", "paper-assorti"),
        ("Обои зелёные", "paper-leaves"),
        ("белая КРАСКА oasis", "paint-oasis"),
        ("Петрович Harmony", "paint-harmony"),
        (" БЕЖЕВЫЙ  букле, Пайпел!", "sofa-pipel"),
        ("дуб Alpine Floor смоук", "oak-smoke"),
    ],
)
def test_exact_keywords(query, expected):
    assert [p["id"] for p in search_products(query=query)["products"]] == [expected]


def test_options_keep_ambiguity_and_respect_per_unit_limit():
    result = search_products(query="бежевый букле", category="ДИВАНЫ")
    assert len(result["products"]) == 2 and result["question"]
    assert (
        search_products(category="sofa", max_price_minor=6499000)["products"]
        == result["products"][:1]
    )
    assert not search_products(category="sofa", max_price_minor=6498999)["products"]
    assert not search_products(max_price_minor=0)["products"]


@pytest.mark.parametrize("budget", [False, True, 12.5, "1500", -1])
def test_bad_budgets(budget):
    with pytest.raises(ValueError):
        search_products(max_price_minor=budget)


SOFA = next(p for p in product_list() if p["id"] == "sofa-pipel")
URL = (
    SOFA["url"].replace("shop.divan.ru", "WWW.DIVAN.RU")
    + "/?utm_source=chat&yclid=1#reviews"
)


def test_canonical_card_and_conflicting_filters():
    assert search_products(url=URL)["products"] == [SOFA]
    assert search_products(url=URL.removeprefix("https://"))["products"] == [SOFA]
    assert search_products(query=URL)["products"] == [SOFA]
    for filters in (
        {"query": "Арклоу"},
        {"category": "paint"},
        {"max_price_minor": 6500000},
    ):
        result = search_products(url=URL, **filters)
        assert not result["products"] and result["question"]


@pytest.mark.parametrize(
    "url",
    [
        URL.replace("WWW.DIVAN.RU", "www.divan.ru.example.org"),
        URL.replace("WWW.DIVAN.RU", "evil.example@www.divan.ru"),
        URL.replace("WWW.DIVAN.RU", "www.divan.ru@evil.example"),
        URL.replace("WWW.DIVAN.RU", "other.divan.ru"),
        URL.replace("WWW.DIVAN.RU", "www.di\nvan.ru"),
        URL.replace("https:", "file:"),
        URL.replace("#reviews", "#variant=107937"),
        URL.replace("103155", "107937"),
        URL.replace("utm_source=chat", "variant=107937"),
        "https://[",
        "https://www.divan.ru/products/103155",
    ],
)
def test_unknown_link_never_falls_back_to_matching_name_or_sku(url):
    result = search_products(url=url, query=SOFA["sku"])
    assert result["products"] == []
    assert "фото" in result["question"] and "название" in result["question"]


@pytest.mark.parametrize(
    "query",
    [
        "красный Арклоу",
        "10793",
        "177",
        "Арт. 32",
        "Артикул 177 см",
        "№ 9",
        "...",
        "шкаф",
        "Диван 107937 103155",
    ],
)
def test_no_guess(query):
    result = search_products(query=query)
    assert not result["products"] and result["question"]


def test_duplicate_card_path_requires_clarification(monkeypatch):
    monkeypatch.setattr(
        "app.studio.product_search.product_list",
        lambda: [SOFA, {**SOFA, "sku": "other"}],
    )
    result = search_products(url=URL, query=SOFA["sku"])
    assert not result["products"] and result["question"]


@pytest.mark.parametrize("field", ["query", "category", "url"])
def test_bad_text_filters(field):
    with pytest.raises(ValueError):
        search_products(**{field: []})
