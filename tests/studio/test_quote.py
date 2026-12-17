"""Independent expected quantities, reserve and working minutes for the retail scenario."""

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

from app.studio.quote import quote

ROOM = {"length": 5, "width": 4, "height": 2.7, "openings": 4, "layout": "straight"}
RETAIL = {
    **ROOM,
    "wallpaper": True,
    "products": [
        "oak-natural",
        "paint-oasis",
        "paper-assorti",
        "sofa-arklow",
    ],
}


@pytest.fixture
def plan():
    example = Path(__file__).resolve().parents[2] / "contracts/examples/completed.json"
    bundle = json.loads(example.read_text())
    docs = {a["kind"]: a["payload"] for a in bundle["artifacts"]}
    return {
        **docs,
        "purchases": docs["procurement"]["purchases"],
        "offers": bundle["offers"],
        "sources": bundle["sources"],
    }


def test_sale_price_does_not_cover_more_rolls_than_the_snapshot(plan):
    from app.studio.catalog import shopping

    scene = {**ROOM, "length": 7, "width": 3, "wallpaper": True, "products": ["paper-leaves"]}
    receipt = shopping(scene)
    assert receipt["items"][0]["quantity"] == 3
    assert receipt["subtotal_minor"] is None
    result = quote(scene, plan)
    assert result["partial"] and result["total_minor"] is None
    assert any("Нужно 3" in text for text in result["warnings"])


def rows(result):
    by_id = {row["id"]: row for row in result["lines"]}
    assert len(by_id) == len(result["lines"])
    return by_id


def test_unmodified_preserves_every_ruble_and_duration(plan):
    result = quote(ROOM, plan)
    assert result["total_minor"] == result["original_minor"] == 7_425_000
    assert result["delta_minor"] == result["furniture_minor"] == 0
    assert result["wallpaper_minutes"] == result["wallpaper_dry_minutes"] == 0
    assert result["labor_minutes"] == 24 * 60
    assert result["paint_m2"] == 44.6
    assert {r["kind"] for r in result["lines"]} == {"material", "labor", "delivery"}
    assert all(r["source"].startswith("Учеб") for r in result["lines"])


def test_retail_replaces_instead_of_adding_and_does_not_mutate_plan(plan):
    original_plan, scene = deepcopy(plan), deepcopy(RETAIL)
    result = quote(scene, plan)
    assert result == quote(scene, plan)
    assert plan == original_plan and scene == RETAIL
    assert json.loads(json.dumps(result)) == result
    assert result["status"] == "estimated" and not result["partial"]
    items = rows(result)
    assert len(items) == 11
    # Prep, two cans, twelve packs, two rolls, glue, original fixed fees,
    # 215 minutes at 15,000 RUB per 8h and one delivery allowance.
    expected = (
        400_000
        + 2 * 641_600
        + 12 * 439_800
        + 2 * 165_000
        + 59_100
        + 3_500_000
        + 671_875
        + 250_000
    )
    assert result["known_minor"] == result["base_minor"] == expected
    assert result["reserve_minor"] == 1_177_178  # 1,177,177.5 rounds up
    assert result["total_minor"] == 12_948_953
    assert result["delta_minor"] == 5_523_953
    assert result["grand_total_minor"] == 12_948_953 + 6_499_000
    assert result["furniture_minor"] == 6_499_000
    assert result["delivery_minor"] == 250_000
    assert any("Допущение" in w and "доставк" in w for w in result["warnings"])
    real = [i for i in items.values() if i["product_id"]]
    assert len(real) == 5
    for row in real:
        assert row["sku"] and row["url"].startswith("https://")
        assert row["checked_on"] == "2026-12-16"
        assert row["quantity"] * row["price_minor"] == row["amount_minor"]
        assert row["quantity"] - 1 < Decimal(row["pack_need"]) <= row["quantity"]


def test_seller_terms_and_finish_details_are_separate_from_teaching_rates(plan):
    estimate = quote(RETAIL, plan)
    shops = {item["shop"]: item for item in estimate["retail_suppliers"]}
    assert len(shops) == 4
    assert len(shops["Петрович"]["skus"]) == 2  # paint and glue
    assert all(x["delivery_minor"] is None and x["available_on"] is None for x in shops.values())
    assert "Белая база" in rows(estimate)["material-paint"]["note"]
    assert any("Колеровка не включена" in note for note in estimate["warnings"])
    assert quote(ROOM, plan)["retail_suppliers"] == []


@pytest.mark.parametrize("width,length", [(4, 5), (5, 4)])
def test_long_wall_cut_matching_and_drying(plan, width, length):
    result = quote({**RETAIL, "width": width, "length": length}, plan)
    paper = rows(result)["material-wallpaper"]
    assert result["wallpaper_m2"] == 13.5 and result["paint_m2"] == 35.1
    assert paper["strips"] == 5 and paper["strips_per_roll"] == 3
    assert Decimal(paper["strip_length_m"]) == Decimal("3.2") and paper["quantity"] == 2
    assert result["task_minutes"] == {
        "prepare": 480,
        "paint-task": 378,
        "wallpaper-task": 215,
        "floor-task": 480,
    }
    assert result["wallpaper_minutes"] == 30 + 135 + 6 * 5 + 5 * 4
    assert result["labor_minutes"] == 1553
    assert result["wallpaper_dry_minutes"] == 1440
    assert any("Проёмы" in w for w in result["warnings"])


@pytest.mark.parametrize("with_offers", [True, False])
def test_unselected_demo_items_are_resized_in_whole_packs(plan, with_offers):
    if not with_offers:
        del plan["offers"]
    result = quote(
        {**ROOM, "layout": "diagonal", "wallpaper": True, "products": ["paper-leaves"]},
        plan,
    )
    items = rows(result)
    assert items["material-laminate"]["quantity"] == 11
    assert items["material-laminate"]["amount_minor"] == 2_200_000
    assert items["material-paint"]["quantity"] == 2
    assert items["material-paint"]["amount_minor"] == 600_000
    assert result["task_minutes"]["floor-task"] == 720
    assert any("Распродажа" in w for w in result["warnings"])


def test_unknown_wallpaper_price_keeps_known_subtotal_and_does_not_guess_minutes(plan):
    result = quote({**ROOM, "wallpaper": True}, plan)
    assert result["partial"] and result["known_minor"] > 0
    assert (
        result["total_minor"]
        is result["grand_total_minor"]
        is result["reserve_minor"]
        is None
    )
    assert (
        result["wallpaper_minutes"]
        is result["labor_minutes"]
        is result["delta_minor"]
        is None
    )
    assert rows(result)["material-wallpaper"]["amount_minor"] is None


@pytest.mark.parametrize(
    "error", ["price", "absent", "reserve", "paint_hours", "plan", "invalid"]
)
def test_missing_inputs_keep_unknowns_explicit(plan, error):
    scene = RETAIL
    estimate = plan["estimate"]
    if error == "price":
        estimate["lines"][-1]["amount_minor"] = None
    if error == "absent":
        estimate["lines"].pop()
    if error == "reserve":
        del estimate["reserve_percent"]
    if error == "paint_hours":
        del plan["work_plan"]["tasks"][1]["labor_hours"]
    if error == "plan":
        plan = None
    if error == "invalid":
        scene = {**scene, "products": ["unknown"]}
    result = quote(scene, plan)
    assert result["status"] == "partial" and result["warnings"]
    assert result["total_minor"] is result["delta_minor"] is None


def test_free_delivery_is_distinct_from_unknown_delivery(plan):
    plan["estimate"]["lines"][-1]["amount_minor"] = 0
    plan["estimate"]["total_minor"] -= 275_000
    result = quote(ROOM, plan)
    assert result["delivery_minor"] == result["delta_minor"] == 0
    assert not result["partial"]
