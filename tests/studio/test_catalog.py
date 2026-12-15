from urllib.parse import urlsplit

import pytest

from app.studio.catalog import product_list, shopping


ROOM = {
    "length": 5,
    "width": 4,
    "height": 2.7,
    "openings": 3,
    "layout": "straight",
    "wallpaper": True,
    "products": ["oak-natural", "paper-leaves", "paint-oasis", "sofa-arklow"],
}


def test_product_snapshot():
    products = product_list()
    assert len(products) == len({p["id"] for p in products}) >= 8
    for p in products:
        assert p["sku"] and p["shop"] and p["name"] and p["unit"]
        assert p["currency"] == "RUB" and type(p["price_minor"]) is int and p["price_minor"] > 0
        assert p["availability"] == "unknown" and p["checked_on"] == "2026-12-16"
        assert urlsplit(p["url"]).scheme == "https"
    products[0]["price_minor"] = 1
    assert product_list()[0]["price_minor"] != 1
    result = shopping(ROOM)
    result["items"][-1]["dimensions_cm"].clear()
    assert shopping(ROOM)["items"][-1]["dimensions_cm"] == [177, 86, 72]


def test_room_products_are_rounded_and_added_separately():
    receipt = shopping(ROOM)
    # 22/1.84 → 12 packs, five 3.2 m strips → two rolls,
    # (48.6 - 13.5) × 2 / (6 × 9) → two cans, plus one sofa.
    assert [row["id"] for row in receipt["items"]] == ROOM["products"]
    assert [row["quantity"] for row in receipt["items"]] == [12, 2, 2, 1]
    expected = [12 * 4398, 2 * 1400, 2 * 6416, 64990]
    assert [row["total_minor"] for row in receipt["items"]] == [rub * 100 for rub in expected]
    assert receipt["subtotal_minor"] == sum(expected) * 100
    assert any("Распродажа" in s for s in receipt["warnings"])
    assert any("без вычета" in s for s in receipt["warnings"])


@pytest.mark.parametrize(
    "changes,product,expected",
    [
        ({"layout": "diagonal"}, "oak-natural", 13),
        ({"length": 4, "width": 4, "layout": "diagonal"}, "oak-cashmere", 10),
        ({"length": 3, "width": 2}, "oak-smoke", 5),
        ({"length": 3.18, "width": 2}, "paper-assorti", 1),
        ({"width": 3.18, "length": 2, "height": 3.11}, "paper-assorti", 2),
        ({"width": 3.18, "length": 2, "height": 3.1}, "paper-assorti", 1),
        ({"height": 10}, "paper-assorti", None),
        ({"wallpaper": False}, "paper-assorti", None),
        ({"wallpaper": False, "openings": 0}, "paint-oasis", 2),
        ({"wallpaper": False, "openings": 21.6}, "paint-oasis", 1),
        ({"wallpaper": False, "openings": 21.59}, "paint-oasis", 2),
        ({"wallpaper": False, "openings": None}, "paint-harmony", None),
        ({"height": None}, "paint-harmony", None),
        ({"layout": None}, "oak-natural", None),
        ({"length": None}, "sofa-pipel", 1),
    ],
)
def test_geometry(changes, product, expected):
    result = shopping({**ROOM, **changes, "products": [product]})
    assert result["items"][0]["quantity"] == expected
    assert (result["subtotal_minor"] is None) == (expected is None)


def test_missing_quantity_never_turns_into_zero_or_partial_total():
    result = shopping({**ROOM, "width": None})
    assert result["items"][0]["total_minor"] is None
    assert result["items"][-1]["total_minor"] == 6499000
    assert result["subtotal_minor"] is None
    assert shopping({})["items"] == []
    assert shopping({})["subtotal_minor"] is None


@pytest.mark.parametrize(
    "bad",
    [
        {"products": ["missing"]},
        {"products": ["paint-oasis", "paint-harmony"]},
        {"products": ["sofa-arklow", "sofa-arklow"]},
        {"products": "oak-natural"},
        {"products": [None]},
        {"products": [{"id": "oak-natural", "price_minor": 1}]},
        {"length": 0},
        {"height": float("nan")},
        {"width": -1},
        {"openings": -1},
        {"openings": 48.6},
        {"wallpaper": "false"},
    ],
)
def test_invalid_selection_or_dimensions(bad):
    with pytest.raises(ValueError):
        shopping({**ROOM, **bad})
