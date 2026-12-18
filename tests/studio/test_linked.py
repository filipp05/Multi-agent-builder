"""Cross-module scenarios through production HTTP, with a deterministic model."""

import asyncio
import sys
import time
from itertools import product
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.planning import service as planning
from app.studio import connector
from app.studio.catalog import product_list
from app.studio.schema import Finish
from app.studio.service import look_summaries, select_product

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "design"))
try:
    from test_mvp import Model
finally:
    sys.path.pop(0)

API = "/studio/api"
ROOM = API + "/rooms"


def wait(c, r):
    r.raise_for_status()
    state = r.json()
    deadline = time.monotonic() + 15
    while state["status"] in {"queued", "running"} or (state.get("plan") or {}).get("status") in {
        "designing",
        "planning",
        "procurement",
        "audit",
    }:
        assert time.monotonic() < deadline
        time.sleep(0.025)
        state = c.get(ROOM + "/" + state["id"]).json()
    return state


def act(c, s, action, target="", text="", expect=None, token=None):
    cmd = dict(
        action_id=token or uuid4().hex,
        version=s["version"],
        action=action,
        target=target,
        text=text,
    )
    r = c.post(ROOM + "/" + s["id"], json=cmd)
    if expect:
        assert r.status_code in expect
        return
    return wait(c, r)


def create(c, name, *, calculate=True):
    f = {
        "room.length_m": "5",
        "room.width_m": "4",
        "room.height_m": "2.7",
        "room.openings_m2": "3",
        "room.surface_condition": "prepared",
        "region": "Москва",
        "budget_minor": 7300000,
        "start_date": "2027-02-01",
        "deadline": "2027-02-15",
    }
    s = wait(
        c,
        c.post(
            ROOM,
            json=dict(
                name=name,
                kind="living",
                brief={"text": "Покрасить стены и уложить ламинат.", "fields": f},
                action_id=uuid4().hex,
            ),
        ),
    )
    if not calculate:
        return s
    return act(c, act(c, act(c, s, "confirm"), "design"), "choose", "calm")


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)


@pytest.mark.parametrize("with_sofa", [False, True])
def test_repeat_concept_includes_existing_order_delivery(tmp_path, with_sofa):
    from test_studio_browser import StudioModel

    with TestClient(create_app(data_dir=tmp_path, model=StudioModel())) as c:
        room = create(c, "Зал")
        room = act(c, room, "delay", "floor-req", "2027-02-19")
        if with_sofa:
            room = act(c, room, "product", "sofa-arklow")
        room = act(c, room, "edit", text="Бюджет теперь 80 000 рублей")
        room = act(c, act(c, room, "confirm"), "design")
        preview = next(o for o in room["plan"]["preview"] if o["concept_id"] == "calm")
        assert preview["deadline_met"] is False
        assert preview["finish_at"].startswith("2027-02-19")
        final = act(c, room, "choose", "calm")
        assert final["schedule_view"]["finish_at"] == preview["finish_at"]
        assert final["quote"]["grand_total_minor"] == preview["total_minor"]


def test_new_supplier_does_not_inherit_the_old_delivery():
    from app.studio.baskets import matching_delays

    dates = {"floor": "2027-02-19", "paint": "2027-02-15"}
    assert matching_delays(dates, {"floor": "new", "paint": "same"},
                           {"floor": "old", "paint": "same"}) == {"paint": "2027-02-15"}


def test_incomplete_finish_does_not_show_a_paint_estimate(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = create(c, "Зал", calculate=False)
        room = act(c, act(c, room, "product", "paper-leaves"), "product", "paper-leaves")
        room = act(c, act(c, room, "confirm"), "design")
        assert len(room["plan"]["preview"]) == 2
        for preview in room["plan"]["preview"]:
            assert preview["status"] == "incomplete"
            assert preview["total_minor"] is None
            assert preview["finish_at"] is None


@pytest.mark.parametrize("concept,extra", [("calm", None), ("accent", "paper-leaves"), ("calm", "sofa-arklow")])
def test_concept_quote_matches_selected_finish(tmp_path, concept, extra):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = act(c, create(c, "Зал", calculate=False), "product", "oak-natural")
        if extra:
            room = act(c, room, "product", extra)
        room = act(c, act(c, room, "confirm"), "design")
        preview = next(p for p in room["plan"]["preview"] if p["concept_id"] == concept)
        final = act(c, room, "choose", concept)
        assert preview["with_finish"]
        assert preview["total_minor"] == final["quote"]["grand_total_minor"]
        assert preview["budget_gap_minor"] == final["quote"]["total_minor"] - room["budget_minor"]
        assert preview["finish_at"] == final["schedule_view"]["finish_at"]


def test_short_sale_lot_cannot_produce_a_complete_apartment_total(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        assert c.get(API).json()["total_minor"] is None
        first = act(c, create(c, "Спальня"), "product", "paper-leaves")
        second = act(c, create(c, "Зал"), "product", "paper-leaves")
        assert first["quote"]["grand_total_minor"] and second["quote"]["grand_total_minor"]
        result = c.get(API).json()
        assert result["total_minor"] is None
        assert result["missing"] == result["portfolio"]["selected"]["missing"]
        assert set(result["missing"]) == {"Спальня", "Зал"}
        assert "На квартиру нужно 4" in result["portfolio"]["selected"]["shortages"][0]
        assert all(r["repair_minor"] == r["total_minor"] for r in result["rooms"])
        act(c, second, "paint")
        updated = c.get(API).json()
        assert not updated["missing"]
        assert updated["total_minor"] == updated["portfolio"]["selected"]["grand_total_minor"]
        assert updated["total_minor"] == sum(card["total_minor"] for card in updated["rooms"])


def test_retail_replaces_once_and_missing_sku_keeps_unknown(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        s = create(c, "Гостиная")
        assert s["quote"]["grand_total_minor"] == 7183000
        assert s["studio_conclusion"]["status"] == "advisory"
        oak = act(c, s, "product", "oak-natural")
        paper = act(c, oak, "product", "paper-leaves")
        assert paper["quote"]["grand_total_minor"] == 12164433
        assert paper["comparison"]["delta_minor"] == 936073
        assert paper["schedule_view"]["finish_at"].startswith("2027-02-05T12:35")
        assert paper["plan"]["estimate"]["total_minor"] == 7183000
        assert paper["studio_audit"]["status"] == "incomplete"
        assert paper["studio_conclusion"]["status"] == "revise"
        assert paper["studio_conclusion"]["data"] == "missing"
        assert {f["code"] for f in paper["studio_audit"]["findings"]} == {"BASE_INCOMPLETE", "PROVISIONAL"}
        other = create(c, "Спальня")
        summary = c.get(API).json()
        assert summary["total_minor"] == 12164433 + 7183000
        selected = summary["portfolio"]["selected"]
        assert selected["audit"]["status"] == "incomplete"
        assert summary["portfolio"]["base"]["audit"]["status"] == "incomplete"
        assert selected["grand_total_minor"] == summary["total_minor"]
        tasks = selected["schedule"]["items"]
        assert len(tasks) == 7 and all(
            a["finish_at"] <= b["start_at"] for a, b in zip(tasks, tasks[1:])
        )
        partial = act(c, paper, "product", "paper-leaves")
        assert partial["quote"]["partial"]
        assert "PARTIAL" in {f["code"] for f in partial["studio_audit"]["findings"]}
        assert c.get(API).json()["total_minor"] is None
        assert c.get(API).json()["missing"] == ["Гостиная"]
        paint = act(c, partial, "paint")
        assert paint["quote"]["total_minor"] == oak["quote"]["total_minor"]
        assert c.get(ROOM + "/" + other["id"]).json()["version"] == other["version"]


def basket_options(c, room, status=200):
    response = c.get(
        f"{ROOM}/{room['id']}/baskets",
        params={"version": room["version"], "run": room["plan"]["run"]},
    )
    assert response.status_code == status, response.text
    return response.json()


def test_save_preview_rechecks_choices_and_keeps_visual_history(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        initial = create(c, "Гостиная")
        previous_key = basket_options(c, initial)["baskets"][0]["key"]
        room = act(c, initial, "product", "paper-leaves")
        room = act(c, room, "product", "oak-natural")
        url = f"{ROOM}/{room['id']}"
        choice = basket_options(c, room)["baskets"][0]
        cmd = dict(
            action_id=uuid4().hex,
            version=room["version"],
            run=room["plan"]["run"],
            key=choice["key"],
        )
        for invalid in (
            {"key": "0" * 64},
            {"run": "outdated"},
            {"version": initial["version"]},
            {"key": previous_key},
        ):
            assert c.post(url + "/baskets", json={**cmd, **invalid}).status_code == 409
        assert c.post(url + "/baskets", json={**cmd, "choices": {}}).status_code == 422
        assert c.get(url).json() == room
        response = c.post(url + "/baskets", json=cmd)
        assert response.status_code == 202
        saved = wait(c, response)
        assert saved["plan"]["revision"] == room["plan"]["revision"] + 1
        assert saved["plan"]["run"] != room["plan"]["run"]
        assert saved["plan"]["steps"][-1] == "audit"
        assert saved["version"] == room["version"] + 1
        assert saved["quote"]["grand_total_minor"] == choice["total_minor"]
        assert saved["schedule_view"]["finish_at"] == choice["finish_at"]
        assert saved["scene"] == room["scene"] and saved["versions"] == room["versions"]
        assert saved["timeline"][0]["total_minor"] == room["quote"]["grand_total_minor"]
        assert c.post(url + "/baskets", json=cmd).json() == saved
        assert c.post(url + "/baskets", json={**cmd, "action_id": "again"}).status_code == 409
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        assert c.get(url).json() == saved


def test_save_room_basket_protects_execution_and_studio_delays(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = create(c, "Гостиная")
        url = f"{ROOM}/{room['id']}/baskets"
        choice = basket_options(c, room)["alternatives"][0]
        cmd = dict(action_id="save", version=room["version"], run=room["plan"]["run"], key=choice["key"])
        state = c.app.state
        pid = state.studio.store.room("local", room["id"])["project"]
        event = dict(action_id="paid", run_id=cmd["run"], version=0, kind="paid",
                     target="floor-req", amount_minor=10000)
        c.post(f"/api/projects/{pid}/execution/events", json=event).raise_for_status()
        assert basket_options(c, room)["save_blocked"]
        assert c.post(url, json=cmd).status_code == 409
        assert state.pipeline.current(pid)["run_id"] == cmd["run"]
        assert state.execution.load(cmd["run"])["events"]

        other = create(c, "Вторая")
        other = act(c, other, "delay", "floor-req", "2027-02-19")
        report = basket_options(c, other)
        assert report["save_blocked"]
        cmd.update(version=other["version"], run=other["plan"]["run"], key=report["baskets"][0]["key"])
        assert c.post(f"{ROOM}/{other['id']}/baskets", json=cmd).status_code == 409
        assert c.get(f"{ROOM}/{other['id']}").json() == other


def test_catalog_preview_matches_apply_without_changing_the_room(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        original = create(c, "Гостиная")
        url = f"{ROOM}/{original['id']}"
        params = {"product": "oak-natural", "version": original["version"]}
        response = c.get(url + "/product-preview", params=params)
        response.raise_for_status()
        preview = response.json()
        assert preview["current_minor"] == 7_183_000
        assert preview["total_minor"] == 11_228_360
        assert preview["delta_minor"] == 4_045_360
        assert preview["item"]["id"] == "oak-natural"
        assert c.get(url).json() == original

        updated = act(c, original, "product", "oak-natural")
        assert updated["quote"]["grand_total_minor"] == preview["total_minor"]
        assert c.get(url + "/product-preview", params=params).status_code == 409
        removed = act(c, updated, "product", "oak-natural")
        assert removed["scene"]["floor"] == updated["scene"]["floor"]
        assert removed["quote"]["grand_total_minor"] == original["quote"]["grand_total_minor"]


def test_room_baskets_use_the_current_plan_without_writing(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = create(c, "Гостиная")
        before = c.get(ROOM + "/" + room["id"]).json()
        options = basket_options(c, room)
        assert 1 < options["checked"] <= 128 and options["incomplete"] > 0
        assert len(options["baskets"]) == 3 and options["alternatives"]
        assert all(len(v["changes"]) == 1 for v in options["alternatives"])
        for variant in options["baskets"] + options["alternatives"]:
            assert variant["finish_at"] and variant["delay_days"] == 0
            assert variant["total_minor"] == variant["repair_minor"]
            lines = room["quote"]["lines"]
            base = {x["name"]: x["amount_minor"] for x in lines if x["kind"] == "material"}
            for change in variant["changes"]:
                base[change["name"]] = change["price_minor"] * change["quantity"]
            labor = sum(x["amount_minor"] for x in lines if x["kind"] == "labor")
            assert variant["total_minor"] == (
                sum(base.values()) + labor + variant["delivery_minor"] + variant["reserve_minor"]
            )
        assert c.get(ROOM + "/" + room["id"]).json() == before
        basket_options(c, {**room, "plan": {"run": "stale"}}, 409)
        room = act(c, room, "product", "oak-natural")
        basket_options(c, before, 409)
        room = act(c, room, "product", "paper-leaves")
        room = act(c, room, "product", "sofa-arklow")
        options = basket_options(c, room)
        assert "Ламинат Дуб Натур" in options["pinned"]
        for v in options["baskets"] + options["alternatives"]:
            assert all(item["name"] != "Ламинат" for item in v["changes"])
            assert v["total_minor"] - v["repair_minor"] == room["quote"]["furniture_minor"]
            assert v["provisional"] and v["finish_at"] == room["schedule_view"]["finish_at"]
        partial = act(c, room, "product", "paper-leaves")
        assert "message" in basket_options(c, partial)


def test_basket_preview_only_keeps_delays_for_the_original_offer(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = create(c, "Гостиная")
        room = act(c, room, "delay", "floor-req", "2027-02-19")
        report = basket_options(c, room)
        assert report["baskets"][0]["delay_days"] == 0
        assert [v["delay_days"] for v in report["baskets"]] == sorted(
            v["delay_days"] for v in report["baskets"]
        )
        options = report["alternatives"]
        assert {o["delay_days"] for o in options} == {0, 4}
        for item in options:
            floor = item["changes"][0]["name"] == "Ламинат"
            assert item["delay_days"] == (0 if floor else 4)
        assert c.get(ROOM + "/" + room["id"]).json()["delays"] == room["delays"]


def test_delay_survives_concept_restore_retry_and_restart(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        s = create(c, "Комната")
        for value in ("2027-01-30", "invalid", "2029-01-01"):
            act(c, s, "delay", "floor-req", value, expect=(400, 422))
        delayed = act(c, s, "delay", "floor-req", "2027-02-19", token="same")
        assert act(c, s, "delay", "floor-req", "2027-02-19", token="same") == delayed
        act(c, delayed, "delay", "floor-req", "2027-02-18", expect=(400, 422))
        assert delayed["alternatives"] and delayed["comparison"]["delta_minor"] == 0
        assert delayed["schedule_view"]["rooms"][0]["delay_days"] == 4
        conclusion = delayed["studio_conclusion"]
        assert conclusion["title"] == "По графику ремонт опоздает на 4 дня"
        assert "Окончание по графику — 19.02.2027 в 17:00. Дедлайн — 15.02.2027. Опоздание — 4 дня." in conclusion["details"]
        assert "Поставка ламината запланирована на 19.02.2027, позже дедлайна." in conclusion["details"]
        assert delayed["plan"]["brief"]["deadline"] == s["plan"]["brief"]["deadline"] == "2027-02-15"
        accent = act(c, delayed, "choose", "accent")
        assert accent["scene"]["wall"] != s["scene"]["wall"]
        assert accent["schedule_view"]["finish_at"].startswith("2027-02-22")
        assert not accent["alternatives"]
        restored = act(c, accent, "restore", str(s["versions"][0]["revision"]))
        assert restored["plan"]["run"] == s["plan"]["run"]
        assert restored["quote"] == s["quote"]
        assert restored["schedule_view"] == delayed["schedule_view"]
        assert restored["comparison"]["delta_minor"] == -176000
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        reloaded = c.get(ROOM + "/" + s["id"]).json()
        assert reloaded["comparison"] == restored["comparison"]
        assert reloaded["delays"] == {"floor-req": "2027-02-19"}
        assert c.get(API).json()["portfolio"]["selected"]["schedule"] == restored["schedule_view"]


@pytest.mark.parametrize("target,day,material", [
    ("prep-req", "2027-02-12", "комплекта подготовки"),
    ("paint-req", "2027-02-15", "краски"),
])
def test_delivery_can_delay_dependent_work_before_deadline(tmp_path, target, day, material):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        original = create(c, "Зал")
        early = act(c, original, "delay", "floor-req", "2027-02-04")
        room = act(c, early, "delay", target, day)
        assert room["schedule_view"]["finish_at"].startswith("2027-02-16")
        result = room["studio_conclusion"]
        assert result["late_deliveries"] == {target: day}
        assert any(material in text and "не хватает времени" in text for text in result["details"])
        options = basket_options(c, room)
        assert any(option["changed_requirements"] == [target] and option["delay_days"] == 0
                   for option in options["alternatives"])
        assert options["save_blocked"]


def test_two_deliveries_can_each_require_a_replacement(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = act(c, create(c, "Зал"), "delay", "prep-req", "2027-02-12")
        room = act(c, room, "delay", "paint-req", "2027-02-15")
        assert room["studio_conclusion"]["late_deliveries"] == room["delays"]
        best = basket_options(c, room)["baskets"][0]
        assert set(best["changed_requirements"]) == set(room["delays"])
        assert best["delay_days"] == 0


def test_chat_can_correct_a_recorded_delivery_to_an_earlier_date(tmp_path):
    from app.studio.connector import call

    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        original = create(c, "Гостиная")
        late = act(c, original, "delay", "floor-req", "2027-02-16")
        assert late["studio_conclusion"]["late_deliveries"] == {"floor-req": "2027-02-16"}
        command = {
            "room_id": late["id"], "version": late["version"], "action_id": "correct",
            "action": "delay", "correct_delivery": True, "target": "floor-req", "text": "2027-02-12",
        }
        result = c.portal.call(call, c.app.state.studio, "local", "change_room", command)
        updated = result["structuredContent"]
        assert updated["delays"] == {"floor-req": "2027-02-12"}
        assert updated["schedule_view"]["finish_at"] < late["schedule_view"]["finish_at"]
        assert updated["schedule_view"]["deadline_status"] == "satisfied"
        assert "late_deliveries" not in updated["studio_conclusion"]
        assert updated["quote"] == late["quote"]
        assert c.portal.call(call, c.app.state.studio, "local", "change_room", command) == result

        service = c.app.state.studio
        project = service.store.room("local", original["id"])["project"]
        bundle = c.app.state.pipeline.store.get(project, original["plan"]["run"])["bundle"]
        offer_id = next(p["offer_id"] for p in original["plan"]["purchases"]
                        if p["requirement_id"] == "floor-req")
        original_date = next(offer["available_on"] for offer in bundle["offers"] if offer["id"] == offer_id)
        command.update(version=updated["version"], action_id="restore-date", text=original_date)
        restored = c.portal.call(call, service, "local", "change_room", command)["structuredContent"]
        assert restored["delays"] == {}
        assert restored["schedule_view"] == original["schedule_view"]


def test_switch_looks_without_copying_then_edit_from_selection(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Гостиная")
        oak = act(c, base, "product", "oak-natural")
        paper = act(c, oak, "product", "paper-leaves")
        s = paper
        for expected in [base, paper, oak, base, oak]:
            rev = expected["versions"][0]["revision"]
            s = act(c, s, "restore", str(rev))
            assert s["versions"] == paper["versions"]
            assert s["active_revision"] == rev
            assert s["scene"] == expected["scene"]
            assert s["quote"] == expected["quote"]
            assert s["comparison"]["current"]["look"] == rev
        assert act(c, s, "restore", str(rev)) == s
        act(c, s, "restore", "9999", expect=(422,))
        act(c, paper, "restore", "1", expect=(409,))
        with c.app.state.studio.store.db() as db:
            count = db.execute("SELECT COUNT(*) FROM looks WHERE room=?", (s["id"],)).fetchone()[0]
            assert count == len(paper["versions"])
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        saved = c.get(ROOM + "/" + s["id"]).json()
        assert saved["active_revision"] == rev
        assert saved["scene"] == oak["scene"]
        edited = act(c, saved, "product", "paint-oasis")
        assert edited["scene"]["products"] == ["oak-natural", "paint-oasis"]
        assert edited["versions"][1:] == paper["versions"]
        assert edited["active_revision"] == edited["versions"][0]["revision"]


def test_legacy_restore_chains_keep_the_original_and_all_real_edits(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Гостиная")
        oak = act(c, base, "product", "oak-natural")
        rid = oak["id"]
        first = base["versions"][0]["revision"]
        # Older servers saved a copy even when the target itself was a copy.
        with c.app.state.studio.store.db() as db:
            previous = first
            for new in (oak["version"] + 1, oak["version"] + 2):
                db.execute(
                    "INSERT INTO looks SELECT room, ?, finish, ? FROM looks WHERE room=? AND revision=?",
                    (new, f"Возврат к интерьеру {previous}", rid, previous),
                )
                previous = new
            db.execute("UPDATE rooms SET version=? WHERE id=?", (previous, rid))
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        s = c.get(ROOM + "/" + rid).json()
        assert s["versions"] == oak["versions"]
        assert s["active_revision"] == first and s["scene"] == base["scene"]
        selected = act(c, s, "restore", str(oak["versions"][0]["revision"]))
        assert selected["scene"] == oak["scene"]
        with c.app.state.studio.store.db() as db:
            count = db.execute("SELECT COUNT(*) FROM looks WHERE room=?", (rid,)).fetchone()[0]
            assert count == len(oak["versions"]) + 2


def test_reselecting_materials_and_layout_reuses_matching_look(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Гостиная")
        oak = act(c, base, "product", "oak-natural")
        smoke = act(c, oak, "product", "oak-smoke")
        s = smoke
        for expected in [oak, smoke, oak]:
            s = act(c, s, "product", expected["scene"]["products"][0])
            assert s["active_revision"] == expected["active_revision"]
            assert s["scene"] == expected["scene"] and s["quote"] == expected["quote"]
            assert s["versions"] == smoke["versions"]
        diagonal = act(c, s, "choose", "accent")
        paper = act(c, diagonal, "product", "paper-leaves")
        straight = act(c, paper, "choose", "calm")
        again = act(c, straight, "choose", "accent")
        assert again["active_revision"] == paper["active_revision"]
        assert again["versions"] == straight["versions"]
        restored = act(c, again, "paint")
        assert restored["active_revision"] == diagonal["active_revision"]
        assert restored["versions"] == straight["versions"]
        assert restored["version"] > again["version"]
        assert restored["comparison"]["current"]["look"] == diagonal["active_revision"]
        with c.app.state.studio.store.db() as db:
            count = db.execute("SELECT COUNT(*) FROM looks WHERE room=?", (s["id"],)).fetchone()[0]
            assert count == len(straight["versions"])
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        saved = c.get(ROOM + "/" + s["id"]).json()
        assert saved["active_revision"] == diagonal["active_revision"]
        assert saved["scene"] == diagonal["scene"]


def test_same_concept_with_different_materials_has_distinct_labels(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Гостиная")
        paper = act(c, base, "product", "paper-leaves")
        first = act(c, paper, "choose", "accent")
        second = act(c, act(c, first, "restore", str(base["active_revision"])), "choose", "accent")
        a, b = first["versions"][0], second["versions"][0]
        assert a["note"] == b["note"]
        assert a["detail"] == "Обои · Диагональная укладка"
        assert b["detail"] == "Окраска · Диагональная укладка"
        assert a in second["versions"] and a["revision"] != b["revision"]


def test_legacy_product_copies_and_reordered_products_keep_old_references(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Комната")
        oak = act(c, base, "product", "oak-natural")
        paper = act(c, oak, "product", "paper-leaves")
        smoke = act(c, paper, "product", "oak-smoke")
        again = act(c, smoke, "product", "oak-natural")
        assert again["active_revision"] == paper["active_revision"]
        assert again["versions"] == smoke["versions"]
        rid, old = again["id"], again["version"] + 1
        with c.app.state.studio.store.db() as db:
            db.execute(
                "INSERT INTO looks SELECT room, ?, finish, ? FROM looks WHERE room=? AND revision=?",
                (old, "Ламинат Дуб Натур", rid, oak["active_revision"]),
            )
            db.execute("UPDATE rooms SET version=? WHERE id=?", (old, rid))
            db.execute("DELETE FROM selected_looks WHERE room=?", (rid,))
        saved = c.get(ROOM + "/" + rid).json()
        assert saved["versions"] == smoke["versions"]
        assert saved["active_revision"] == oak["active_revision"]
        other = act(c, saved, "restore", str(base["active_revision"]))
        back = act(c, other, "restore", str(old))
        assert back["active_revision"] == oak["active_revision"]
        assert back["scene"] == oak["scene"]


def catalog_groups():
    groups = {}
    for item in product_list():
        groups.setdefault(item["category"], []).append(item["id"])
    return groups


def test_catalog_round_trips_keep_one_look_per_selection(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = create(c, "Гостиная")
        base_revision = room["active_revision"]
        for group in catalog_groups().values():
            room = act(c, room, "restore", str(base_revision))
            chosen = {}
            for sku in group:
                room = act(c, room, "product", sku)
                assert room["scene"]["products"] == [sku]
                chosen[sku] = room
                removed = act(c, room, "product", sku)
                assert removed["scene"]["products"] == []
                room = act(c, removed, "product", sku)
                assert room["active_revision"] == chosen[sku]["active_revision"]
                assert room["versions"] == removed["versions"]
            count = len(room["versions"])
            for sku in group:
                if room["scene"]["products"] != [sku]:
                    room = act(c, room, "product", sku)
                assert room["active_revision"] == chosen[sku]["active_revision"]
                assert room["shopping"] == chosen[sku]["shopping"]
                assert room["quote"] == chosen[sku]["quote"]
                assert len(room["versions"]) == count
        with c.app.state.studio.store.db() as db:
            rows = db.execute("SELECT COUNT(*) FROM looks WHERE room=?", (room["id"],)).fetchone()
            assert rows[0] == len(room["versions"])


@pytest.mark.parametrize("item", product_list(), ids=lambda item: item["id"])
def test_product_labels_distinguish_other_selections(item):
    groups = catalog_groups()
    del groups[item["category"]]
    looks = []
    for selection in product(*([None, *ids] for ids in groups.values())):
        finish = Finish().model_dump()
        for sku in selection:
            if sku:
                finish = select_product(finish, sku)
        # Adding and then removing this product both use its name as the note.
        for _ in range(2):
            finish = select_product(finish, item["id"])
            looks.append(dict(revision=len(looks) + 1, note=item["name"], finish=finish))
    labels = {(v["note"], v["detail"]) for v in look_summaries(looks)}
    assert len(labels) == len(looks)


def test_same_products_on_original_and_neutral_walls_show_the_style(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        room = create(c, "Гостиная")
        neutral = room["active_revision"]
        for item in product_list():
            for revision in (neutral, 1):
                room = act(c, room, "restore", str(revision))
                room = act(c, room, "product", item["id"])
            matches = [v for v in room["versions"] if v["note"] == item["name"]]
            assert len(matches) == 2
            assert "Исходный интерьер" in matches[0]["detail"]
            assert "Нейтральный" in matches[1]["detail"]


def test_quick_choice_ignores_finished_task_but_respects_running_job(tmp_path):
    """An asyncio done callback can run one tick after the state becomes visible."""
    from concurrent.futures import Future

    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        s = create(c, "Гостиная")
        tasks = c.app.state.pipeline.tasks
        pending = Future()
        tasks["previous"] = pending
        try:
            act(c, s, "choose", "accent", expect=(409,))
            pending.set_result(None)
            selected = act(c, s, "choose", "accent")
            assert selected["plan"]["concept"] == "accent"
        finally:
            tasks.pop("previous", None)


def test_provisional_late_delivery_is_visible_in_chat_without_promising_a_date(tmp_path):
    import asyncio

    from app.studio.connector import call

    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        paper = act(c, create(c, "Гостиная"), "product", "paper-leaves")
        assert "прогнозу" not in " ".join(paper["studio_conclusion"]["details"])
        late = act(c, paper, "delay", "floor-req", "2027-02-19")
        result = asyncio.run(call(c.app.state.studio, "local", "show_room", {"room_id": late["id"]}))
        card = result["structuredContent"]
        assert card["schedule_view"]["deadline_status"] == "unknown"
        assert card["studio_conclusion"] == late["studio_conclusion"]
        assert card["studio_conclusion"]["status"] == "revise"
        assert card["studio_conclusion"]["title"] == (
            "Бюджет превышен. По предварительному графику ремонт опоздает на 4 дня"
        )
        assert "по прогнозу" in " ".join(card["studio_conclusion"]["details"]).lower()
        assert "Опоздание — 4 дня." in " ".join(card["studio_conclusion"]["details"])


def test_preview_is_read_only_with_current_dimensions_and_no_shopping_metadata(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Гостиная")
        paper = act(c, base, "product", "paper-leaves")
        snapshot = paper["comparison_scene"]
        assert snapshot["revision"] == 1
        assert snapshot["scene"]["length"] == 5
        assert not snapshot["scene"]["wallpaper"]
        assert "products" not in snapshot["scene"] and "description" not in snapshot["scene"]
        read = c.get(ROOM + "/" + paper["id"]).json()
        for key in ("quote", "version", "comparison_scene", "active_revision"):
            assert read[key] == paper[key]
        restored = act(c, paper, "restore", "1")
        assert restored["comparison_scene"]["revision"] == paper["active_revision"]
        assert restored["comparison_scene"]["scene"]["wallpaper"]


def test_comparison_ignores_metadata_colour_case_and_hidden_furniture():
    from app.studio.service import comparison_scene

    finish = Finish(furniture=False).model_dump()
    scene = dict(finish, length=6, width=4, height=3, openings=0, kind="living")
    old = dict(finish, wall=finish["wall"].upper(), description="draft", sofa="#999999")
    versions = [{"revision": 2, "finish": finish}, {"revision": 1, "finish": old}]
    assert comparison_scene(None, versions) is None
    assert comparison_scene(scene, versions) is None
    old["layout"] = "diagonal"
    assert comparison_scene(scene, versions)["scene"]["length"] == 6


def test_status_skips_basket_previews_and_keeps_current_totals(tmp_path, monkeypatch):
    from app.studio.connector import call

    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        s = create(c, "Гостиная")
        studio = c.app.state.studio
        calls = []
        original = studio.basket_options

        def track(owner, state):
            calls.append(state["version"])
            return original(owner, state)

        monkeypatch.setattr(studio, "basket_options", track)
        def read(name):
            result = c.portal.call(call, studio, "local", name, {"room_id": s["id"]})
            return result["structuredContent"]

        for _ in range(2):
            status = read("room_status")
            assert "basket_options" not in status and status["quote"] == s["quote"]
            assert status["studio_conclusion"] == s["studio_conclusion"]
        assert not calls
        assert read("show_room")["basket_options"]["baskets"]
        assert calls == [s["version"]]


def test_chat_reports_a_running_audit_without_publishing_a_draft_estimate(tmp_path, monkeypatch):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        previous = create(c, "Гостиная")
        audit_started = Event()
        finish_audit = Event()
        run_audit = planning.run

        async def slow_audit(*args, **kwargs):
            audit_started.set()
            assert await asyncio.to_thread(finish_audit.wait, 45)
            return await run_audit(*args, **kwargs)

        monkeypatch.setattr(planning, "run", slow_audit)
        monkeypatch.setattr(connector, "ROOM_WAIT_POLLS", 1, raising=False)
        studio = c.app.state.studio
        room_id = previous["id"]

        def read_room(tool):
            return c.portal.call(connector.call, studio, "local", tool, {
                "room_id": room_id,
            })["structuredContent"]

        try:
            response = c.post(f"{ROOM}/{room_id}", json={
                "version": previous["version"],
                "action_id": "recalculate",
                "action": "choose",
                "target": "calm",
            })
            response.raise_for_status()
            assert audit_started.wait(5)
            for tool in ("room_status", "room_status", "show_room"):
                progress = read_room(tool)
                plan = progress["plan"]
                assert progress["status"] == "confirmed"
                assert plan["status"] == "audit"
                assert plan["error"] is None
                assert "Расчёт ещё идёт" in plan.get("progress_message", "")
                assert "estimate" not in plan
                assert plan["total_minor"] is None
                assert progress["quote"] is None
            run_id = plan["run"]
        finally:
            finish_audit.set()

        wait(c, c.get(f"{ROOM}/{room_id}"))
        finished = read_room("show_room")
        assert finished["plan"]["run"] == run_id
        assert "progress_message" not in finished["plan"]
        assert finished["quote"]["total_minor"] == 7183000
        assert finished["schedule_view"]["finish_at"] == "2027-02-03T17:00:00+03:00"
