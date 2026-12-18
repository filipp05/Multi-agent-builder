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
        assert delayed["studio_conclusion"]["title"] == "Нужно пересмотреть срок"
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
