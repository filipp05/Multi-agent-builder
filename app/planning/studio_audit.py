"""Read-only checks on Studio snapshots. Never invoke the quote or scheduling engines."""
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from zoneinfo import ZoneInfo

from app.planning.audit import load_rules, working_seconds
from app.studio.catalog import product_list


PRODUCTS = {p["id"]: p for p in product_list()}


def _round(value):
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


class Review:
    def __init__(self):
        self.findings = []

    def add(self, code, message, room=None, task=None, *, warning=False):
        self.findings.append(dict(
            code=code, message=message, severity="warning" if warning else "blocking",
            room_id=room["id"] if room else None, room_name=room["name"] if room else None,
            task_id=task,
        ))

    def result(self):
        failed = any(f["severity"] == "blocking" for f in self.findings)
        status = "failed" if failed else "incomplete" if self.findings else "passed"
        return dict(status=status, findings=self.findings)


def _quote(review, room, rules):
    q, scene, plan = room["quote"], room["scene"], room["plan"]
    lines = q["lines"]
    by_key = {(x["kind"], x["category"]): x for x in lines}
    spec = rules["technology"]
    diagonal = scene.get("layout") == "diagonal"
    profile = spec["profiles"]["accent" if diagonal else "calm"]
    length, width, height, openings = (
        Decimal(str(scene[key])) for key in ("length", "width", "height", "openings")
    )
    gross = 2 * height * (length + width)
    wall = max(length, width) * height if scene.get("wallpaper") else Decimal(0)
    painted = gross - (wall if wall else openings)
    if q["paint_m2"] != float(painted) or q["wallpaper_m2"] != float(wall):
        review.add("QUOTE_AREA", "Площади окраски и оклейки расходятся с размерами комнаты.", room)
    minutes = {
        "prepare": spec["prepare_hours"] * 60,
        "paint-task": ceil(spec["paint_hours"] * 60 * painted / (gross - openings)),
        "floor-task": profile["floor_hours"] * 60,
        "wallpaper-task": 0,
    }
    materials = {"preparation", "paint", "laminate"}
    categories = {"prepare": "preparation", "paint-task": "paint", "floor-task": "laminate"}
    chosen = {PRODUCTS[key]["category"]: PRODUCTS[key] for key in scene.get("products", [])}
    if wall:
        materials.update(("glue", "wallpaper"))
        categories["wallpaper-task"] = "wallpaper"
        paper = chosen["wallpaper"]
        strips = ceil(max(length, width) / Decimal(str(paper["width_m"])))
        minutes["wallpaper-task"] = 30 + ceil(wall * 10) + 6 * strips
        repeat = Decimal(str(paper["repeat_m"]))
        strip_length = height + Decimal("0.1")
        if repeat:
            minutes["wallpaper-task"] += 5 * (strips - 1)
            strip_length = ceil(strip_length / repeat) * repeat
        per_roll = int(Decimal(str(paper["roll_m"])) // strip_length)

    expected = {("material", k) for k in materials} | {("labor", k) for k in categories.values()}
    expected.add(("delivery", "delivery"))
    if "sofa" in chosen:
        expected.add(("furniture", "sofa"))
    if len(by_key) != len(lines) or set(by_key) != expected:
        review.add("QUOTE_LINES", "Проверьте пропущенные, лишние и повторные статьи сметы.", room)
    if (q["task_minutes"] != minutes or q["labor_minutes"] != sum(minutes.values())
            or q["wallpaper_minutes"] != minutes["wallpaper-task"]
            or q["wallpaper_dry_minutes"] != (spec["wallpaper_wait_hours"] * 60 if wall else 0)):
        review.add("QUOTE_TIME", "Не совпадают трудозатраты или время сушки выбранной отделки.", room)
    for task, category in categories.items():
        line = by_key.get(("labor", category))
        if line is None:
            continue
        if category == "wallpaper":
            amount = _round(Decimal(rules["labor"]["paint"]["amount_minor"]) * minutes[task]
                            / (spec["paint_hours"] * 60))
        else:
            amount = rules["labor"][category]["amount_minor"]
        if (line["quantity"], line["amount_minor"]) != (minutes[task], amount):
            review.add("QUOTE_LABOR", "Проверьте минуты и стоимость работы по учебной ставке.", room, task)

    demand = {
        "preparation": 1,
        "paint": painted * Decimal(rules["paint_litres_per_m2"]) * (100 + spec["paint_waste"]) / 100,
        "laminate": length * width * (100 + profile["floor_waste"]) / 100,
    }
    purchases = {p["requirement_id"]: p for p in plan["purchases"]}
    needs = {r["category"]: r for r in plan["work_plan"]["requirements"]}
    for (kind, category), line in by_key.items():
        if kind not in {"material", "furniture"}:
            continue
        product = chosen.get(category)
        price, count = line["price_minor"], line["quantity"]
        if category == "glue":
            count = ceil(wall * Decimal("1.10") / spec["glue_coverage_m2"])
            price = spec["glue_pack_minor"]
        elif product:
            price = product["price_minor"]
            if product["id"] != line["product_id"]:
                review.add("QUOTE_PRODUCT", "В смете подменён выбранный товар.", room)
            if category == "wallpaper" and wall:
                count = ceil(Decimal(strips) / per_roll)
            elif category == "laminate":
                count = ceil(demand[category] / Decimal(str(product["pack_m2"])))
            elif category == "paint":
                count = ceil(painted * 2 / (product["litres"] * product["coverage_min_m2_l"]))
            elif category == "sofa":
                count = 1
        elif category in needs:
            buy = purchases[needs[category]["id"]]
            price = buy["unit_price_minor"]
            size = Decimal(buy["purchased_quantity"]["value"]) / buy["pack_count"]
            count = ceil(demand[category] / size)
        if (line["quantity"], line["price_minor"], line["amount_minor"]) != (count, price, count * price):
            review.add("QUOTE_MATERIAL", f'Проверьте количество и стоимость позиции «{line["name"]}».', room)

    _quote_totals(review, room, rules)


def _quote_totals(review, room, rules):
    q, plan = room["quote"], room["plan"]
    lines = q["lines"]
    base = sum(x["amount_minor"] for x in lines if x["kind"] != "furniture")
    furniture = sum(x["amount_minor"] for x in lines if x["kind"] == "furniture")
    percent = Decimal(rules["reserve_percent"])
    reserve = _round(base * percent / 100)
    total = base + reserve
    original = plan["estimate"]["total_minor"]
    # Compacted room snapshots retain the reserve and purchases but omit estimate lines.
    labor = sum(rate["amount_minor"] for rate in rules["labor"].values())
    materials = sum(x["amount_minor"] for x in plan["purchases"])
    delivery = original - plan["estimate"]["reserve_minor"] - labor - materials
    if (q["delivery_minor"] != delivery
            or sum(x["amount_minor"] for x in lines if x["kind"] == "delivery") != delivery):
        review.add("QUOTE_DELIVERY", "Доставка должна совпадать с исходной сметой.", room)
    if (Decimal(q["reserve_percent"]) != percent or q["base_minor"] != base or q["known_minor"] != base
            or q["reserve_minor"] != reserve or q["total_minor"] != total or q["furniture_minor"] != furniture
            or q["grand_total_minor"] != total + furniture or q["original_minor"] != original
            or q["delta_minor"] != total - original):
        review.add("QUOTE_TOTAL", "Не сходятся база, резерв, мебель или изменение суммы ремонта.", room)


def _moment(value, zone):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Missing UTC offset")
    return dt.astimezone(zone)


def _room_schedule(review, room, slots, selected, delay_days, spec):
    plan = room["plan"]
    calendar = plan["brief"]["calendar"]
    zone = ZoneInfo(calendar["timezone"])
    tasks = {t["id"]: t for t in plan["work_plan"]["tasks"]}
    earliest = {x["task_id"]: _moment(x["start_at"], zone) for x in plan["schedule"]["items"]}
    quote = room["quote"] if selected else {}
    # Older snapshots still associate the recorded delay with every finish.
    replacements = {
        row["category"] for row in quote["lines"]
        if row["kind"] == "material" and row.get("product_id")
    } if "retail_suppliers" in quote else set()
    for req in plan["work_plan"]["requirements"]:
        delayed = room.get("delays", {}).get(req["id"])
        if delayed and req["category"] not in replacements:
            delivery = datetime.combine(date.fromisoformat(delayed), time(calendar["day_start_hour"]), zone)
            for tid in req["task_ids"]:
                earliest[tid] = max(earliest[tid], delivery)
    paper = selected and room["scene"].get("wallpaper")
    if paper:
        tasks["wallpaper-task"] = {"predecessor_ids": ["paint-task"],
                                   "wait_after_hours": spec["wallpaper_wait_hours"]}
        earliest["wallpaper-task"] = datetime.combine(
            date.fromisoformat(plan["brief"]["start_date"]), time(calendar["day_start_hour"]), zone)
    if Counter(s["task_id"] for s in slots) != Counter(tasks.keys()):
        review.add("SCHEDULE_COVERAGE", "В графике пропущена или продублирована работа.", room)
        return None
    starts, ready = {}, {}
    for slot in slots:
        tid = slot["task_id"]
        task = tasks[tid]
        start, end = (_moment(slot[key], zone) for key in ("start_at", "finish_at"))
        starts[tid] = start
        if start < earliest[tid] + timedelta(days=delay_days):
            review.add("BEFORE_DELIVERY", "Работа начинается раньше исходной даты или поставки.", room, tid)
        minutes = (room["quote"]["task_minutes"][tid] if selected
                   else Decimal(task["labor_hours"]) * 60)
        if (slot["crew_id"] != "crew-1" or slot["labor_minutes"] != minutes
                or working_seconds(start, end, calendar) != minutes * 60):
            review.add("WORKING_HOURS", "Интервал не соответствует смене или трудозатратам.", room, tid)
        wait = Decimal(task["wait_after_hours"]) * 60
        if tid == "paint-task":
            wait = max(wait, spec["paint_wait_hours"] * 60)
        ready[tid] = end + timedelta(minutes=float(wait))
        if slot["wait_minutes"] != wait or _moment(slot["ready_at"], zone) != ready[tid]:
            review.add("DRYING_RULE", "Проверьте длительность паузы и время готовности.", room, tid)
    for tid, task in tasks.items():
        deps = set(task["predecessor_ids"])
        if tid == "floor-task":
            deps.add("wallpaper-task" if paper else "paint-task")
        if tid == "paint-task":
            deps.add("prepare")
        if any(p not in ready or starts[tid] < ready[p] for p in deps):
            review.add("TECHNOLOGICAL_WAIT", "Работа началась до завершения предыдущей работы или сушки.", room, tid)
    return max(ready.values())


def _check_variant(review, rooms, variant, selected, delay_days, rules):
    schedule = variant["schedule"]
    timed = {}
    missing, costs = set(), {}
    provisional = not rooms
    pooled = Counter()
    if selected and "missing_room_ids" in variant:
        for row in variant["items"]:
            pooled[row["sku"], row["source"]] += row["quantity"]
    unavailable = {
        (p["sku"], p["shop"]) for p in PRODUCTS.values()
        if p.get("sale_rolls_at_capture") is not None
        and pooled[p["sku"], p["shop"]] > p["sale_rolls_at_capture"]
    }

    for room in rooms:
        rid = room["id"]
        plan = room.get("plan") or {}
        cost = room.get("quote") if selected else plan.get("estimate")
        if (not cost or plan.get("status") not in {"completed", "constraints_unresolved", None}
                or not plan.get("purchases") or not plan.get("schedule", {}).get("items")
                or not plan.get("work_plan", {}).get("tasks") or not plan.get("brief")):
            missing.add(rid)
            continue
        if plan.get("audit") == "failed":
            review.add("BASE_FAILED", "Исходный план содержит блокирующие ошибки.", room)
        elif plan.get("audit") != "passed":
            review.add("BASE_INCOMPLETE", "Проверка исходного плана не завершена.", room, warning=True)
        if cost.get("total_minor") is None or cost.get("partial"):
            missing.add(rid)
            if selected:
                continue
        else:
            costs[rid] = cost["total_minor"], cost.get("grand_total_minor", cost["total_minor"])
        if selected:
            _quote(review, room, rules)
            if any((row.get("sku"), row.get("source")) in unavailable
                   for row in cost["lines"] if row["kind"] == "material"):
                missing.add(rid)
                costs.pop(rid, None)
            provisional |= any((x.get("product_id") or x.get("url"))
                               for x in cost["lines"] if x["kind"] == "material")
        provisional |= plan["schedule"].get("deadline_status") == "unknown"
        timed[rid] = room

    known = sum(cost[0] for cost in costs.values())
    grand = sum(cost[1] for cost in costs.values())
    total = known if rooms and not missing else None
    budgets = [r.get("budget_minor") for r in rooms]
    budget = sum(budgets) if None not in budgets else None
    status = "unknown" if total is None or budget is None else "satisfied" if total <= budget else "violated"
    savings = 0
    for row in variant["items"]:
        saved = (row["separate_quantity"] - row["quantity"]) * row["price_minor"]
        if (row["sku"], row["source"]) in unavailable:
            amount, saved = None, 0
        else:
            amount = row["quantity"] * row["price_minor"]
        if saved < 0 or saved != row["savings_minor"] or row["amount_minor"] != amount:
            review.add("POOLED_AMOUNT", f'Проверьте общую закупку позиции «{row["name"]}».')
        savings += saved
    missing_ids = [r["id"] for r in rooms if r["id"] in missing]
    missing_names = [r["name"] for r in rooms if r["id"] in missing]
    if (variant["missing"] != missing_names or variant.get("missing_room_ids", missing_ids) != missing_ids
            or variant["known_minor"] != known
            or variant["total_minor"] != total or variant["budget_status"] != status
            or variant["grand_total_minor"] != (grand if total is not None else None)
            or variant["savings_minor"] != savings
            or variant["consolidated_minor"] != (total - savings if total is not None else None)):
        review.add("APARTMENT_TOTAL", "Проверьте сумму по комнатам, экономию и статус бюджета.")
    if missing or not rooms:
        review.add("PARTIAL", "Для части комнат нет полного расчёта.", warning=True)

    _check_schedule(review, schedule, rooms, timed, selected, delay_days, provisional, rules["technology"])


def _check_schedule(review, schedule, rooms, timed, selected, delay_days, provisional, spec):
    slots = schedule["items"]
    finishes = {}
    partial = len(timed) != len(rooms)
    provisional |= partial
    if provisional and timed:
        review.add("PROVISIONAL", "Срок предварительный. Уточните поставки и данные комнат.", warning=True)
    if (not slots and timed and schedule["known_finish_at"] is None and schedule["provisional"]
            and schedule["finish_at"] is None and schedule["deadline_status"] == "unknown"):
        review.add("NO_SCHEDULE", "Нет доступного графика для проверки.", warning=True)
        return
    by_room = {rid: [] for rid in timed}
    latest = None
    for slot in sorted(slots, key=lambda x: datetime.fromisoformat(x["start_at"])):
        rid = slot["room_id"]
        if rid not in timed:
            review.add("UNKNOWN_ROOM", "В графике есть работа из другой комнаты.")
            continue
        by_room[rid].append(slot)
        start, end = (datetime.fromisoformat(slot[k]) for k in ("start_at", "finish_at"))
        if latest and start < latest:
            review.add("CREW_OVERLAP", "Бригада занята на другой работе в это время.", timed[rid], slot["task_id"])
        latest = max(latest, end) if latest else end

    summaries = {x["room_id"]: x for x in schedule["rooms"]}
    if set(summaries) != set(timed) or len(summaries) != len(schedule["rooms"]):
        review.add("ROOM_COVERAGE", "Итоги графика должны включать каждую рассчитанную комнату один раз.")
    late = False
    for rid, room in timed.items():
        end = _room_schedule(review, room, by_room[rid], selected, delay_days, spec)
        if end is None:
            continue
        finishes[rid] = end
        deadline = room["plan"]["brief"]["deadline"]
        delay = max(0, (end.date() - date.fromisoformat(deadline)).days)
        late |= delay > 0
        row = summaries.get(rid, {})
        if (row.get("deadline"), row.get("delay_days"), row.get("finish_at")) != (deadline, delay, end.isoformat()):
            review.add("ROOM_FINISH", "Не совпадают дата готовности комнаты или опоздание.", room)
    expected = "unknown" if provisional else "violated" if late else "satisfied"
    known = max(finishes.values()).isoformat() if finishes else None
    if (schedule["deadline_status"] != expected or schedule["provisional"] != provisional
            or schedule["known_finish_at"] != known or schedule["finish_at"] != (None if partial else known)):
        review.add("SCHEDULE_TOTAL", "Проверьте итоговый срок с учётом пауз и неполных данных.")


def audit_variant(rooms, variant, *, selected, delay_days=0):
    """An additional Studio report. It cannot replace or upgrade the original audit."""
    review = Review()
    try:
        _check_variant(review, rooms, variant, selected, delay_days, load_rules())
    except (KeyError, ValueError, TypeError, ArithmeticError):
        review.add("INVALID_SNAPSHOT", "Не удалось сверить поля сметы или графика. Проверьте исходные данные.")
    return review.result()
