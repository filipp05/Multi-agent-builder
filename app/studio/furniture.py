"""Fit one straight sofa against the long wall of a rectangular room."""

from app.studio.catalog import product_list, sofa_fit

SOFAS = {p["id"]: p for p in product_list() if p["category"] == "sofa"}


def sofa_id(finish):
    return next((pid for pid in finish.get("products", []) if pid in SOFAS), None)


def attach_sofa(scene, finish):
    if scene and (key := sofa_id(finish)):
        scene["sofa_fit"] = sofa_fit(scene, SOFAS[key])


def preview_sofa(scene, product):
    if not scene:
        raise ValueError(
            "Для примерки укажите длину, ширину, высоту комнаты и площадь проёмов в м² (0, если их нет)."
        )
    fields = (
        "length",
        "width",
        "height",
        "openings",
        "kind",
        "wall",
        "floor",
        "sofa",
        "layout",
        "wallpaper",
    )
    preview = {k: scene[k] for k in fields}
    preview.update(furniture=True, sofa_fit=sofa_fit(scene, product))
    return {
        "revision": 0,
        "scene": preview,
        "product": {k: product.get(k) for k in ("name", "price_minor", "checked_on")},
    }
