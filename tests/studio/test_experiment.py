"""Matched experiment tests. All model calls are local MockTransport responses."""

import json
import sys

import httpx
import pytest

from app.brief.model import ModelError
from app.providers.budget import Budget
from app.providers.openai_api import OpenAIModel
from evals.studio import run

DATA = {
    "budget_minor": 1000,
    "deadline": "2026-10-30",
    "preferred": "accent",
    "table": [
        ["B01", "calm", 600, "2026-10-29"],
        ["B02", "accent", 900, "2026-10-30"],
        ["B03", "accent", 1000, "2026-10-25"],
        ["B04", "accent", 800, "2026-10-31"],
        ["B05", "accent", 900, "2026-10-28"],
        ["B06", "accent", 900, "2026-10-28"],
        ["B07", "accent", 1001, "2026-10-25"],
    ],
}


@pytest.fixture
def budget(tmp_path):
    return Budget(tmp_path / "ledger.sqlite3", "1")


async def fixture(_):
    return DATA


@pytest.mark.asyncio
async def test_real_cases():
    cases = run.case_list()
    assert len({c["id"] for c in cases}) == 6
    normal = await run.prepare(cases[0])
    assert len(normal["table"]) == 54
    assert run.oracle(normal)[1] == {"B03"}
    missing = await run.prepare(cases[-1])
    assert not missing["table"] and run.oracle(missing)[1] == {"clarify"}


@pytest.mark.parametrize(
    "changes,allowed,best",
    [
        ({}, {"B01", "B02", "B03", "B05", "B06"}, {"B05", "B06"}),
        ({"deadline": "2026-10-25"}, {"B03"}, {"B03"}),
        ({"budget_minor": 600}, {"B01"}, {"B01"}),
        ({"budget_minor": 599}, {"adjust"}, {"adjust"}),
        ({"table": []}, {"clarify"}, {"clarify"}),
    ],
)
def test_rank_limits_inclusive_ties_and_missing(changes, allowed, best):
    assert run.oracle(DATA | changes) == (allowed, best)


def test_same_tools_role_context_and_no_oracle_leak():
    draft = {"choice": "B04", "note": "my private rationale"}
    single = run.request(DATA, "single", draft)
    team = run.request(DATA, "team", draft)
    assert single.data.pop("your_previous_note") == draft["note"]
    assert team.data == single.data
    assert team.schema == single.schema
    assert team.timeout_s == single.timeout_s == 120
    assert team.data["check"] == {"budget_ok": True, "deadline_ok": False}
    assert "oracle" not in team.data and "best" not in team.data
    assert draft["note"] not in json.dumps(team.data)
    assert run.REVIEWER in team.instruction and run.GENERAL in single.instruction
    assert run.RULES in single.instruction and run.RULES in team.instruction


def factory(handler):
    def make(allowance):
        return OpenAIModel(
            budget=allowance,
            token="offline-test-key",
            transport=httpx.MockTransport(handler),
        )

    return make


def reply(choice):
    return httpx.Response(
        200,
        json={
            "status": "completed",
            "usage": {"input_tokens": 100, "output_tokens": 20},
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {"choice": choice, "note": "offline-reason"}
                            ),
                        }
                    ],
                }
            ],
        },
    )


@pytest.mark.asyncio
async def test_matched_pair_order_spend_and_no_text(monkeypatch, budget):
    monkeypatch.setattr(run, "prepare", fixture)
    calls = []

    def answer(request):
        body = json.loads(request.content)
        assert not body["store"] and body["max_output_tokens"] == run.TOKENS
        calls.append(body["instructions"])
        return reply("B05" if run.REVIEWER in calls[-1] else "B01")

    report = await run.experiment(
        2, 2, "gpt-6.1-terra", budget, factory(answer), lambda _: None
    )
    assert report["complete"] and report["planned_pairs"] == 4
    assert [pair["order"][0] for pair in report["pairs"]] == [
        "single",
        "team",
        "team",
        "single",
    ]
    assert len(calls) == 16 and run.remaining(budget) == 1_000_000 - 16 * 200
    assert (
        report["summary"]["team"]["corrected"]
        == report["summary"]["team"]["optimal"]
        == 4
    )
    assert report["summary"]["single"]["admissible"] == 4
    assert report["summary"]["paired_optimal"]["team_only"] == 4
    for arm in run.ARMS:
        assert report["summary"][arm]["calls"] == 8
        assert report["summary"][arm]["charged_or_reserved_micros"] == 1600
        assert report["summary"][arm]["input_tokens"] == 800
    assert "offline-" not in json.dumps(report)


@pytest.mark.asyncio
async def test_no_unpaired_spend_at_limit(budget):
    budget.reserve("previous", budget.limit - 2 * run.ARM_MICROS + 1)
    report = await run.experiment(
        1, 1, "gpt-6.1-terra", budget, lambda _: pytest.fail(), lambda _: None
    )
    assert report["stop"] == "insufficient_pair_budget" and not report["pairs"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected", [(401, "auth"), (429, "quota"), (200, "invalid_response")]
)
async def test_failures_count_and_no_retry(monkeypatch, budget, status, expected):
    monkeypatch.setattr(run, "prepare", fixture)
    calls = []

    def answer(request):
        calls.append(1)
        return (
            reply("invented")
            if status == 200
            else httpx.Response(status, text="never echo")
        )

    report = await run.experiment(
        1, 1, "gpt-6.1-terra", budget, factory(answer), lambda _: None
    )
    assert report["summary"]["paired_optimal"]["errors"] == 1
    assert len(calls) == 2 and "never echo" not in json.dumps(report)
    for arm in run.ARMS:
        assert report["pairs"][0][arm]["error"] == expected
        assert report["summary"][arm]["optimal"] == 0


def test_equal_arm_caps_and_attempt_ceiling(budget):
    allowance = run.Allowance(budget)
    allowance.turn = 1
    rid = allowance.reserve("m", run.ARM_MICROS)
    allowance.settle(rid, 1)
    with pytest.raises(ModelError, match="invalid_response"):
        allowance.reserve("m", 1)
    allowance.turn = 2
    with pytest.raises(ModelError, match="quota"):
        allowance.reserve("m", 1)


def test_no_live_without_opt_in(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["run", "--output", str(tmp_path / "out.json")])
    with pytest.raises(SystemExit):
        run.main()
    assert not (tmp_path / "out.json").exists()
