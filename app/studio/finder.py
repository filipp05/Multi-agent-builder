"""Short-lived, owner-scoped web references. External offers never become catalog SKUs."""

import asyncio
from collections import OrderedDict
from time import monotonic
from uuid import uuid4

from app.studio.catalog import sofa_fit
from app.studio.furniture import SOFAS
from app.studio.product_search import search_products


class ProductFinder:
    def __init__(self, directory):
        self.directory = directory
        self.client = None
        self.refs = OrderedDict()
        self.slots = asyncio.Semaphore(3)

    def lookup(self, owner, key):
        if key in SOFAS:
            return SOFAS[key]
        item = self.refs.get((owner, key))
        if not item or item[0] <= monotonic():
            raise ValueError("Ссылка на примерку устарела. Повторите поиск товара.")
        return item[1]

    async def find(self, owner, room, *, online=False, **filters):
        if online:
            if not (
                filters.get("query", "").strip()
                or filters.get("url", "").strip()
                or filters.get("category")
            ):
                raise ValueError("Что искать? Укажите товар или публичную ссылку магазина.")
            if self.client is None:
                from app.studio.web_search import WebSearch

                self.client = WebSearch.from_env(self.directory)
            if self.slots.locked():
                raise ValueError("Поиск сейчас занят. Повторите через минуту.")
            async with self.slots:
                result = await self.client.search(**filters)
        else:
            result = search_products(**filters)

        result["source"] = "web" if online else "catalog"
        scene = room and room["scene"]
        if room:
            result.update(room_id=room["id"], version=room["version"])
        for p in result["products"]:
            if p.get("category") != "sofa":
                continue
            dims = p.get("dimensions_cm")
            if (
                not isinstance(dims, list)
                or len(dims) != 3
                or not all(type(x) is int and 0 < x <= 1500 for x in dims)
            ):
                p["question"] = "Каковы ширина, глубина и высота дивана в сантиметрах?"
                continue
            if online:
                ref = "web-" + uuid4().hex
                self.refs[(owner, ref)] = (monotonic() + 1800, dict(p))
                while len(self.refs) > 512:
                    self.refs.popitem(last=False)
                p["preview_product_id"] = ref
            else:
                p["preview_product_id"] = p["id"]
            if scene:
                p["sofa_fit"] = sofa_fit(scene, p)
                p["selected"] = not online and p.get("id") in scene.get("products", [])
            else:
                p["question"] = (
                    "Для примерки нужны длина, ширина, высота комнаты и площадь проёмов в м² (0, если их нет)."
                )
        return result
