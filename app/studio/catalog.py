"""Opt-in shopping list from a dated retail snapshot, independent of the demo estimate."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
from pathlib import Path


_PRODUCTS = {
    p["id"]: p
    for p in json.loads(Path(__file__).with_name("products.json").read_text(encoding="utf-8"))
}
_FLOOR_WASTE = {"straight": 10, "diagonal": 15}
_TRIM_M = Decimal("0.10")


def product_list() -> list[dict]:
    """Copies prevent a UI or model adapter from changing prices between requests."""
    return deepcopy(list(_PRODUCTS.values()))


def _metres(scene, key):
    value = scene.get(key)
    if value is None:
        return None
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError(f"Проверьте размер {key}.") from exc
    if not number.is_finite() or number < 0 or (number == 0 and key != "openings"):
        raise ValueError(f"Проверьте размер {key}.")
    if number > 1_000_000 or (number and number < Decimal("0.000001")):
        raise ValueError(f"Проверьте масштаб {key}.")
    return number


def _ceil(value):
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def _fmt(number):
    return format(number.normalize(), "f").replace(".", ",")


def _rolls(product, span, height):
    repeat = Decimal(str(product["repeat_m"]))
    strip = height + _TRIM_M
    if repeat:
        strip = _ceil(strip / repeat) * repeat
    strips = _ceil(span / Decimal(str(product["width_m"])))
    per_roll = int(Decimal(str(product["roll_m"])) // strip)
    if not per_roll:
        return None, "Из рулона нельзя выкроить полную полосу. Проверьте высоту."
    quantity = (strips + per_roll - 1) // per_roll
    return quantity, (
        f"Одна стена {_fmt(span)} м. Полосы по {_fmt(strip)} м с подрезкой и раппортом. "
        f"Нужно {strips}, из рулона выходит {per_roll}. Стыковку рисунка уточнить."
    )


def sofa_fit(scene, product):
    length, width, height = (
        int(Decimal(str(scene[k])) * 100) for k in ("length", "width", "height")
    )
    wall, side = max(length, width), min(length, width)
    w, d, h = product["dimensions_cm"]
    margins = (wall - w, side - d, height - h)
    missing = [
        f"{label} {-margin} см"
        for label, margin in zip(
            ("по длине стены", "по глубине", "по высоте"), margins, strict=True
        )
        if margin < 0
    ]
    message = (
        "Не хватает " + ", ".join(missing) + "."
        if missing
        else f"Вдоль стены останется {wall - w} см, перед диваном {side - d} см. Двери, проходы и выступы проверьте отдельно."
    )
    return {
        "name": product["name"],
        "dimensions_cm": [w, d, h],
        "fits": not missing,
        "wall_axis": "length" if length >= width else "width",
        "clearance_cm": max(0, side - d),
        "message": message,
    }


def _quantity(product, scene):
    kind = product["category"]
    if kind == "sofa":
        dims = {k: _metres(scene, k) for k in ("length", "width", "height")}
        if all(dims.values()):
            fit = sofa_fit(dims, product)
            if not fit["fits"]:
                return None, fit["message"] + " Уберите диван или выберите другой."
        return 1, "Отдельная покупка. Проверьте габариты, проходы и место в комнате."
    length, width = _metres(scene, "length"), _metres(scene, "width")
    if length is None or width is None:
        return None, "Укажите длину и ширину комнаты."
    if kind == "laminate":
        layout = scene.get("layout")
        if not isinstance(layout, str) or layout not in _FLOOR_WASTE:
            return None, "Выберите прямую или диагональную укладку."
        waste = _FLOOR_WASTE[layout]
        need = length * width * (100 + waste) / 100
        return _ceil(need / Decimal(str(product["pack_m2"]))), (
            f"{_fmt(need)} м² с запасом {waste}%. Округление до полных упаковок."
        )

    height = _metres(scene, "height")
    if height is None:
        return None, "Укажите высоту комнаты."
    openings = _metres(scene, "openings")
    gross = 2 * (length + width) * height
    if openings is not None and openings >= gross:
        raise ValueError("Площадь проёмов должна быть меньше площади стен.")
    paper = scene.get("wallpaper", False)
    if not isinstance(paper, bool):
        raise ValueError("Уточните вариант отделки стены.")
    if kind == "wallpaper":
        if not paper:
            return None, "Включите оклейку стены или уберите обои из выбора."
        return _rolls(product, max(length, width), height)
    if kind == "paint":
        if not paper and openings is None:
            return None, "Укажите площадь проёмов. Если их нет, введите 0."
        area = gross - (max(length, width) * height if paper else openings)
        coverage = product["coverage_min_m2_l"] * product["litres"]
        cans = _ceil(area * 2 / coverage)
        return cans, (
            f"{_fmt(area)} м² в два слоя. Для запаса берём нижнюю границу "
            f"покрытия {product['coverage_min_m2_l']} м²/л. Колеровка отдельно."
        )
    raise ValueError("Неизвестный вид товара.")


def shopping(scene: dict) -> dict:
    """Quote only explicit choices. Never substitute an alternative or price missing inputs at zero."""
    selected = scene.get("products", [])
    if not isinstance(selected, list):
        raise ValueError("Передайте список выбранных товаров.")
    items, warnings, categories = [], [], set()
    for product_id in selected:
        if not isinstance(product_id, str) or product_id not in _PRODUCTS:
            raise ValueError("Неизвестный товар. Выберите позицию из каталога.")
        product = _PRODUCTS[product_id]
        category = product["category"]
        if category in categories:
            raise ValueError("Выберите один товар в каждой категории.")
        categories.add(category)
        quantity, note = _quantity(product, scene)
        total = None if quantity is None else quantity * product["price_minor"]
        stock = product.get("sale_rolls_at_capture")
        if stock is not None and quantity is not None and quantity > stock:
            total = None
            note += (
                f" Нужно {quantity} рул., на распродаже было {stock}. Уточните цену всей партии."
            )
            warnings.append(note)
        items.append(
            {**deepcopy(product), "quantity": quantity, "total_minor": total, "note": note}
        )
        if quantity is None:
            warnings.append(f"{product['name']}. {note}")
        if "sale_rolls_at_capture" in product:
            stock = product["sale_rolls_at_capture"]
            warnings.append(
                f"Распродажа {product['name']}. В снимке было {stock} рулона. "
                "До покупки уточните число целых рулонов одной партии."
            )
    if not items:
        warnings.append("Товары пока не выбраны.")
    else:
        warnings.append(
            "Цены из снимка 16.12.2026. Наличие и цены уточните у продавцов. "
            "Сумма только за выбранные товары, без работ, доставки и прочих расходов."
        )
        if scene.get("wallpaper") and categories & {"paint", "wallpaper"}:
            warnings.append("Проёмы по стенам не распределены. Площади взяты без вычета проёмов.")
    subtotal = None
    if items and all(item["total_minor"] is not None for item in items):
        subtotal = sum(item["total_minor"] for item in items)
    return {"items": items, "subtotal_minor": subtotal, "warnings": warnings}
