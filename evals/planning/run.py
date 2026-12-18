"""Offline checks with one labelled fault per plan and matched negative controls."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from app.basket_revision import documents
from app.concept_preview import with_concept
from app.planning.service import audit_existing
from app.procurement.service import example_choices
from evals.brief.tradeoffs import calculate
from evals.renovation.run import fixture

# Width, length, height, openings, daily shift, first day.
ROOMS = [
    ("4", "5", "2.7", "4", 8, "2026-10-26"),
    ("3", "3", "2.5", "2", 6, "2026-10-30"),
    ("3.5", "4.5", "2.6", "0", 10, "2026-10-29"),
    ("5", "5", "3", "0", 4, "2026-10-31"),
    ("2.8", "5.5", "2.75", "3.5", 7, "2026-11-02"),
]
EXPECTED = {
    "original": None, "tight_deadline": None,
    "floor": "LAMINATE_QUANTITY", "drying": "DRYING_RULE",
    "dependency": "TECH_DEPENDENCY", "hours": "LABOR_RULE",
    "waste": "WASTE_RULE", "paint": "PAINT_QUANTITY",
    "total": "TOTALS", "overlap": "CREW_OVERLAP",
}


async def cases():
    for index, (width, length, height, openings, shift, start) in enumerate(ROOMS):
        base = fixture(dict(start_date=start, deadline="2026-12-01", budget_minor=12_000_000))
        brief = documents(base)["brief"]
        brief["room"].update(width_m=width, length_m=length, height_m=height, openings_m2=openings)
        brief["calendar"]["hours_per_day"] = shift
        for concept in ("calm", "accent"):
            source = with_concept(base, concept)
            for name, expected in EXPECTED.items():
                branch = deepcopy(source)
                docs = documents(branch)
                work = docs["work_plan"]
                tasks = {t["id"]: t for t in work["tasks"]}
                needs = {r["category"]: r for r in work["requirements"]}
                if name == "floor":
                    needs["laminate"]["base_quantity"]["value"] = "10"
                elif name == "drying":
                    tasks["paint-task"]["wait_after_hours"] = "0"
                elif name == "dependency":
                    tasks["floor-task"]["predecessor_ids"] = []
                elif name == "hours":
                    tasks["floor-task"]["labor_hours"] = "1"
                elif name == "waste":
                    needs["laminate"]["waste_percent"] = "0"
                elif name == "paint":
                    needs["paint"]["base_quantity"]["value"] = "1"
                elif name == "tight_deadline":
                    docs["brief"]["deadline"] = start

                # Reprice and reschedule even a corrupted upstream work plan.
                bundle = await calculate(branch, example_choices())
                docs = documents(bundle)
                if name == "total":
                    docs["estimate"]["total_minor"] -= 1
                elif name == "overlap":
                    first, second, *_ = docs["schedule"]["items"]
                    second.update(start_at=first["start_at"], finish_at=first["finish_at"])
                yield f"{index+1}/{concept}/{name}", expected, bundle


def metrics(rows):
    counts = Counter()
    for row in rows:
        positive = row["expected"] is not None
        flagged = bool(row["blocking"])
        counts[("tp" if flagged else "fn") if positive else ("fp" if flagged else "tn")] += 1
    tp, fp, tn, fn = (counts[k] for k in ("tp", "fp", "tn", "fn"))

    def ratio(a, b):
        return round(a / b, 4) if b else None

    return dict(cases=len(rows), tp=tp, fp=fp, tn=tn, fn=fn,
                precision=ratio(tp, tp+fp), recall=ratio(tp, tp+fn),
                f1=ratio(2*tp, 2*tp+fp+fn), false_positive_rate=ratio(fp, fp+tn),
                correct_code=sum(row["expected"] in row["blocking"] for row in rows if row["expected"]))


async def run():
    rows = []
    async for name, expected, bundle in cases():
        view = (await audit_existing(bundle))["view"]
        codes = sorted({f["code"] for f in view["findings"] if f["severity"] == "blocking"})
        rows.append(dict(case=name, expected=expected, blocking=codes))
    return {"metrics": metrics(rows), "trials": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run())
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(result["metrics"])
