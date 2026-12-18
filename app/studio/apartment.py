"""Cross-room read model. Source plans, supplier prices and room histories are immutable."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from math import ceil

from app.planning.schedule import WorkCalendar, duration
from app.procurement.calc import with_waste
from app.studio.catalog import product_list


def _base_materials(plan):
    needs = {r["id"]: r for r in plan["work_plan"]["requirements"]}
    for buy in plan["purchases"]:
        requirement = needs[buy["requirement_id"]]
        count = buy["pack_count"]
        volume = buy["purchased_quantity"]
        pack = Decimal(volume["value"]) / count
        demand = with_waste(
            Decimal(requirement["base_quantity"]["value"]),
            Decimal(requirement["waste_percent"]),
        )
        name = {"preparation": "Подготовка", "paint": "Краска", "laminate": "Ламинат"}
        category = requirement["category"]
        yield {
            "sku": buy["offer_id"],
            "category": category,
            "name": name.get(category, category),
            "unit": "уп.",
            "quantity": count,
            "amount_minor": buy["amount_minor"],
            "pack_need": Fraction(demand) / Fraction(pack),
            "source": "Учебный каталог",
            "compatibility": (requirement["compatibility_key"], volume["unit"], pack),
        }


def _demand(line):
    """Treat the individual quote as authoritative if pack metadata is incomplete."""
    count = line["quantity"]
    if line.get("strips_per_roll") and line.get("strips"):
        value = Fraction(line["strips"], line["strips_per_roll"])
    elif line.get("pack_need") is not None:
        value = Fraction(str(line["pack_need"]))
    else:
        return count
    return value if value > 0 and ceil(value) == count else count


def _selected_materials(room):
    baseline = {x["category"]: x for x in _base_materials(room["plan"])}
    for row in room["quote"]["lines"]:
        if row["kind"] not in {"material", "furniture"}:
            continue
        category = row["category"]
        original = baseline.get(category)
        # A recalculated teaching line can still share its original package.
        if (
            original
            and not row.get("product_id")
            and (row.get("sku") or row.get("offer_id")) == original["sku"]
        ):
            if row.get("pack_need") is not None:
                yield {
                    **row,
                    "compatibility": original["compatibility"],
                    "source": original["source"],
                }
                continue
            if (
                row["quantity"] == original["quantity"]
                and row["amount_minor"] == original["amount_minor"]
            ):
                yield original
                continue
        yield row


def _materials(rooms, selected):
    groups = {}
    for room in rooms:
        lines = _selected_materials(room) if selected else _base_materials(room["plan"])
        scene = room.get("scene") or {}
        for line in lines:
            quantity, amount = line.get("quantity"), line.get("amount_minor")
            if not quantity or amount is None:
                continue
            category = line["category"]
            price, remainder = divmod(amount, quantity)
            # Never reuse tinted paint across colours or wallpaper cuts across heights.
            variant = scene.get("wall") if category == "paint" else None
            if category == "wallpaper":
                variant = (scene.get("height"), line.get("strips_per_roll"))
            sku = line.get("sku")
            key = (
                sku,
                category,
                line.get("source"),
                line.get("product_id"),
                line["unit"],
                price,
                line.get("compatibility"),
                variant,
            )
            if not sku or remainder:
                key = ("single", len(groups))
            if key not in groups:
                groups[key] = {
                    "sku": sku,
                    "category": category,
                    "name": line["name"],
                    "unit": line["unit"],
                    "source": line.get("source"),
                    "url": line.get("url"),
                    "separate_quantity": 0,
                    "amount_minor": 0,
                    "savings_minor": 0,
                    "rooms": [],
                    "room_ids": [],
                    "need": Fraction(0),
                    "price_minor": price,
                }
            group = groups[key]
            group["rooms"].append(room["name"])
            group["room_ids"].append(room["id"])
            group["separate_quantity"] += quantity
            group["amount_minor"] += amount
            group["need"] += _demand(line)
    for group in groups.values():
        group["quantity"] = ceil(group.pop("need"))
        group["savings_minor"] = (
            group["separate_quantity"] - group["quantity"]
        ) * group["price_minor"]
        group["amount_minor"] -= group["savings_minor"]
    return list(groups.values())


@dataclass(frozen=True)
class Job:
    room: dict
    calendar: WorkCalendar
    deadline: date
    title: str
    predecessors: tuple
    ready: datetime
    work: timedelta
    wait: timedelta


def _jobs(room, selected, delay_days):
    plan = room["plan"]
    brief = plan["brief"]
    cal = WorkCalendar(brief["calendar"], brief["start_date"])
    deadline = date.fromisoformat(brief["deadline"])
    work = plan["work_plan"]
    floors = {
        slot["task_id"]: datetime.fromisoformat(slot["start_at"]).astimezone(cal.zone)
        for slot in plan["schedule"]["items"]
    }
    delays = room.get("delays") or {}
    quote = room["quote"] if selected else {}
    replacements = {
        row["category"] for row in quote.get("lines", [])
        if row.get("product_id") and row["kind"] == "material"
    }
    for req in work["requirements"]:
        # A recorded delay concerns the original order. Retail delivery is unconfirmed.
        if req["id"] in delays and req["category"] not in replacements:
            delivery = cal.day_start(date.fromisoformat(delays[req["id"]]))
            for tid in req["task_ids"]:
                floors[tid] = max(floors[tid], delivery)
    minutes = quote.get("task_minutes", {})
    paper = minutes.get("wallpaper-task", quote.get("wallpaper_minutes", 0))
    tasks = list(work["tasks"])
    if paper:
        tasks.append(
            {
                "id": "wallpaper-task",
                "title": "Оклейка акцентной стены",
                "predecessor_ids": ["paint-task"],
                "labor_hours": "0",
                "wait_after_hours": "0",
            }
        )
        floors["wallpaper-task"] = cal.first
    for task in tasks:
        tid = task["id"]
        deps = task["predecessor_ids"]
        if paper and tid == "floor-task":
            deps = [*deps, "wallpaper-task"]
        labor = (
            timedelta(minutes=minutes[tid])
            if tid in minutes
            else duration(task["labor_hours"])
        )
        wait = duration(task["wait_after_hours"])
        if tid == "wallpaper-task":
            labor = timedelta(minutes=paper)
            wait = timedelta(minutes=quote["wallpaper_dry_minutes"])
        if labor <= timedelta(0) or wait < timedelta(0):
            raise ValueError("Недопустимая длительность работы")
        ready = max(cal.first, floors[tid] + timedelta(days=delay_days))
        yield (
            (room["id"], tid),
            Job(
                room,
                cal,
                deadline,
                task["title"],
                tuple((room["id"], dep) for dep in deps),
                ready,
                labor,
                wait,
            ),
        )


def _schedule(rooms, selected, incomplete, delay_days):
    jobs = dict(entry for r in rooms for entry in _jobs(r, selected, delay_days))
    unconfirmed = (
        incomplete
        or not rooms
        or any(
            room["plan"]["schedule"].get("deadline_status") == "unknown"
            or (
                selected
                and any(
                    line.get("product_id") or line.get("url")
                    for line in room["quote"]["lines"]
                    if line["kind"] == "material"
                )
            )
            for room in rooms
        )
    )
    available = min((job.calendar.first for job in jobs.values()), default=None)
    ends, items, finishes = {}, [], {}
    while jobs:
        ready = []
        for key, job in jobs.items():
            if all(p in ends for p in job.predecessors):
                earliest = max(
                    available, job.ready, *(ends[p] for p in job.predecessors)
                )
                start = job.calendar.next_work(earliest.astimezone(job.calendar.zone))
                ready.append((start, job.deadline, key))
        if not ready:
            raise ValueError("Некорректные зависимости работ")
        start, deadline, key = min(ready, key=lambda row: row[:2])
        job = jobs.pop(key)
        available = job.calendar.finish(start, job.work)
        ends[key] = available + job.wait
        if ends[key] > job.calendar.limit:
            raise ValueError("План длиннее года")
        rid, tid = key
        finishes[rid] = max(finishes.get(rid, ends[key]), ends[key])
        items.append(
            {
                "room_id": rid,
                "room_name": job.room["name"],
                "crew_id": "crew-1",
                "task_id": tid,
                "title": job.title,
                "start_at": start.isoformat(),
                "finish_at": available.isoformat(),
                "ready_at": ends[key].isoformat(),
                "labor_minutes": job.work.total_seconds() / 60,
                "wait_minutes": job.wait.total_seconds() / 60,
            }
        )
    results = []
    for room in rooms:
        deadline = room["plan"]["brief"]["deadline"]
        finish = finishes[room["id"]]
        delay = max(0, (finish.date() - date.fromisoformat(deadline)).days)
        results.append(
            {
                "room_id": room["id"],
                "room_name": room["name"],
                "finish_at": finish.isoformat(),
                "deadline": deadline,
                "delay_days": delay,
            }
        )
    late = any(r["delay_days"] for r in results)
    end = max(finishes.values()).isoformat() if finishes else None
    status = "unknown" if unconfirmed else ("violated" if late else "satisfied")
    return {
        "items": items,
        "rooms": results,
        "provisional": unconfirmed,
        "deadline_status": status,
        "finish_at": None if incomplete else end,
        "known_finish_at": end,
    }


def _eligible(room, selected):
    plan = room.get("plan") or {}
    if plan.get("status") not in {"completed", "constraints_unresolved", None}:
        return False
    if not (
        plan.get("work_plan")
        and plan.get("schedule")
        and plan.get("brief")
        and plan.get("estimate")
    ):
        return False
    if not plan["work_plan"].get("tasks") or not plan["schedule"].get("items"):
        return False
    return bool(plan.get("purchases")) and (not selected or bool(room.get("quote")))


def _check_sale_stock(items, warnings):
    """Pool cuts first, then check the shared lot across all ceiling heights."""
    affected = set()
    for product in product_list():
        stock = product.get("sale_rolls_at_capture")
        if stock is None:
            continue
        rows = [row for row in items if row["sku"] == product["sku"] and row["source"] == product["shop"]]
        count = sum(row["quantity"] for row in rows)
        if count > stock:
            warnings.append(f'{product["name"]}. На квартиру нужно {count} рул., на распродаже было {stock}.')
            for row in rows:
                row.update(amount_minor=None, savings_minor=0)
                affected.update(row["room_ids"])
    return affected


def _variant(rooms, selected, budget, warnings, delay_days):
    valid, missing_ids, totals, grand = [], set(), [], []
    for room in rooms:
        if not _eligible(room, selected):
            missing_ids.add(room["id"])
            continue
        valid.append(room)
        cost = room["quote"] if selected else room["plan"]["estimate"]
        total = cost.get("total_minor")
        if total is None or cost.get("partial"):
            missing_ids.add(room["id"])
            continue
        totals.append(total)
        grand.append(cost.get("grand_total_minor", total))
    items = _materials(valid, selected)
    if selected:
        affected = _check_sale_stock(items, warnings)
        if affected:
            missing_ids.update(affected)
            totals = [r["quote"]["total_minor"] for r in valid if r["id"] not in missing_ids]
    missing = [room["name"] for room in rooms if room["id"] in missing_ids]
    savings = sum(row["savings_minor"] for row in items)
    total = sum(totals) if rooms and not missing else None
    consolidated = total - savings if total is not None else None
    status = "unknown"
    if budget is not None and total is not None:
        status = "satisfied" if total <= budget else "violated"
    try:
        timed = [r for r in valid if not selected or not r["quote"].get("partial")]
        schedule = _schedule(timed, selected, len(timed) != len(rooms), delay_days)
    except (ValueError, KeyError, OverflowError):
        warnings.append(
            "Не удалось построить график. Проверьте даты, поставки и зависимости работ в комнатах."
        )
        schedule = _schedule([], selected, True, 0)
    return {
        "missing": missing,
        "missing_room_ids": [room["id"] for room in rooms if room["id"] in missing_ids],
        "items": items,
        "savings_minor": savings,
        "known_minor": sum(totals),
        "total_minor": total,
        "grand_total_minor": sum(grand)
        if total is not None and None not in grand
        else None,
        "consolidated_minor": consolidated,
        "budget_status": status,
        "schedule": schedule,
    }


def portfolio(rooms: list[dict], *, delay_days: int = 0) -> dict:
    """Compare the original painted rooms with the selected retail finishes."""
    if type(delay_days) is not int or not 0 <= delay_days <= 365:
        raise ValueError("Задержка должна быть от 0 до 365 дней")
    if len({r["id"] for r in rooms}) != len(rooms):
        raise ValueError("Комната включена дважды")
    budget = (
        sum(r["budget_minor"] for r in rooms)
        if rooms and all(r.get("budget_minor") is not None for r in rooms)
        else None
    )
    warnings = [
        "Одна бригада. Учитываем смены, выходные и сушку. Праздники и переезды не включены.",
        "Экономия возможна при общей закупке одной партии. Резерв и доставка сохранены по комнатам.",
    ]
    base = _variant(rooms, False, budget, warnings, delay_days)
    selected = _variant(rooms, True, budget, warnings, delay_days)
    if base["missing"] or selected["missing"]:
        warnings.append(
            "Сводка неполная. Итог по квартире появится после расчёта всех комнат."
        )
    if selected["schedule"]["provisional"] and selected["schedule"]["items"]:
        warnings.append(
            "Срок предварительный. Уточните поставки и завершите расчёт всех комнат."
        )
    return {
        "count": len(rooms),
        "budget_minor": budget,
        "base": base,
        "selected": selected,
        "warnings": list(dict.fromkeys(warnings)),
    }
