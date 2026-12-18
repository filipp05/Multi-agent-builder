"""Inject a single upstream defect after the user has selected a concept."""
from uuid import uuid4

from fastapi.testclient import TestClient

from app import pipeline
from app.basket_revision import documents
from app.main import create_app
from contracts.validate import validate_bundle
from test_integration_repairs import confirmed, settled
from test_mvp import Model
from test_plan_tradeoffs import ACTIVE


def test_repaired_snapshot_view_logs_and_history_survive_restart(monkeypatch, tmp_path):
    factory = pipeline.work_plan_handler

    def corrupt_once():
        def handler(context):
            result, doc = factory()(context)
            doc["payload"]["requirements"][2]["base_quantity"]["value"] = "10"
            return result, doc
        return handler

    model = Model()
    with TestClient(create_app(data_dir=tmp_path, model=model)) as client:
        brief = confirmed(client, 20_000_000)
        url = "/api/projects/" + brief["project_id"] + "/plan"
        body = dict(action_id=uuid4().hex, expected_version=brief["state_version"])
        assert client.post(url, json=body).status_code == 202
        design = settled(client, url, ACTIVE)
        monkeypatch.setattr(pipeline, "work_plan_handler", corrupt_once)
        body.update(action_id=uuid4().hex, expected_run=design["run_id"], concept_id="calm")
        assert client.post(url, json=body).status_code == 202
        state = settled(client, url, ACTIVE)
        feedback, = state["feedback"]
        assert feedback["status"] == "repaired"
        assert feedback["attempts"][0]["stage"] == "work_plan"
        attempt, = state["basket_attempts"]
        old = documents(attempt["before_repair"])
        new = documents(state["bundle"])
        assert old["audit"]["status"] == "failed"
        assert new["audit"]["status"] == "incomplete"
        assert old["estimate"]["total_minor"] < new["estimate"]["total_minor"]
        assert new["brief"] == old["brief"] == brief["artifact"]["payload"]
        assert new["estimate"]["total_minor"] == state["purchases"]["total_minor"] == attempt["total_minor"]
        assert state["estimate_explanation"] is None
        assert state["bundle"] == attempt["bundle"]
        assert sum("findings" in r.schema["properties"] for r in model.calls) == 1
        assert sum("task_explanations" in r.schema["properties"] for r in model.calls) == 1
        validate_bundle(state["bundle"])
        calls = len(model.calls)
        assert client.post(url, json=body).json()["run_id"] == state["run_id"]
        assert len(model.calls) == calls
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as client:
        restored = client.get(url).json()
        assert restored["feedback"] == state["feedback"]
        assert restored["basket_attempts"] == state["basket_attempts"]
