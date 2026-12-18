"""Cross-room regressions against the real contract fixture, quote and compaction."""

import json
from copy import deepcopy
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from app.studio.apartment import portfolio
from app.studio.quote import quote
from app.studio.reporting import compact_plan


def room(name, products=(), **style):
    bundle = json.loads(
        (
            Path(__file__).resolve().parents[2] / "contracts/examples/completed.json"
        ).read_text()
    )
    payload = {a["kind"]: a["payload"] for a in bundle["artifacts"]}
    plan = {k: payload[k] for k in ("estimate", "brief", "work_plan", "schedule")}
    plan.update(
        purchases=payload["procurement"]["purchases"],
        offers=bundle["offers"],
        status="completed",
    )
    scene = {
        "length": 5,
        "width": 4,
        "height": 2.7,
        "openings": 4,
        "wall": "#ffeecc",
        "products": list(products),
        "layout": "straight",
        **style,
    }
    result = {
        "id": name,
        "name": name,
        "plan": plan,
        "scene": scene,
        "budget_minor": plan["brief"]["budget_minor"],
        "quote": quote(scene, plan),
    }
    compact_plan(plan)
    return result


def test_sale_lot_does_not_hide_known_cost_for_another_room_with_the_same_name():
    rooms = [room(key, ["paper-leaves"], wallpaper=True) for key in ("first", "second")]
    rooms.append(room("third"))
    for item in rooms:
        item["name"] = "Комната"
    selected = portfolio(rooms)["selected"]
    assert selected["total_minor"] is None
    assert selected["known_minor"] == rooms[2]["quote"]["total_minor"] == 7425000
    assert selected["missing_room_ids"] == ["first", "second"]
    assert len(selected["missing"]) == 2
    wallpaper = next(row for row in selected["items"] if row["category"] == "wallpaper")
    assert wallpaper["room_ids"] == ["first", "second"]


def test_sale_lot_is_shared_across_rooms():
    rooms = [room(name, ["paper-leaves"], wallpaper=True) for name in ("a", "b")]
    assert all(r["quote"]["total_minor"] for r in rooms)
    result = portfolio(rooms)
    assert result["base"]["total_minor"] == 14850000
    assert result["selected"]["total_minor"] is None
    assert result["selected"]["consolidated_minor"] is None
    assert result["selected"]["budget_status"] == "unknown"
    assert any("На квартиру нужно 4" in warning for warning in result["warnings"])


def test_single_crew_shift_weekend_and_individual_deadlines():
    rooms = [room("a"), room("b")]
    before = deepcopy(rooms)
    result = portfolio(rooms)
    assert rooms == before
    assert json.loads(json.dumps(result)) == result
    assert result["count"] == 2 and result["budget_minor"] == 16000000
    for variant in ["base", "selected"]:
        estimate = result[variant]
        assert estimate["budget_status"] == "satisfied"
        assert estimate["total_minor"] == 14850000
        assert estimate["savings_minor"] == 0
        schedule = estimate["schedule"]
        slots = schedule["items"]
        assert len(slots) == 6 and {x["crew_id"] for x in slots} == {"crew-1"}
        assert all(
            left["finish_at"] <= right["start_at"] for left, right in pairwise(slots)
        )
        assert schedule["finish_at"] == "2026-11-02T17:00:00+03:00"
        assert schedule["deadline_status"] == "violated"
        assert [x["delay_days"] for x in schedule["rooms"]] == [0, 3]


def test_original_floor_delay_is_preserved_but_does_not_apply_to_retail_floor():
    selected = room("room", ["oak-natural"])
    before = portfolio([selected])["selected"]["schedule"]
    selected["delays"] = {"floor-req": "2026-12-10"}
    comparison = portfolio([selected])
    assert comparison["base"]["schedule"]["finish_at"].startswith("2026-12-10")
    assert comparison["selected"]["schedule"] == before
    assert before["provisional"] and before["deadline_status"] == "unknown"
    assert selected["delays"] == {"floor-req": "2026-12-10"}
    selected["delays"]["paint-req"] = "2026-11-05"
    updated = portfolio([selected])["selected"]["schedule"]
    start = next(x["start_at"] for x in updated["items"] if x["task_id"] == "paint-task")
    assert start.startswith("2026-11-05")


def test_delayed_floor_does_not_block_other_room():
    rooms = [room("a"), room("b")]
    rooms[0]["delays"] = {"floor-req": "2026-11-07"}
    schedule = portfolio(rooms)["selected"]["schedule"]
    assert schedule["items"][2]["room_id"] == "b"
    assert schedule["items"][-1]["task_id"] == "floor-task"
    assert schedule["items"][-1]["start_at"] == "2026-11-09T09:00:00+03:00"
    assert schedule["rooms"][0]["delay_days"] == 10


def test_original_dates_shifts_and_last_wait():
    state = room("a")
    plan = state["plan"]
    plan["brief"]["calendar"]["hours_per_day"] = 4
    plan["work_plan"]["tasks"][-1]["wait_after_hours"] = "24"
    schedule = portfolio([state], delay_days=1)["base"]["schedule"]
    assert schedule["items"][0]["start_at"] == "2026-10-27T09:00:00+03:00"
    assert schedule["items"][0]["finish_at"] == "2026-10-28T13:00:00+03:00"
    assert schedule["finish_at"] == "2026-11-04T13:00:00+03:00"
    plan["schedule"]["deadline_status"] = "unknown"
    assert portfolio([state])["base"]["schedule"]["provisional"]


def test_selected_combines_same_tint_keeps_furniture_separate():
    rooms = [room(name, ["paint-harmony", "sofa-arklow"]) for name in "ab"]
    view = portfolio(rooms)["selected"]
    paint = next(x for x in view["items"] if x["category"] == "paint")
    assert (paint["quantity"], paint["separate_quantity"]) == (3, 4)
    assert view["savings_minor"] == paint["price_minor"]
    assert view["consolidated_minor"] == view["total_minor"] - paint["price_minor"]
    assert view["grand_total_minor"] == 2 * rooms[0]["quote"]["grand_total_minor"]
    assert view["total_minor"] == 2 * rooms[0]["quote"]["total_minor"]
    assert view["budget_status"] == "violated"
    assert (
        view["schedule"]["provisional"]
        and view["schedule"]["deadline_status"] == "unknown"
    )
    rooms[1]["scene"]["wall"] = "#00ffbb"
    assert portfolio(rooms)["selected"]["savings_minor"] == 0


def test_wallpaper_exact_cutting_minutes_and_drying():
    rooms = [room(name, ["paper-assorti"], wallpaper=True) for name in "abc"]
    result = portfolio(rooms)
    assert len(result["base"]["schedule"]["items"]) == 9
    selected = result["selected"]
    paper = next(x for x in selected["items"] if x["category"] == "wallpaper")
    assert paper["quantity"] == 5 and paper["separate_quantity"] == 6
    slots = selected["schedule"]["items"]
    for state in rooms:
        tasks = {s["task_id"]: s for s in slots if s["room_id"] == state["id"]}
        assert (
            sum(t["labor_minutes"] for t in tasks.values())
            == state["quote"]["labor_minutes"]
        )
        paper_start = datetime.fromisoformat(tasks["wallpaper-task"]["start_at"])
        assert paper_start >= datetime.fromisoformat(
            tasks["paint-task"]["finish_at"]
        ) + timedelta(hours=16)
        floor_start = datetime.fromisoformat(tasks["floor-task"]["start_at"])
        assert floor_start >= datetime.fromisoformat(
            tasks["wallpaper-task"]["finish_at"]
        ) + timedelta(hours=24)


def test_partial_is_never_an_apartment_total():
    rooms = [
        room("a"),
        room("b", wallpaper=True),
        {"name": "draft", "id": "c", "plan": None},
    ]
    result = portfolio(rooms)
    assert result["budget_minor"] is None
    assert result["base"]["missing"] == ["draft"]
    partial = result["selected"]
    assert partial["missing"] == ["b", "draft"]
    assert (
        partial["total_minor"]
        is partial["consolidated_minor"]
        is partial["grand_total_minor"]
        is None
    )
    assert partial["known_minor"] == rooms[0]["quote"]["total_minor"]
    assert partial["schedule"]["provisional"]
    assert partial["schedule"]["finish_at"] is None
    assert (
        partial["schedule"]["known_finish_at"]
        == rooms[0]["plan"]["schedule"]["finish_at"]
    )
    assert portfolio([])["base"]["budget_status"] == "unknown"


def test_invalid_input_and_unrepresentable_schedule():
    state = room("a")
    with pytest.raises(ValueError):
        portfolio([state, state])
    with pytest.raises(ValueError):
        portfolio([state], delay_days=-1)
    state["delays"] = {"floor-req": "2030-01-03"}
    result = portfolio([state])
    assert result["base"]["total_minor"] == 7425000
    assert result["base"]["schedule"]["deadline_status"] == "unknown"
    assert any("график" in warning for warning in result["warnings"])


def test_demo_rounding_unifies_only_compatible_packs():
    rooms = [room("a"), room("b")]
    for state in rooms:
        floor = next(
            r
            for r in state["plan"]["work_plan"]["requirements"]
            if r["category"] == "laminate"
        )
        floor["base_quantity"]["value"] = "18.5"
    base = portfolio(rooms)["base"]
    assert base["savings_minor"] == 200000
    floor = next(r for r in base["items"] if r["category"] == "laminate")
    assert floor["quantity"] == 19 and floor["separate_quantity"] == 20
    rooms[1]["plan"]["purchases"][-1]["offer_id"] = "another-floor"
    assert portfolio(rooms)["base"]["savings_minor"] == 0


def test_earlier_deadline_takes_precedence_for_equal_starts():
    rooms = [room("a"), room("b")]
    rooms[1]["plan"]["brief"]["deadline"] = "2026-10-28"
    assert portfolio(rooms)["base"]["schedule"]["items"][0]["room_id"] == "b"


def test_pooled_same_teaching_offer_for_mixed_painted_and_papered_rooms():
    states = [room("a"), room("b", ["paper-assorti"], wallpaper=True)]
    lines = portfolio(states)["selected"]["items"]
    paints = [line for line in lines if line["category"] == "paint"]
    assert len(paints) == 1
    assert paints[0]["rooms"] == ["a", "b"]
