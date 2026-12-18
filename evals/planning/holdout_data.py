"""Fixed unseen inputs. Labels are kept separate from the objects submitted for review."""
from copy import deepcopy
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path

from app.basket_revision import documents
from app.concept_preview import with_concept
from evals.brief.tradeoffs import calculate
from evals.renovation.run import fixture

# length, width, height, openings, start hour, shift, weekdays
ROOMS = [
    ("6.25", "4", "2.8", "1.25", 16, 8, [0, 2, 4, 6]),
    ("2.25", "3.75", "2.45", "0.5", 6, 3, [1, 3, 5]),
    ("3.6", "5.25", "2.9", "2.75", 12, 12, [0, 1, 2, 3, 4, 5]),
    ("4.1", "4.1", "3.1", "0", 8, 1, [1, 4, 6]),
    ("2.2", "7.4", "2.55", "5.5", 0, 9, [2, 3, 4]),
    ("4.25", "5.8", "3", "0.3", 9, 5, [0, 1, 5, 6]),
    ("2.95", "4.8", "2.65", "1.1", 13, 11, [0, 3, 6]),
    ("3.05", "6.1", "2.4", "1.75", 7, 2, [0, 1, 2, 3, 4, 5, 6]),
]
PLAN_CASES = {
    "calendar": [],
    "unknown_supplier": [],
    "technology": ["LABOR_RULE", "WASTE_RULE"],
    "packs_and_reserve": ["PACK_QUANTITY", "RESERVE_RULE"],
    "missing_and_status": ["MISSING_LINE", "DEADLINE_STATUS"],
    "delayed": ["BEFORE_DELIVERY"],
    "price": ["PURCHASE_PRICE"],
    "lost_wish": ["LOST_PREFERENCE"],
}
STUDIO_CASES = {
    "combined": [], "draft": [], "delayed_floor": [],
    "collision": ["CREW_OVERLAP"], "cut_wait": ["DRYING_RULE", "QUOTE_TIME"],
    "lost_job": ["SCHEDULE_COVERAGE"], "cost": ["QUOTE_TOTAL", "APARTMENT_TOTAL"],
    "invented_finish": ["SCHEDULE_TOTAL"],
}


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def branch(i, concept):
    length, width, height, openings, hour, shift, weekdays = ROOMS[i]
    start = date(2027, 1, 3) + timedelta(days=9*i)
    base = fixture(dict(start_date=str(start), deadline=str(start + timedelta(days=20)),
                        budget_minor=6_000_000 + i*500_000))
    brief = documents(base)["brief"]
    brief["room"].update(length_m=length, width_m=width, height_m=height, openings_m2=openings)
    brief["calendar"].update(day_start_hour=hour, hours_per_day=shift, work_weekdays=weekdays)
    return with_concept(base, concept)


async def plan_case(i, concept, name):
    base = branch(i, concept)
    choices = {"prep-req": "primer-s2", "floor-req": "floor-s1-oak",
               "paint-req": "paint-s3" if name == "unknown_supplier" else "paint-s1-matte"}
    work = documents(base)["work_plan"]
    if name == "technology":
        work["tasks"][0]["labor_hours"] = "6.25"
        work["requirements"][1]["waste_percent"] = "19"
    data = await calculate(base, choices)
    # Discard the generating system's verdict. Normalize random document identifiers only.
    data["artifacts"] = [a for a in data["artifacts"] if a["kind"] != "audit"]
    data.pop("status", None)
    ids = {a["artifact_id"]: "test-" + a["kind"] for a in data["artifacts"]}
    for a in data["artifacts"]:
        a["artifact_id"] = ids[a["artifact_id"]]
        a["input_artifact_ids"] = [ids[x] for x in a["input_artifact_ids"]]
    docs = documents(data)
    proc, est, sch = (docs[k] for k in ("procurement", "estimate", "schedule"))
    if name == "packs_and_reserve":
        proc["purchases"][1]["pack_count"] += 2
        est["reserve_percent"] = "4"
    elif name == "missing_and_status":
        est["lines"].pop(2)
        sch["deadline_status"] = "unknown"
    elif name == "delayed":
        proc["deliveries"][0]["available_on"] = "2027-07-14"
    elif name == "price":
        proc["purchases"][0]["unit_price_minor"] += 3700
    elif name == "lost_wish":
        docs["brief"]["hard_preferences"].append("Только подтверждённое матовое покрытие")
    return data


def studio_case(snapshot, name):
    rooms = deepcopy(snapshot["rooms"])
    source = name if name in ("delayed_floor", "draft") else "combined"
    variant = deepcopy(snapshot["variants"][source])
    if name == "draft":
        rooms.append(dict(id="c", name="Черновик", plan=None))
    elif name == "delayed_floor":
        rooms[0]["delays"] = {"floor-req": "2027-06-01"}
    slots = variant["schedule"]["items"]
    if name == "collision":
        next(t for t in slots if t["room_id"] != slots[0]["room_id"])["start_at"] = slots[0]["start_at"]
    elif name == "cut_wait":
        paper = next(t for t in slots if t["task_id"] == "wallpaper-task" and t["room_id"] == "calm")
        paper.update(wait_minutes=5, ready_at=paper["finish_at"])
        rooms[0]["quote"]["wallpaper_dry_minutes"] = 5
    elif name == "lost_job":
        slots.pop(1)
    elif name == "cost":
        rooms[0]["quote"]["furniture_minor"] -= 500
        variant["consolidated_minor"] += 200
    elif name == "invented_finish":
        variant["schedule"].update(provisional=False, deadline_status="satisfied")
    return dict(rooms=rooms, variant=variant)


async def cases():
    for i in range(len(ROOMS)):
        for concept in ("calm", "accent"):
            for name, labels in PLAN_CASES.items():
                yield f"plan/{i+1}/{concept}/{name}", labels, await plan_case(i, concept, name)
    # Room quotes and schedules are fixed audit inputs regardless of Studio changes.
    snapshots = json.loads(Path(__file__).with_name("holdout_studio.json").read_text())
    for i, snapshot in enumerate(snapshots, 1):
        for name, labels in STUDIO_CASES.items():
            yield f"studio/{i}/{name}", labels, studio_case(snapshot, name)
