from copy import deepcopy
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.planning import feedback, service
from app.planning.api import create_app
from contracts.validate import validate_bundle
from evals.planning.holdout import evaluate, evaluate_repairs, manifest
from evals.planning.run import ROOMS
from evals.planning.holdout_data import ROOMS as RESERVED
from karina_helpers import FakeModel, bundle, payload


def inputs(data):
    return [a for a in data["artifacts"] if a["kind"] != "audit"]


def damaged():
    data = bundle()
    payload(data, "estimate")["lines"].pop()
    payload(data, "schedule")["deadline_status"] = "violated"
    return data


def test_repair_is_explicit_and_does_not_replace_read_only_audit():
    data = damaged()
    model = FakeModel()
    with TestClient(create_app(model)) as client:
        before = client.post("/karina/api/audit", json={"bundle": data}).json()
        assert before["view"]["audit_status"] == "failed"
        assert inputs(before["bundle"]) == inputs(data)
        response = client.post("/karina/api/repair", json={"bundle": data, "use_model": True})
        assert response.status_code == 200
        repaired = response.json()
        assert repaired["feedback"]["status"] == "repaired"
        first, second = repaired["feedback"]["attempts"]
        assert first["rebuilt"] == ["estimate"]
        assert first["after"]["blocking"] == ["DEADLINE_STATUS"]
        assert second["rebuilt"] == ["schedule"]
        assert not second["after"]["blocking"]
        assert repaired["view"]["audit_status"] == "incomplete"
        assert len(model.requests) == 1
        assert model.requests[0].data["artifacts"] == inputs(repaired["bundle"])
        validate_bundle(repaired["bundle"])
        repeat = client.post("/karina/api/repair", json={"bundle": repaired["bundle"]}).json()
        assert repeat["feedback"]["status"] == "unchanged"
        assert inputs(repeat["bundle"]) == inputs(repaired["bundle"])


@pytest.mark.asyncio
async def test_attempt_limit_rolls_back_even_after_improvement():
    data = damaged()
    before = deepcopy(data)
    result = await service.repair_existing(data, limit=1)
    assert result["feedback"]["status"] == "limit"
    assert len(result["feedback"]["attempts"]) == 1
    assert result["view"]["audit_status"] == "failed"
    assert inputs(result["bundle"]) == inputs(before)
    assert data == before


@pytest.mark.asyncio
async def test_same_failure_is_not_retried_and_forged_audit_cannot_authorize_repair(monkeypatch):
    data = bundle()
    payload(data, "audit")["status"] = "failed"
    payload(data, "audit")["findings"].append({"code": "PACK_QUANTITY", "severity": "blocking"})
    result = await service.repair_existing(data)
    assert result["feedback"]["status"] == "unchanged"
    assert not result["feedback"]["attempts"]
    monkeypatch.setattr(feedback, "_rebuild", lambda current, stage: (deepcopy(current), [stage]))
    failed = await service.repair_existing(damaged())
    assert failed["feedback"]["status"] == "no_progress"
    assert len(failed["feedback"]["attempts"]) == 1
    assert failed["view"]["audit_status"] == "failed"


@pytest.mark.asyncio
async def test_lost_preference_and_stale_identity_block_all_changes():
    data = damaged()
    payload(data, "brief")["hard_preferences"].append("Запрет на замену отделки")
    blocked = await service.repair_existing(data)
    assert blocked["feedback"]["status"] == "design"
    assert inputs(blocked["bundle"]) == inputs(data)
    data = damaged()
    data["artifacts"][0]["revision"] += 1
    blocked = await service.repair_existing(data)
    assert blocked["feedback"]["status"] == "manual"
    assert not blocked["feedback"]["attempts"]


@pytest.mark.asyncio
async def test_delivery_fact_survives_recalculated_purchase_and_schedule():
    data = bundle()
    proc = payload(data, "procurement")
    proc["deliveries"][0]["available_on"] = "2026-11-07"
    proc["purchases"][1]["pack_count"] += 1
    result = await service.repair_existing(data)
    assert result["feedback"]["status"] == "repaired"
    assert result["feedback"]["attempts"][0]["rebuilt"] == ["procurement", "estimate", "schedule"]
    assert result["view"]["rows"][0]["start_at"].startswith("2026-11-09")
    assert result["view"]["deadline_status"] == "violated"
    assert payload(result["bundle"], "brief") == payload(data, "brief")
    assert payload(result["bundle"], "procurement")["deliveries"][0]["available_on"] == "2026-11-07"
    validate_bundle(result["bundle"])


@pytest.mark.asyncio
async def test_unrepresentable_delay_is_not_erased():
    data = bundle()
    payload(data, "procurement")["deliveries"][0]["available_on"] = "2030-01-01"
    result = await service.repair_existing(data)
    assert result["feedback"]["status"] == "invalid"
    assert inputs(result["bundle"]) == inputs(data)
    assert result["view"]["audit_status"] == "failed"


@pytest.mark.asyncio
async def test_holdout_is_disjoint_and_results_reproduce():
    assert not {row[:4] for row in ROOMS} & {row[:4] for row in RESERVED}
    assert len({row["case"] for row in manifest()}) == 160
    folder = Path(__file__).resolve().parents[2] / "evals/planning/results"
    for function, filename in ((evaluate, "holdout.json"), (evaluate_repairs, "feedback.json")):
        actual = await function()
        assert actual == json.loads((folder / filename).read_text())


def test_semantic_issue_requires_a_person_and_never_prompts_automatic_retry():
    model = FakeModel([dict(code="MISMATCH", severity="blocking", message="Нужно уточнить цвет.",
                            artifact_ids=["a-brief"], item_ids=[], owner="misha", source_ids=[])])
    with TestClient(create_app(model)) as client:
        response = client.post("/karina/api/repair", json={"bundle": damaged(), "use_model": True})
        assert response.status_code == 200
        result = response.json()
        assert result["feedback"]["status"] == "semantic"
        assert result["view"]["audit_status"] == "failed"
        assert result["bundle"]["status"] == "constraints_unresolved"
        assert len(model.requests) == 1
        assert "LLM_MISMATCH" in {f["code"] for f in result["view"]["findings"]}
