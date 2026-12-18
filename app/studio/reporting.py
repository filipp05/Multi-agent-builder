"""Small, immutable comparisons. Raw bundle stays private to the application."""


def compact_plan(plan):
    plan.pop("offers", None)
    plan.pop("sources", None)
    plan.pop("attempts", None)
    # The calendar needs tasks, dependencies, and requirement links on portfolio reads.
    plan["estimate"] = {
        k: v
        for k, v in plan["estimate"].items()
        if k in {"reserve_percent", "reserve_minor", "total_minor"}
    }


def timeline_entry(room):
    q = room["quote"]
    schedule = room.get("schedule_view") or {}
    return {
        "version": room["version"],
        "wall": room["scene"]["wall"],
        "layout": room["scene"]["layout"],
        "wallpaper": room["scene"]["wallpaper"],
        "total_minor": q["grand_total_minor"],
        "finish_at": schedule.get("finish_at"),
        "budget_minor": room["budget_minor"],
        "brief_version": room["brief_version"],
        "concept": room["plan"]["concept"],
        "products": room["scene"]["products"],
        "delays": room["delays"],
        "look": room["active_revision"],
    }


def changed_fields(previous, current):
    return [k for k in ("products", "wallpaper", "layout", "wall", "delays", "budget_minor",
                        "brief_version", "concept", "total_minor", "finish_at")
            if current.get(k) != previous.get(k)]


def compare(room):
    if not room["quote"]:
        return None
    current = timeline_entry(room)
    for old in room["timeline"]:
        changed = changed_fields(old, current)
        if not changed:
            continue
        old_total, new_total = old["total_minor"], current["total_minor"]
        delta = new_total - old_total if old_total is not None and new_total is not None else None
        return dict(previous=old, current=current, changed=changed, delta_minor=delta)
    return None
