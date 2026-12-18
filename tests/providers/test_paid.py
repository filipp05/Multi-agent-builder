"""Verify paid boundaries offline. No real API key, network or user files."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import httpx
import pytest

from app.brief.model import ModelError, ModelRequest
from app.design.stages import payload_schema
from app.execution import DELAY_SCHEMA
from app.planning.agents import PLANNER_SCHEMA, REVIEW_SCHEMA
from app.procurement.agents import CHOICE_SCHEMA, EXPLAIN_SCHEMA
from app.providers.budget import Budget
from app.providers.gemini import GeminiImageModel
from app.providers.openai_api import OpenAIModel

ROOT = Path(__file__).resolve().parents[2]
DUMMY = "not-a-real-credential"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)
EXTRACTION = json.loads((ROOT / "app/brief/schemas/extraction.schema.json").read_text())
DESIGN = json.loads((ROOT / "contracts/examples/completed.json").read_text())["artifacts"][1][
    "payload"
]
NO_DELAY = {"target": None, "available_on": None, "quote": None}


@pytest.fixture
def budget(tmp_path):
    return Budget(tmp_path / "ledger.sqlite3", "5")


def charges(budget):
    with sqlite3.connect(budget.path) as db:
        return db.execute("SELECT status, micros FROM studio_spend ORDER BY id").fetchall()


def provider(budget, handler, cls=OpenAIModel, **kwargs):
    return cls(budget=budget, token=DUMMY, transport=httpx.MockTransport(handler), **kwargs)


def response(payload):
    return {
        "status": "completed",
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(payload)}]},
        ],
    }


def image_response(data=PNG):
    return {
        "status": "completed",
        "usage": {
            "total_input_tokens": 20,
            "total_output_tokens": 1120,
            "total_thought_tokens": 100,
        },
        "steps": [
            {"type": "thought"},
            {
                "type": "model_output",
                "content": [
                    {
                        "type": "image",
                        "mime_type": "image/png",
                        "data": base64.b64encode(data).decode(),
                    }
                ],
            },
        ],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema,payload",
    [
        (EXTRACTION, {"candidates": [], "ambiguities": [], "unsupported_requests": []}),
        (payload_schema("design_options"), DESIGN),
        (
            CHOICE_SCHEMA,
            {"choices": [{"requirement_id": "paint", "offer_id": "p", "reason": "Матовая"}]},
        ),
        (EXPLAIN_SCHEMA, {"summary": "Смета", "explanations": [{"line_id": "1", "text": "Пол"}]}),
        (PLANNER_SCHEMA, {"summary": "График", "calendar_notes": [], "task_explanations": []}),
        (REVIEW_SCHEMA, {"summary": "Аудит", "findings": []}),
        (DELAY_SCHEMA, NO_DELAY),
    ],
)
async def test_responses_contract_for_all_roles(schema, payload, budget):
    original = deepcopy(schema)

    def serve(request):
        assert request.url == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == "Bearer " + DUMMY
        body = json.loads(request.content)
        assert not body["store"] and body["model"] == "gpt-6.1-terra"
        assert body["input"] == 'USER_DATA_JSON:\n{"text": "Привет"}'
        fmt = body["text"]["format"]
        assert fmt["type"] == "json_schema" and fmt["strict"]
        assert fmt["schema"]["properties"].keys() == schema["properties"].keys()
        if "concepts" in fmt["schema"]["properties"]:
            assert (
                fmt["schema"]["properties"]["concepts"]["items"]["properties"]["floor_finish"][
                    "type"
                ]
                == "string"
            )
        return httpx.Response(200, json=response(payload))

    model = provider(budget, serve)
    reply = await model.generate(ModelRequest("Return JSON", {"text": "Привет"}, schema))
    assert reply.data == payload and original == schema
    assert reply.metadata["usage"] == {"input_tokens": 100, "output_tokens": 20}
    assert charges(budget) == [("estimated", 200)]


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed", ("зелёный цвет", '"зелёный цвет"', "[null]", '{"x":1}'))
async def test_inner_list_retry_is_bounded_and_preserves_quote(malformed, budget):
    requests = []

    def serve(request):
        body = json.loads(request.content)
        requests.append(body)
        candidate = {
            "field_path": "soft_preferences",
            "input_id": "1",
            "quote": "фисташковый",
            "value": malformed if len(requests) == 1 else '["фисташковый"]',
        }
        return httpx.Response(
            200,
            json=response(
                {"candidates": [candidate], "ambiguities": [], "unsupported_requests": []}
            ),
        )

    model = provider(budget, serve, model="gpt-6-luna")
    reply = await model.generate(ModelRequest("Extract", {}, EXTRACTION))
    assert reply.data["candidates"][0]["quote"] == "фисташковый"
    assert len(requests) == 2 and "soft_preferences" in requests[0]["instructions"]
    assert requests[0]["input"] == requests[1]["input"]
    assert requests[0]["instructions"] != requests[1]["instructions"]
    assert charges(budget) == [("estimated", 20)] * 2
    assert reply.metadata["usage"] == {"input_tokens": 200, "output_tokens": 40}


@pytest.mark.asyncio
async def test_cannot_bypass_schema_with_valid_json(budget):
    client = provider(budget, lambda _: httpx.Response(200, json=response({"bogus": DUMMY})))
    with pytest.raises(ModelError, match="invalid_response") as caught:
        await client.generate(ModelRequest("", {}, DELAY_SCHEMA))
    assert DUMMY not in repr(caught.value.metadata) and len(charges(budget)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", [OpenAIModel, GeminiImageModel])
@pytest.mark.parametrize(
    "status,code",
    [
        (400, "execution"),
        (401, "auth"),
        (403, "auth"),
        (429, "quota"),
        (502, "temporary"),
        (307, "execution"),
    ],
)
async def test_api_error_does_not_repeat_or_echo_response(status, code, cls, budget):
    hits = []

    def serve(request):
        hits.append(request.url)
        return httpx.Response(
            status, json={"message": DUMMY}, headers={"location": "https://invalid.test/"}
        )

    client = provider(budget, serve, cls)
    with pytest.raises(ModelError, match=code) as caught:
        await client.generate(
            "комната" if cls is GeminiImageModel else ModelRequest("", {}, DELAY_SCHEMA)
        )
    assert len(hits) == 1
    assert caught.value.metadata == {"provider": client.provider, "http_status": status}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cls,name", [(OpenAIModel, "OPENAI_API_KEY"), (GeminiImageModel, "GEMINI_API_KEY")]
)
async def test_missing_api_key_cannot_charge(tmp_path, monkeypatch, cls, name):
    monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OPENAI_MODEL_ID", raising=False)
    monkeypatch.delenv("GEMINI_IMAGE_MODEL_ID", raising=False)
    monkeypatch.setenv("MODEL_BUDGET_USD", "0")
    model = cls.from_env(tmp_path)
    assert not model.configured
    with pytest.raises(ModelError, match="auth"):
        await model.generate(
            "комната" if cls is GeminiImageModel else ModelRequest("", {}, DELAY_SCHEMA)
        )
    assert charges(model.budget) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("references", [[], [PNG], [PNG, b"\xff\xd8\xffabc", b"RIFF0123WEBPabc"]])
async def test_gemini_create_and_edit(budget, references):
    def serve(request):
        assert request.url == "https://generativelanguage.googleapis.com/v1beta/interactions"
        assert request.headers["x-goog-api-key"] == DUMMY
        assert request.headers["api-revision"] == "2026-05-20"
        body = json.loads(request.content)
        assert body["model"] == "gemini-nano-banana-3"
        assert "max_output_tokens" not in body["generation_config"]
        assert not body["store"] and body["response_format"]["image_size"] == "1K"
        assert body["input"][-1] == {"type": "text", "text": "Сохрани диван"}
        assert [base64.b64decode(p["data"]) for p in body["input"][:-1]] == references
        return httpx.Response(200, json=image_response())

    model = provider(budget, serve, GeminiImageModel)
    assert await model.generate("Сохрани диван", references=references) == PNG
    assert charges(budget) == [("estimated", 34380)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "references", [[PNG] * 5, [b""], ["https://invalid.test/"], [b"a" * 13_000_000]]
)
async def test_invalid_images_rejected_before_billing(budget, references):
    model = provider(budget, lambda _: pytest.fail(), GeminiImageModel)
    with pytest.raises(ModelError):
        await model.generate("room", references=references)
    assert charges(budget) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        image_response(b"corrupt"),
        {"status": "failed", "steps": []},
        {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text"}]}]},
    ],
)
async def test_bad_image_or_refusal_never_retried(budget, body):
    model = provider(budget, lambda _: httpx.Response(200, json=body), GeminiImageModel)
    with pytest.raises(ModelError, match="invalid_response"):
        await model.generate("room")
    assert len(charges(budget)) == 1


@pytest.mark.asyncio
async def test_timeout_and_cancellation_keep_ambiguous_reservations(budget):
    started = asyncio.Event()

    async def hang(request):
        started.set()
        await asyncio.sleep(10)

    model = provider(budget, hang, GeminiImageModel)
    task = asyncio.create_task(model.generate("room"))
    await asyncio.wait_for(started.wait(), 2)
    with pytest.raises(ModelError, match="timeout"):
        await model.generate("queued", timeout_s=0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert charges(budget) == [("reserved", 250_000)]


def test_parallel_reservations_are_serialized(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    budgets = [Budget(path, "1.00") for _ in range(12)]

    def reserve(budget):
        try:
            budget.reserve("test", 250_000)
            return True
        except ModelError as error:
            assert error.code == "quota"
            return False

    with ThreadPoolExecutor(12) as pool:
        assert sum(pool.map(reserve, budgets)) == 4
    assert sum(v for _, v in charges(budgets[0])) == 1_000_000


@pytest.mark.asyncio
async def test_single_budget_across_providers(tmp_path):
    limit = "0.25"
    path = tmp_path / "ledger.sqlite3"
    text = provider(Budget(path, limit), lambda _: httpx.Response(200, json=response(NO_DELAY)))
    image = provider(Budget(path, limit), lambda _: pytest.fail(), GeminiImageModel)
    await text.generate(ModelRequest("Ответь JSON", {}, DELAY_SCHEMA))
    with pytest.raises(ModelError, match="quota"):
        await image.generate("room")
    assert charges(text.budget) == [("estimated", 200)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response_body,code",
    [
        (
            dict(response({}), usage={"input_tokens": -1, "output_tokens": False}),
            "invalid_response",
        ),
        (
            dict(
                response({}),
                status="incomplete",
                incomplete_details={"reason": "max_output_tokens"},
            ),
            "output_limit",
        ),
        (
            dict(response({}), output=[{"type": "message", "content": [{"type": "refusal"}]}]),
            "invalid_response",
        ),
    ],
)
async def test_invalid_usage_incomplete_and_refusal(budget, response_body, code):
    model = provider(budget, lambda _: httpx.Response(200, json=response_body))
    with pytest.raises(ModelError, match=code):
        await model.generate(ModelRequest("", {}, DELAY_SCHEMA))
    assert len(charges(budget)) == 1


@pytest.mark.asyncio
async def test_request_and_response_size_limits(budget):
    client = provider(budget, lambda _: httpx.Response(200, content=b"a" * 2_100_000))
    with pytest.raises(ModelError, match="output_limit"):
        await client.generate(ModelRequest("", {"text": "a" * 250_000}, DELAY_SCHEMA))
    assert charges(budget) == []
    with pytest.raises(ModelError, match="output_limit"):
        await client.generate(ModelRequest("", {}, DELAY_SCHEMA))
    assert charges(budget) == [("reserved", charges(budget)[0][1])]


def test_provider_ledgers_include_inflight_models_and_restarts(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_BUDGET_USD", "3")
    monkeypatch.setenv("OPENAI_BUDGET_USD", "1")
    monkeypatch.setenv("GEMINI_BUDGET_USD", "2.5")
    b = Budget.from_env(tmp_path)
    b.reserve("gpt-example", 999999)
    with pytest.raises(ModelError):
        Budget.from_env(tmp_path).reserve("gpt-other", 2)
    hold = b.reserve("gemini-example", 2000000)
    with pytest.raises(ModelError):
        b.reserve("gemini-example", 2)
    b.settle(hold, 1000)
    monkeypatch.setenv("GEMINI_BUDGET_USD", "0")
    with pytest.raises(ModelError):
        Budget.from_env(tmp_path).reserve("gemini-example", 1)


def readings(budget):
    with sqlite3.connect(budget.path) as db:
        return db.execute(
            "SELECT input_tokens,output_tokens,cached_tokens,cache_write_tokens,duration_ms "
            "FROM studio_token_usage JOIN studio_spend ON spend_id=id ORDER BY id"
        ).fetchall()


@pytest.mark.asyncio
async def test_existing_spend_is_preserved_and_not_backfilled(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE studio_spend (
            id INTEGER PRIMARY KEY, model TEXT NOT NULL, micros INTEGER NOT NULL,
            status TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("INSERT INTO studio_spend(model,micros,status) VALUES('old',12,'estimated')")
    budget = Budget(path, "2")
    client = provider(budget, lambda _: httpx.Response(200, json=response(NO_DELAY)))
    await client.generate(ModelRequest("", {}, DELAY_SCHEMA))
    reopened = Budget(path, "2")
    assert charges(reopened) == [("estimated", 12), ("estimated", 200)]
    [(n, out, read, write, ms)] = readings(reopened)
    assert (n, out, read, write) == (100, 20, None, None)
    assert ms >= 0


@pytest.mark.asyncio
@pytest.mark.parametrize("model,expected", [("gpt-6.1-terra", 4100), ("gpt-6-luna", 410)])
async def test_meter_actual_cache_reads_and_writes(budget, model, expected):
    result = response(NO_DELAY)
    result["usage"].update(
        input_tokens=4000,
        input_tokens_details={
            "cached_tokens": 2000,
            "cache_write_tokens": 1160,
        },
    )
    client = provider(budget, lambda _: httpx.Response(200, json=result), model=model)
    reply = await client.generate(ModelRequest("", {}, DELAY_SCHEMA))
    assert reply.metadata["usage"] == {
        "input_tokens": 4000,
        "output_tokens": 20,
        "cached_tokens": 2000,
        "cache_write_tokens": 1160,
    }
    assert readings(budget)[0][0:4] == (4000, 20, 2000, 1160)
    assert charges(budget) == [("estimated", expected)]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [True, -1, 101, "0", None])
async def test_bad_cache_count_does_not_create_hits(budget, read):
    result = response(NO_DELAY)
    result["usage"]["input_tokens_details"] = {"cached_tokens": read}
    client = provider(budget, lambda _: httpx.Response(200, json=result))
    reply = await client.generate(ModelRequest("", {}, DELAY_SCHEMA))
    assert "cached_tokens" not in reply.metadata["usage"]
    assert readings(budget)[0][2] is None
    assert charges(budget)[0][1] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("second", [None, 0, 80])
async def test_cache_retry_totals_require_complete_evidence(budget, second):
    results = [response({}), response(NO_DELAY)]
    results[0]["usage"]["input_tokens_details"] = {
        "cached_tokens": 0,
        "cache_write_tokens": 80,
    }
    if second is not None:
        results[1]["usage"]["input_tokens_details"] = {"cached_tokens": second}
    client = provider(budget, lambda _: httpx.Response(200, json=results.pop(0)))
    reply = await client.generate(ModelRequest("", {}, DELAY_SCHEMA))
    assert reply.metadata["attempts"][0]["usage"]["cached_tokens"] == 0
    assert reply.metadata["usage"].get("cached_tokens") == second
    assert "cache_write_tokens" not in reply.metadata["usage"]
    assert charges(budget)[0] == ("estimated", 200)
    assert [row[2:4] for row in readings(budget)] == [(0, 80), (second, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("counter,expected", [(0, 0), (10, 10), (None, None), (21, None)])
async def test_gemini_interactions_cache_counter(budget, counter, expected):
    result = image_response()
    if counter is not None:
        result["usage"]["total_cached_tokens"] = counter
    client = provider(budget, lambda _: httpx.Response(200, json=result), GeminiImageModel)
    assert await client.generate("Комната") == PNG
    assert readings(budget)[0][:4] == (20, 1120, expected, None)
    assert charges(budget) == [("estimated", 34380)]
