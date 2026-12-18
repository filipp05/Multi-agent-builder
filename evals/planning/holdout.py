"""Reproduce the fixed evaluation. Never infer expected codes from an audit."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from app.basket_revision import documents
from app.planning.service import audit_existing, repair_existing
from app.planning.studio_audit import audit_variant
from contracts.validate import validate_bundle
from evals.planning.holdout_data import cases, digest
from evals.planning.run import metrics

MANIFEST = Path(__file__).with_name("holdout.jsonl")
FROZEN = "632e96508a4a119272839c0f3e126e69547427c7c5d82e4649c8f9ed17e6dab2"


def manifest():
    rows = [json.loads(line) for line in MANIFEST.read_text().splitlines()]
    if digest(rows) != FROZEN:
        raise ValueError("Разметка или контрольные суммы holdout изменены")
    return rows


async def verified_cases():
    pending = {row["case"]: row for row in manifest()}
    async for name, labels, item in cases():
        row = pending.pop(name, None)
        if not row or labels != row["expected"] or digest(item) != row["sha256"]:
            raise ValueError(f"Вход или разметка изменились — {name}")
        yield name, labels, item
    if pending:
        raise ValueError(f"Пропущено случаев — {len(pending)}")


def score(rows):
    # Binary detection and individual labelled faults are different measurements.
    binary = metrics([dict(expected="error" if r["expected"] else None,
                           blocking=r["blocking"]) for r in rows])
    binary.pop("correct_code")
    expected = sum(len(r["expected"]) for r in rows)
    found = sum(len(set(r["expected"]) & set(r["blocking"])) for r in rows)
    return dict(**binary, expected_codes=expected, found_codes=found)


async def evaluate():
    rows = []
    async for name, labels, item in verified_cases():
        if name.startswith("plan/"):
            findings = (await audit_existing(item))["view"]["findings"]
        else:
            findings = audit_variant(**item, selected=True)["findings"]
        codes = sorted({f["code"] for f in findings if f["severity"] == "blocking"})
        rows.append(dict(case=name, expected=labels, blocking=codes))
    return dict(manifest=FROZEN, metrics={kind: score([r for r in rows if r["case"].startswith(kind)])
                                        for kind in ("plan", "studio")}, trials=rows)


async def evaluate_repairs():
    rows = []
    for_review = ("brief", "design_options", "design_selection")
    async for name, labels, item in verified_cases():
        if not name.startswith("plan/"):
            continue
        original = deepcopy(item)
        review = await repair_existing(item)
        feedback = review["feedback"]
        bundle = review["bundle"]
        before, after = documents(original), documents(bundle)
        protected = (item == original and original["offers"] == bundle["offers"]
                     and all(before[k] == after[k] for k in for_review))
        def choices(docs):
            return sorted((p["requirement_id"], p["offer_id"]) for p in docs["procurement"]["purchases"])
        if not protected or choices(before) != choices(after):
            raise ValueError(f"Изменены защищённые поля — {name}")
        if feedback["status"] == "repaired":
            validate_bundle(bundle)
            if any(f["severity"] == "blocking" for f in review["view"]["findings"]):
                raise ValueError(f"Ошибочное исправление — {name}")
        elif [a for a in bundle["artifacts"] if a["kind"] != "audit"] != original["artifacts"]:
            raise ValueError(f"Изменён исходный план — {name}")
        rows.append(dict(case=name, faulty=bool(labels), status=feedback["status"],
                         stages=[s["stage"] for s in feedback["attempts"]],
                         audit=review["view"]["audit_status"]))
    stats = {kind: dict(Counter(r["status"] for r in rows if r["faulty"] == faulty))
             for kind, faulty in (("faulty", True), ("controls", False))}
    return dict(manifest=FROZEN, metrics=stats, trials=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    result = asyncio.run(evaluate_repairs() if args.repair else evaluate())
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(result["metrics"])
