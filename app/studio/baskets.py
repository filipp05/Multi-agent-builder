"""Read-only estimates against the catalogue and finish of one Studio room."""

from math import prod

from jsonschema import ValidationError

from app.basket_revision import documents
from app.concept_preview import with_concept
from app.procurement import agents, comparison, service
from app.procurement.calendar_preview import CalendarPreview
from app.procurement.stages import MinimumOrderError, load
from app.studio.apartment import portfolio
from app.studio.quote import quote
from app.studio.store import digest


def matching_delays(dates, choices, original):
    """Delivery changes belong to an ordered offer, not just its material category."""
    return {k: day for k, day in dates.items() if k in original and original[k] == choices.get(k)}


def _price(room, context, rates, calendar, choices, current):
    procurement, estimate = comparison.priced_documents(context, rates, choices)
    if estimate["total_minor"] is None:
        return None
    dates = [d["available_on"] for d in procurement["deliveries"]]
    if not dates or None in dates:
        return None
    timed = calendar.add_schedule({**procurement, "choices": choices, "available_on": max(dates)})
    if not timed.get("schedule"):
        return None

    # Use Studio's own quote and crew calendar, including wallpaper and furniture.
    plan = {
        **room["plan"],
        "offers": context["offers"],
        "purchases": procurement["purchases"],
        "estimate": estimate,
        "schedule": timed["schedule"],
    }
    cost = quote(room["scene"], plan)
    if cost["partial"]:
        return None
    delays = matching_delays(room["delays"], choices, current)
    preview = {**room, "plan": plan, "quote": cost, "delays": delays}
    schedule = portfolio([preview])["selected"]["schedule"]
    if not schedule["finish_at"]:
        return None

    return cost, schedule


def _concept_price(room, bundle, option, rates, original):
    concept = option["concept_id"]
    branch = with_concept(bundle, concept)
    *_, context = service.contexts_from(branch, rates)
    calendar = CalendarPreview(context, include_schedule=True)
    layout = "diagonal" if concept == "accent" else "straight"
    candidate = {
        **room,
        "scene": {**room["scene"], "layout": layout},
        "plan": {
            **room["plan"], "concept": concept, "status": "completed",
            "work_plan": documents(branch)["work_plan"],
        },
    }
    return _price(candidate, context, rates, calendar, option["choices"], original)


def price_concepts(room, bundle, original):
    """Apply the current finish to the audited baskets without changing the saved plan."""
    rates = load("rates.json")
    for option in room["plan"]["preview"]:
        if not option.get("choices"):
            yield option
            continue
        scene = room["scene"]
        item = dict(concept_id=option["concept_id"], choices=option["choices"],
                    with_finish=bool(scene["products"] or scene["wallpaper"]))
        try:
            priced = _concept_price(room, bundle, option, rates, original)
        except (ValueError, KeyError, ArithmeticError, ValidationError):
            # A saved choice may refer to a catalogue entry which is no longer available.
            priced = None
        if not priced:
            yield dict(item, status="incomplete", total_minor=None, finish_at=None)
            continue
        cost, schedule = priced
        budget = room["budget_minor"]
        gap = max(0, cost["total_minor"] - budget) if budget is not None else None
        late = schedule["rooms"][0]["delay_days"]
        yield dict(
            item, status="requires_change" if gap or late else "feasible",
            total_minor=cost["grand_total_minor"], furniture_minor=cost["furniture_minor"],
            budget_gap_minor=gap,
            finish_at=schedule["finish_at"], deadline_met=not late,
            provisional=schedule["provisional"],
        )


def _preview(room, context, rates, calendar, choices, current):
    priced = _price(room, context, rates, calendar, choices, current)
    if not priced:
        return None
    cost, schedule = priced
    previous = {line.get("offer_id"): line for line in room["quote"]["lines"]}
    materials = {line["offer_id"]: line for line in cost["lines"] if line.get("offer_id")}
    changes = []
    for key, oid in choices.items():
        if current[key] == oid:
            continue
        line = materials[oid]
        offer = calendar.offers[oid]
        changes.append(
            dict(
                name=line["name"],
                quantity=line["quantity"],
                price_minor=offer["price_minor"],
                amount_minor=line["amount_minor"],
                previous_minor=previous[current[key]]["amount_minor"],
                supplier=offer["supplier_id"],
            )
        )
    return dict(
        changes=changes,
        total_minor=cost["grand_total_minor"],
        repair_minor=cost["total_minor"],
        delivery_minor=cost["delivery_minor"],
        reserve_minor=cost["reserve_minor"],
        finish_at=schedule["finish_at"],
        provisional=schedule["provisional"],
        delay_days=schedule["rooms"][0]["delay_days"],
    )


def price_tradeoffs(room, bundle):
    """Offer only revisions that cover the retained finish and the actual schedule."""
    if not room["quote"] or room["quote"]["partial"]:
        return []
    plan = room["plan"]
    rates = load("rates.json")
    *_, context = service.contexts_from(bundle, rates)
    calendar = CalendarPreview(context, include_schedule=True)
    current = {p["requirement_id"]: p["offer_id"] for p in plan["purchases"]}
    result = []
    for option in plan["tradeoffs"]:
        priced = _price(room, context, rates, calendar, option["choices"], current)
        if not priced:
            continue
        cost, schedule = priced
        patch = dict(option["patch"])
        deadline = patch.get("deadline", plan["brief"]["deadline"])
        if schedule["finish_at"][:10] > deadline:
            continue
        repair = cost["total_minor"]
        if "budget_minor" in patch:
            # The base planner must also be able to honour the proposed limit.
            if repair < patch["budget_minor"]:
                continue
            patch["budget_minor"] = repair
        elif repair > room["budget_minor"]:
            continue
        result.append(dict(
            option, patch=patch, total_minor=repair, furniture_minor=cost["furniture_minor"],
            grand_total_minor=cost["grand_total_minor"], finish_at=schedule["finish_at"],
            provisional=schedule["provisional"],
        ))
    return result


def compare_baskets(room, bundle):
    """Return display data and a server-only lookup for the visible options."""
    rates = load("rates.json")
    *_, context = service.contexts_from(bundle, rates)
    calendar = CalendarPreview(context, include_schedule=True)
    current = {p["requirement_id"]: p["offer_id"] for p in room["plan"]["purchases"]}
    options = agents.candidates(context, rates)
    pinned = {
        line["category"]: line["name"]
        for line in room["quote"]["lines"]
        if line.get("product_id") and line["kind"] == "material"
    }
    for req in room["plan"]["work_plan"]["requirements"]:
        if req["category"] in pinned:
            key = req["id"]
            options[key] = [o for o in options[key] if o["offer_id"] == current[key]]
    if any(current[key] not in {o["offer_id"] for o in group} for key, group in options.items()):
        raise ValueError("Исходные предложения недоступны")

    count = prod(len(group) for group in options.values())
    checked, incomplete = 1, 0
    variants, selections = [], {}
    limit = min(count, comparison.MAX_COMPARISONS)
    for choices in comparison.sampled_choices(options, current, count, limit):
        checked += 1
        try:
            variant = _preview(room, context, rates, calendar, choices, current)
        except MinimumOrderError:
            continue
        if variant is None:
            incomplete += 1
        else:
            key = digest(room["id"], room["version"], room["plan"]["run"], choices, variant)
            variant["key"] = key
            variant["changed_requirements"] = [rid for rid, offer in choices.items() if offer != current[rid]]
            selections[key] = choices
            variants.append(variant)

    variants.sort(key=lambda item: (item["total_minor"], item["finish_at"]))
    schedule = room.get("schedule_view") or {}
    if any(row["delay_days"] for row in schedule.get("rooms", [])):
        budget = room.get("budget_minor")
        # A recorded miss makes recovery of the deadline the first comparison.
        variants.sort(key=lambda item: (
            item["delay_days"],
            item["provisional"],
            budget is not None and item["repair_minor"] > budget,
        ))
    ranked = variants[:3]
    timely = next((v for v in variants if not v["delay_days"] and not v["provisional"]), None)
    if timely and timely not in ranked:
        ranked[-1] = timely
    # Limit the size of the read-only chat card even for a large catalogue.
    singles = [v for v in variants if len(v["changes"]) == 1]
    late_deliveries = (room.get("studio_conclusion") or {}).get("late_deliveries", {})
    if late_deliveries:
        finish = room["schedule_view"]["finish_at"]
        singles.sort(key=lambda v: (False, v["finish_at"], v["total_minor"])
                     if v["changed_requirements"][0] in late_deliveries
                     and v["finish_at"] < finish else (True, "", 0))
    report = dict(
        checked=checked,
        combinations=count,
        incomplete=incomplete,
        pinned=list(pinned.values()),
        baskets=ranked,
        alternatives=singles[:9],
    )
    visible = report["baskets"] + report["alternatives"]
    return report, {v["key"]: selections[v["key"]] for v in visible}
