"""Matched two-turn procurement experiment. No model or billing without --live."""

import argparse
import asyncio
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from app.basket_revision import baskets, documents, limits
from app.brief.model import ModelError, ModelRequest
from app.concept_preview import with_concept
from app.plan_tradeoffs import checked_preview, local_end_day
from app.providers.budget import Budget
from app.providers.openai_api import OpenAIModel, RATES
from contracts.validate import validate_bundle
from evals.renovation.run import DATA, fixture


CASES = (
    "accent-affordable",
    "tight-budget",
    "tight-deadline",
    "late-start",
    "cannot-afford",
    "no-confirmed-delivery",
)
ARMS = ("single", "team")
TIMEOUT = 120
TOKENS = 1536
ARM_MICROS = 80_000
LEDGER_USD = "1"
RULES = """Выбери один предварительный вариант для согласования из таблицы.
Колонки: ID корзины, концепция, сумма в копейках со всеми расходами, дата завершения включительно.
Варианты проверены инструментами закупки, сметы, календаря и аудита. Это учебная оценка.
Нельзя превышать budget_minor и deadline. Среди допустимых сначала предпочти preferred,
затем минимальную сумму, затем самую раннюю дату. При полном равенстве допустим любой из них.
Когда нет ни одной подтверждённой корзины, выбери clarify. Когда корзины есть, но ни одна
не укладывается в ограничения, выбери adjust. Иначе выбери ID. Не меняй условия сам.
В note дай краткое обоснование для пользователя, до 150 символов."""
GENERAL = (
    "Ты единый агент, отвечающий за подбор и независимую перепроверку своего плана."
)
BUYER = "Ты снабженец. Подбери корзину и концепцию и передай выбор контролёру."
REVIEWER = "Ты независимый контролёр. Проверь предложенный снабженцем выбор."
REVIEW = "Пересмотри черновик с нуля по исходной таблице и проверке. Исправь ошибку или сохрани выбор."


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def case_list():
    cases = {item["id"]: item for item in json.loads((DATA / "cases.json").read_text())}
    return [cases[key] for key in CASES]


async def prepare(case):
    bundle = fixture(case)
    brief = documents(bundle)["brief"]
    rows = []
    for concept in ("calm", "accent"):
        branch = with_concept(bundle, concept)
        async for candidate in baskets(branch):
            proof = await checked_preview(branch, {}, candidate.choices)
            validate_bundle(proof)
            facts = documents(proof)
            if facts["audit"]["status"] == "failed":
                continue
            total = facts["estimate"]["total_minor"]
            day = local_end_day(facts["schedule"]["finish_at"], brief)
            fits = total <= brief["budget_minor"] and day <= brief["deadline"]
            if fits != (limits(proof) == (0, 0)):
                raise ValueError("Inconsistent preview")
            rows.append((digest([concept, candidate.choices]), concept, total, day))
    # Stable, opaque IDs and ordering. Never sort options by objective value.
    return {
        "preferred": case["preferred"],
        "budget_minor": brief["budget_minor"],
        "deadline": brief["deadline"],
        "table": [[f"B{i:02d}", *row[1:]] for i, row in enumerate(sorted(rows), 1)],
    }


def oracle(data):
    feasible = {
        key: (concept != data["preferred"], price, day)
        for key, concept, price, day in data["table"]
        if price <= data["budget_minor"] and day <= data["deadline"]
    }
    if not feasible:
        outcome = "adjust" if data["table"] else "clarify"
        return {outcome}, {outcome}
    best = min(feasible.values())
    return set(feasible), {key for key, score in feasible.items() if score == best}


def check(data, key):
    # The auditor reports hard constraints only. Keep the optimum and preference score hidden.
    for ref, _, price, day in data["table"]:
        if ref == key:
            return {
                "budget_ok": price <= data["budget_minor"],
                "deadline_ok": day <= data["deadline"],
            }
    return {"no_basket_selected": True}


def request(data, arm, draft=None):
    role = GENERAL if arm == "single" else (BUYER if draft is None else REVIEWER)
    payload = deepcopy(data)
    if draft is not None:
        role += "\n" + REVIEW
        payload["draft_choice"] = draft["choice"]
        payload["check"] = check(data, draft["choice"])
        if arm == "single":
            payload["your_previous_note"] = draft["note"][:200]
    keys = [row[0] for row in data["table"]] + ["adjust", "clarify"]
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["choice", "note"],
        "properties": {
            "choice": {"type": "string", "enum": keys},
            "note": {"type": "string"},
        },
    }
    return ModelRequest(role + "\n" + RULES, payload, schema, TIMEOUT)


class Allowance:
    """One HTTP attempt per turn, with the same conservative cap on either side."""

    def __init__(self, budget):
        self.budget = budget
        self.left = ARM_MICROS
        self.calls = 0
        self.charges = {}
        self.turn = 0

    def reserve(self, model, amount):
        if self.calls >= self.turn:
            raise ModelError("invalid_response")
        if amount > self.left:
            raise ModelError("quota")
        rid = self.budget.reserve(model, amount)
        self.calls += 1
        self.left -= amount
        self.charges[rid] = amount
        return rid

    def settle(self, rid, amount):
        self.budget.settle(rid, amount)
        self.charges[rid] = amount


def remaining(budget):
    with closing(sqlite3.connect(budget.path)) as db:
        return (
            budget.limit
            - db.execute("SELECT coalesce(sum(micros),0) FROM studio_spend").fetchone()[
                0
            ]
        )


async def trial(data, arm, model, allowance):
    possible, best = oracle(data)
    stats = {
        "input_tokens": 0,
        "output_tokens": 0,
        "draft": None,
        "final": None,
        "error": None,
    }
    started = time.monotonic()
    draft = None
    try:
        async with asyncio.timeout(TIMEOUT):
            for turn, key in enumerate(("draft", "final"), 1):
                allowance.turn = turn
                req = request(data, arm, draft)
                reply = await model.generate(req)
                for counter in ("input_tokens", "output_tokens"):
                    stats[counter] += reply.metadata["usage"][counter]
                draft = reply.data
                choice = draft["choice"]
                if choice not in req.schema["properties"]["choice"]["enum"]:
                    raise ModelError("invalid_response")
                stats[key] = choice
    except TimeoutError:
        stats["error"] = "timeout"
    except ModelError as exc:
        stats["error"] = (
            exc.code
            if exc.code
            in {
                "auth",
                "quota",
                "timeout",
                "invalid_response",
                "output_limit",
                "temporary",
                "execution",
            }
            else "model_error"
        )
    stats.update(
        wall_ms=round(1000 * (time.monotonic() - started)),
        calls=allowance.calls,
        charged_or_reserved_micros=sum(allowance.charges.values()),
        draft_optimal=stats["draft"] in best,
        optimal=stats["final"] in best,
        admissible=stats["final"] in possible,
    )
    return stats


def summary(pairs):
    result = {}
    for arm in ARMS:
        entries = [pair[arm] for pair in pairs]
        fields = (
            "draft_optimal",
            "admissible",
            "optimal",
            "calls",
            "input_tokens",
            "output_tokens",
            "wall_ms",
            "charged_or_reserved_micros",
        )
        result[arm] = {key: sum(row[key] for row in entries) for key in fields}
        result[arm].update(
            errors=sum(bool(row["error"]) for row in entries),
            corrected=sum(
                not row["draft_optimal"] and row["optimal"] for row in entries
            ),
            regressed=sum(
                row["draft_optimal"] and not row["optimal"] for row in entries
            ),
        )
    result["paired_optimal"] = {
        key: 0 for key in ("single_only", "team_only", "both", "neither", "errors")
    }
    for pair in pairs:
        winners = [arm for arm in ARMS if pair[arm]["optimal"]]
        outcome = (
            "errors"
            if any(pair[arm]["error"] for arm in ARMS)
            else "both"
            if len(winners) == 2
            else winners[0] + "_only"
            if winners
            else "neither"
        )
        result["paired_optimal"][outcome] += 1
    return result


async def experiment(count, repeats, model_id, budget, factory, save):
    report = {
        "version": 1,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "model": model_id,
        "protocol_sha256": digest(Path(__file__).read_text()),
        "max_output_tokens_per_turn": TOKENS,
        "arm_timeout_s": TIMEOUT,
        "arm_reservation_micros": ARM_MICROS,
        "ledger_limit_micros": budget.limit,
        "planned_pairs": count * repeats,
        "pairs": [],
        "complete": False,
    }
    selected = case_list()[:count]
    tables = {}
    for repeat in range(repeats):
        for index, case in enumerate(selected):
            if remaining(budget) < 2 * ARM_MICROS:
                report["stop"] = "insufficient_pair_budget"
                save(report)
                return report
            if index not in tables:
                tables[index] = await prepare(case)
            data = tables[index]
            order = ARMS if (repeat + index) % 2 == 0 else ARMS[::-1]
            pair = {
                "case": case["id"],
                "repeat": repeat + 1,
                "order": list(order),
                "input_sha256": digest(data),
                "basket_count": len(data["table"]),
                "oracle": sorted(oracle(data)[1]),
            }
            for arm in order:
                allowance = Allowance(budget)
                model = factory(allowance)
                model.max_tokens = TOKENS
                pair[arm] = await trial(data, arm, model, allowance)
            report["pairs"].append(pair)
            report["summary"] = summary(report["pairs"])
            if any(
                pair[arm]["error"] in {"auth", "quota", "execution"} for arm in ARMS
            ):
                report["stop"] = "provider_error"
                save(report)
                return report
            save(report)
    report["complete"] = True
    save(report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--pairs", type=int, choices=range(1, 7), default=1)
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--model", choices=sorted(RATES), default="gpt-6.1-terra")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--ledger", type=Path, default=Path("/tmp/studio-experiment.sqlite3")
    )
    args = parser.parse_args()
    token = os.environ.get("OPENAI_API_KEY", "").strip()
    if not token:
        parser.error("OPENAI_API_KEY required")
    budget = Budget(args.ledger, LEDGER_USD)

    def factory(allowance):
        return OpenAIModel(budget=allowance, model=args.model, token=token)

    with args.output.open("x", encoding="utf-8") as out:

        def save(report):
            out.seek(0)
            json.dump(report, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.truncate()
            out.flush()

        result = asyncio.run(
            experiment(args.pairs, args.repeats, args.model, budget, factory, save)
        )
    print(json.dumps({key: value for key, value in result.items() if key != "pairs"}))
    if not result["complete"] or any(result["summary"][arm]["errors"] for arm in ARMS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
