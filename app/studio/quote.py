"""Independent scenario, derived from an immutable, audited paint-only estimate."""

from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from app.design.scope import MAX_FLOOR_M2, MAX_WALLS_M2
from app.procurement.calc import reserve_minor
from app.studio.catalog import shopping
from app.studio.schema import Scene

# These are IDs from the work-plan contract, not estimate line ID conventions.
TASKS = {
    "prepare": ("preparation", "Подготовка"),
    "paint-task": ("paint", "Окраска"),
    "floor-task": ("laminate", "Укладка ламината"),
}
TEACHING = "Учебная смета"
GLUE = {
    "id": "glue-kleo",
    "name": "Kleo Extra 35, 240 г",
    "sku": "030 EXTRA 35",
    "price_minor": 59100,
    "shop": "Петрович",
    "url": "https://moscow.petrovich.ru/product/1079560/",
    "checked_on": "2026-12-16",
    "unit": "пачка",
    "category": "glue",
}


def _ceil(value):
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def _sum(values):
    values = list(values)
    return sum(values) if all(v is not None for v in values) else None


def _line(kind, category, name, amount, quantity, unit, note, *, product=None):
    product = product or {}
    return {
        "id": f"{kind}-{category}",
        "kind": kind,
        "category": category,
        "name": name,
        "quantity": quantity,
        "unit": unit,
        "amount_minor": amount,
        "note": note,
        "source": product.get("shop", TEACHING),
        "url": product.get("url"),
        "checked_on": product.get("checked_on"),
        "sku": product.get("sku"),
        "price_minor": product.get("price_minor"),
        "product_id": product.get("id"),
    }


def _retail(item):
    kind = "furniture" if item["category"] == "sofa" else "material"
    note = item["note"]
    if item.get("description"):
        note += " " + item["description"] + "."
    return _line(
        kind,
        item["category"],
        item["name"],
        item["total_minor"],
        item["quantity"],
        item["unit"],
        note,
        product=item,
    )


def _packs(purchase, offers, unit, required):
    """Resize a demo purchase, reusing the selected pack and its price."""
    offer = offers.get(purchase.get("offer_id"), {})
    quantity = offer.get("pack_quantity") or purchase.get("purchased_quantity") or {}
    count = 1 if offer.get("pack_quantity") else purchase.get("pack_count")
    price = offer.get("price_minor", purchase.get("unit_price_minor"))
    if not count or quantity.get("unit") != unit or not quantity.get("value"):
        return None, None, None
    size = Decimal(quantity["value"]) / count
    if size <= 0:
        return None, None, None
    packs = _ceil(required / size)
    return (
        packs,
        packs * price if price is not None else None,
        format(required / size, "f"),
    )


def _materials(plan, scene, selected, painted, floor, amounts):
    purchases = {row["requirement_id"]: row for row in (plan.get("purchases") or [])}
    offers = {row["id"]: row for row in (plan.get("offers") or [])}
    requirements = {
        r["category"]: r for r in (plan.get("work_plan") or {}).get("requirements", [])
    }
    dates = {
        s["id"]: s.get("captured_at", "")[:10] for s in (plan.get("sources") or [])
    }
    for category, name in (
        ("preparation", "Комплект подготовки"),
        ("paint", "Краска"),
        ("laminate", "Ламинат"),
    ):
        if category in selected:
            yield _retail(selected[category])
            continue
        req = requirements.get(category, {})
        purchase = purchases.get(req.get("id"), {})
        count = purchase.get("pack_count")
        amount = amounts.get(("material", purchase.get("id")))
        need = None
        note = "Исходная учебная закупка."
        if category == "paint" and scene.wallpaper:
            count, amount, need = _packs(
                purchase, offers, "l", painted * Decimal("0.22")
            )
            note = "Два слоя суммарно 0,2 л/м² плюс 10% запаса. Целые банки."
        elif category == "laminate":
            waste = 15 if scene.layout == "diagonal" else 10
            if str(waste) != req.get("waste_percent"):
                count, amount, need = _packs(
                    purchase, offers, "m2", floor * (100 + waste) / 100
                )
                note = f"Изменённая укладка. Запас {waste}%, целые упаковки."
        offer = offers.get(purchase.get("offer_id"), {})
        captured = next(
            (dates[k] for k in offer.get("source_ids", []) if dates.get(k)), None
        )
        line = _line("material", category, name, amount, count, "уп.", note)
        line.update(
            offer_id=purchase.get("offer_id"),
            sku=purchase.get("offer_id") if need is not None else None,
            pack_need=need,
            checked_on=captured,
            price_minor=purchase.get("unit_price_minor"),
        )
        yield line


def _wallpaper(product, span, area, paint_rate, paint_minutes):
    """Illustrative one-crew norm. Drying is a separate calendar wait."""
    paper = (
        _retail(product)
        if product
        else _line(
            "material",
            "wallpaper",
            "Обои",
            None,
            None,
            "рулон",
            "Выберите обои для расчёта раскроя.",
        )
    )
    packs = _ceil(area * Decimal("1.10") / 35)
    glue = _line(
        "material",
        "glue",
        GLUE["name"],
        packs * GLUE["price_minor"],
        packs,
        GLUE["unit"],
        "Предложение для флизелиновой основы. До 35 м² на пачку, запас 10%.",
        product=GLUE,
    )
    minutes = amount = None
    note = "Уточните ширину и рисунок рулона."
    if product and product["quantity"] is not None:
        strips = _ceil(span / Decimal(str(product["width_m"])))
        seams = strips - 1
        match = 5 if product["repeat_m"] else 0
        minutes = 30 + _ceil(area * 10) + 6 * strips + match * seams
        note = (
            f"Разметка 30 мин, нанесение и разглаживание 10 мин/м², "
            f"подрезка {strips} × 6 мин, стыковка {seams} × {match} мин."
        )
        if paint_rate is not None and paint_minutes:
            amount = int(
                (Decimal(paint_rate) * minutes / paint_minutes).quantize(
                    Decimal(1), rounding=ROUND_HALF_UP
                )
            )
    labor = _line(
        "labor", "wallpaper", "Оклейка одной стены", amount, minutes, "мин", note
    )
    return [paper, glue, labor], minutes


def _pack_needs(lines, selected, room, floor, painted, area, span, height):
    """Expose unrounded retail needs so a portfolio can pool leftover packs."""
    for row in lines:
        if not row["product_id"] or row["quantity"] is None:
            continue
        category = row["category"]
        product = selected.get(category)
        if category == "glue":
            need = area * Decimal("1.10") / 35
        elif category == "paint":
            need = painted * 2 / (product["coverage_min_m2_l"] * product["litres"])
        elif category == "laminate":
            waste = 15 if room.layout == "diagonal" else 10
            need = floor * (100 + waste) / 100 / Decimal(str(product["pack_m2"]))
        elif category == "wallpaper":
            repeat = Decimal(str(product["repeat_m"]))
            strip = height + Decimal("0.10")
            if repeat:
                strip = _ceil(strip / repeat) * repeat
            row["strip_length_m"] = str(strip)
            row["strips"] = _ceil(span / Decimal(str(product["width_m"])))
            row["strips_per_roll"] = int(Decimal(str(product["roll_m"])) // strip)
            need = Decimal(row["strips"]) / row["strips_per_roll"]
        else:
            need = Decimal(row["quantity"])
        row["pack_need"] = format(need, "f")


def _totals(lines, estimate, warnings, times, area, painted):
    repair = [row for row in lines if row["kind"] != "furniture"]
    known = sum(
        row["amount_minor"] for row in repair if row["amount_minor"] is not None
    )
    base = _sum(row["amount_minor"] for row in repair) if repair else None
    furniture = _sum(row["amount_minor"] for row in lines if row["kind"] == "furniture")
    percent = estimate.get("reserve_percent")
    original = estimate.get("total_minor")
    reserve = (
        reserve_minor(base, percent)
        if base is not None and percent is not None
        else None
    )
    total = _sum([base, reserve])
    delta = total - original if total is not None and original is not None else None
    labor = _sum(times.values())
    unknown = [row["name"] for row in lines if row["amount_minor"] is None]
    if unknown:
        warnings.append("Нет суммы для позиций «" + "», «".join(unknown) + "».")
    if percent is None:
        warnings.append("В плане нет ставки резерва.")
    if original is None:
        warnings.append("Исходный итог неизвестен, сравнение недоступно.")
    if labor is None:
        warnings.append("Не хватает данных для оценки длительности работ.")
    partial = total is None or original is None or labor is None or furniture is None
    return {
        "status": "partial" if partial else "estimated",
        "partial": partial,
        "lines": lines,
        "base_minor": base,
        "known_minor": known,
        "original_minor": original,
        "delta_minor": delta,
        "reserve_percent": percent,
        "reserve_minor": reserve,
        "total_minor": total,
        "delivery_minor": next(
            (x["amount_minor"] for x in lines if x["kind"] == "delivery"), None
        ),
        "furniture_minor": furniture,
        "grand_total_minor": _sum([total, furniture]),
        "paint_m2": float(painted) if painted is not None else None,
        "wallpaper_m2": float(area) if area is not None else None,
        "wallpaper_minutes": times["wallpaper-task"],
        "wallpaper_dry_minutes": 1440 if area else 0,
        "labor_minutes": labor,
        "task_minutes": times,
        "warnings": warnings,
    }


def quote(scene: dict, plan: dict) -> dict:
    """Compare like for like. Furniture is optional and outside the repair reserve."""
    plan = plan or {}
    estimate = plan.get("estimate") or {}
    work = plan.get("work_plan") or {}
    warnings = [
        (
            "Предварительная оценка. Подготовка и работы по учебным ставкам. "
            "Замена товаров не подтверждает наличие, сроки и соответствие проекту."
        )
    ]
    times = dict.fromkeys([*TASKS, "wallpaper-task"])
    try:
        # Fit is a derived display field, never an input to pricing.
        if isinstance(scene, dict) and "sofa_fit" in scene:
            scene = {k: v for k, v in scene.items() if k != "sofa_fit"}
        room = Scene.model_validate(scene)
        basket = shopping(room.model_dump())
    except ValueError:
        warnings.append("Проверьте размеры и выбранные артикулы.")
        return _totals([], estimate, warnings, times, None, None)

    length, width, height, openings = (
        Decimal(str(x)) for x in (room.length, room.width, room.height, room.openings)
    )
    span = max(length, width)
    area = span * height if room.wallpaper else Decimal(0)
    net = 2 * (length + width) * height - openings
    painted = net + openings - area if room.wallpaper else net
    floor = length * width
    selected = {row["category"]: row for row in basket["items"]}
    if "wallpaper" in selected and not room.wallpaper:
        warnings.append("Обои в выборе отключены в сцене и не включены в расчёт.")
    for item in selected.values():
        stock = item.get("sale_rolls_at_capture")
        if stock is not None and room.wallpaper:
            if item["quantity"] is not None and item["quantity"] > stock:
                warnings.append(item["note"])
                continue
            warnings.append(
                f"Распродажа. В снимке доступно всего {stock} рулона. Проверьте одну партию."
            )
    if selected or room.wallpaper:
        warnings.append(
            "Карточки магазинов на 16.12.2026. Сверьте цены, партии и колеровку перед заказом."
        )
    if room.wallpaper:
        warnings.append(
            "Обои на одной длинной стене. Проёмы не распределены, поэтому берём полные "
            "площади под окраску и обои. Принята прямая стыковка рисунка."
        )
    tasks = {row["id"]: row for row in work.get("tasks", [])}
    source = estimate.get("lines") or []
    amounts = {
        (row["kind"], row["reference_id"]): row.get("amount_minor") for row in source
    }
    lines = list(_materials(plan, room, selected, painted, floor, amounts))
    if room.scope() or painted > MAX_WALLS_M2:
        warnings.append(
            "Площадь выходит за пределы учебных тарифов. Уточните расценки."
        )
    audit = plan.get("audit")
    if isinstance(audit, dict):
        audit = audit.get("status")
    if work.get("unsupported_requests") or audit in {
        "failed",
        "incomplete",
    }:
        warnings.append(
            "Исходный план требует уточнений. Замечания аудита остаются в силе."
        )
    for task_id, (category, name) in TASKS.items():
        task = tasks.get(task_id, {})
        hours = task.get("labor_hours")
        minutes = _ceil(Decimal(hours) * 60) if hours else None
        amount = amounts.get(("labor", task_id))
        note = "Фиксированная ставка за комнату."
        if (category == "paint" and max(net, painted) > MAX_WALLS_M2) or (
            category == "laminate" and floor > MAX_FLOOR_M2
        ):
            amount = None
        if category == "paint" and minutes and room.wallpaper:
            minutes = _ceil(minutes * painted / net)
            note += " Время окраски пересчитано пропорционально площади."
        if category == "laminate" and minutes:
            minutes = 720 if room.layout == "diagonal" else 480
            note += (
                " Диагональная укладка."
                if room.layout == "diagonal"
                else " Прямая укладка."
            )
        times[task_id] = minutes
        lines.append(_line("labor", category, name, amount, minutes, "мин", note))
    times["wallpaper-task"] = 0
    if room.wallpaper:
        hours = tasks.get("paint-task", {}).get("labor_hours")
        extra, times["wallpaper-task"] = _wallpaper(
            selected.get("wallpaper"),
            span,
            area,
            amounts.get(("labor", "paint-task")),
            Decimal(hours) * 60 if hours else None,
        )
        lines.extend(extra)
        warnings.append(
            "Оклейка по условной минутной ставке маляра. Сушка клея 24 ч сверх времени работ. "
            "Прежняя дата окончания требует пересчёта."
        )
    deliveries = [
        row.get("amount_minor") for row in source if row["kind"] == "delivery"
    ]
    delivery = _sum(deliveries) if deliveries else None
    note = (
        "Допущение для сравнения. Использована доставка из базовой сметы. "
        "Стоимость доставки из магазинов неизвестна."
        if delivery is not None
        else "Стоимость доставки неизвестна. Уточните её для расчёта итога."
    )
    lines.append(
        _line("delivery", "delivery", "Доставка", delivery, 1, "сценарий", note)
    )
    warnings.append(note)
    if "sofa" in selected:
        lines.append(_retail(selected["sofa"]))
        if selected["sofa"]["quantity"] is None:
            warnings.append(selected["sofa"]["note"])
        else:
            warnings.append("Мебель учтена отдельно от ремонта и резерва.")
    _pack_needs(lines, selected, room, floor, painted, area, span, height)
    suppliers = {}
    for row in lines:
        if row["product_id"]:
            supplier = suppliers.setdefault(row["source"], {
                "shop": row["source"], "skus": [], "delivery_minor": None,
                "available_on": None, "availability": "unknown",
            })
            supplier["skus"].append(row["sku"])
    if suppliers:
        region = (plan.get("brief") or {}).get("region") or "не указан"
        warnings.append(
            f"Регион проекта — {region}. Отдельно уточните наличие, дату и цену доставки "
            f"у продавцов ({', '.join(suppliers)}). Дополнительные доставки в итог не включены."
        )
        if "paint" in selected:
            warnings.append("Колеровка не включена. Сверьте базу и пробный выкрас с выбранным цветом стены.")
        if "laminate" in selected:
            warnings.append("Сверьте декор и партию ламината по артикулу. Цвет в визуализации условный.")
    result = _totals(lines, estimate, warnings, times, area, painted)
    result["retail_suppliers"] = list(suppliers.values())
    return result
