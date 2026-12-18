from copy import deepcopy
import json
from pathlib import Path

import pytest

from app.planning.service import audit_existing
from contracts.validate import validate_bundle
from evals.planning.run import metrics, run
from karina_helpers import FakeModel, bundle, payload


@pytest.mark.asyncio
@pytest.mark.parametrize("fault, code, target", [
    ("floor", "LAMINATE_QUANTITY", "floor-req"),
    ("wait", "DRYING_RULE", "paint-task"),
    ("dependency", "TECH_DEPENDENCY", "floor-task"),
    ("hours", "LABOR_RULE", "floor-task"),
    ("paint-waste", "WASTE_RULE", "paint-req"),
    ("prep", "LABOR_RULE", "prepare"),
])
async def test_independent_rules_survive_empty_model_review(fault, code, target):
    data = bundle()
    work = payload(data, "work_plan")
    if fault == "floor":
        work["requirements"][2]["base_quantity"]["value"] = "10"
        buy = payload(data, "procurement")["purchases"][2]
        buy.update(pack_count=5, amount_minor=1000000)
        buy["purchased_quantity"]["value"] = "11"
        estimate = payload(data, "estimate")
        estimate["lines"][2]["amount_minor"] = 1000000
        estimate.update(base_minor=5750000, reserve_minor=575000, total_minor=6325000)
    elif fault == "wait":
        work["tasks"][1]["wait_after_hours"] = "0"
    elif fault == "dependency":
        work["tasks"][2]["predecessor_ids"] = []
    elif fault == "hours":
        work["tasks"][2]["labor_hours"] = "1"
        schedule = payload(data, "schedule")
        schedule["finish_at"] = schedule["items"][2]["finish_at"] = "2026-10-28T10:00:00+03:00"
    elif fault == "paint-waste":
        work["requirements"][1]["waste_percent"] = "0"
    elif fault == "prep":
        work["tasks"][0]["labor_hours"] = "7"
        payload(data, "schedule")["items"][0]["finish_at"] = "2026-10-26T16:00:00+03:00"
    before = deepcopy(data)
    result = await audit_existing(data, model=FakeModel())
    assert data == before
    assert result["view"]["audit_status"] == "failed"
    errors = [f for f in result["view"]["findings"] if f["severity"] == "blocking"]
    assert [f["code"] for f in errors] == [code]
    assert target in errors[0]["item_ids"]
    assert errors[0]["owner"] == "misha"
    validate_bundle(result["bundle"])


@pytest.mark.asyncio
async def test_unknown_technology_does_not_inherit_the_project_profile():
    data = bundle()
    work = next(a for a in data["artifacts"] if a["kind"] == "work_plan")
    work["source_ids"] = ["demo-prices"]
    work["payload"]["tasks"][1]["wait_after_hours"] = "1"
    result = (await audit_existing(data))["view"]
    assert result["audit_status"] == "incomplete"
    assert "UNVERIFIED_QUANTITY_RULE" in {f["code"] for f in result["findings"]}


@pytest.mark.asyncio
async def test_replay_labels_and_match_updated_results():
    folder = Path(__file__).resolve().parents[2] / "evals/planning/results"
    baseline = json.loads((folder / "baseline-6a5912d.json").read_text())
    actual = await run()
    assert actual == json.loads((folder / "updated.json").read_text())
    assert metrics(baseline["trials"]) == baseline["metrics"]
    assert [(r["case"], r["expected"]) for r in actual["trials"]] == [
        (r["case"], r["expected"]) for r in baseline["trials"]
    ]
    assert len({r["case"] for r in actual["trials"]}) == 100
    assert actual["metrics"]["correct_code"] == 80
    assert actual["metrics"]["fp"] == 0
