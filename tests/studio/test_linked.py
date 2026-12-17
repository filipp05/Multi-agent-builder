"""Cross-module scenarios through production HTTP, with a deterministic model."""

import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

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


def create(c, name):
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
    return act(c, act(c, act(c, s, "confirm"), "design"), "choose", "calm")


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)


def test_retail_replaces_once_and_missing_sku_keeps_unknown(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        s = create(c, "Гостиная")
        assert s["quote"]["grand_total_minor"] == 7183000
        oak = act(c, s, "product", "oak-natural")
        paper = act(c, oak, "product", "paper-leaves")
        assert paper["quote"]["grand_total_minor"] == 12164433
        assert paper["comparison"]["delta_minor"] == 936073
        assert paper["schedule_view"]["finish_at"].startswith("2027-02-05T12:35")
        assert paper["plan"]["estimate"]["total_minor"] == 7183000
        other = create(c, "Спальня")
        summary = c.get(API).json()
        assert summary["total_minor"] == 12164433 + 7183000
        selected = summary["portfolio"]["selected"]
        assert selected["grand_total_minor"] == summary["total_minor"]
        tasks = selected["schedule"]["items"]
        assert len(tasks) == 7 and all(
            a["finish_at"] <= b["start_at"] for a, b in zip(tasks, tasks[1:])
        )
        partial = act(c, paper, "product", "paper-leaves")
        assert partial["quote"]["partial"]
        assert c.get(API).json()["total_minor"] is None
        assert c.get(API).json()["missing"] == ["Гостиная"]
        paint = act(c, partial, "paint")
        assert paint["quote"]["total_minor"] == oak["quote"]["total_minor"]
        assert c.get(ROOM + "/" + other["id"]).json()["version"] == other["version"]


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
