"""Opt-in live evaluation of the room tools. Run only with an isolated, empty data directory."""

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.pipeline import ACTIVE
from app.studio.connector import call

BRIEF = "Москва. Гостиная 5 на 4 м, высота 2,7 м, площадь проёмов 3 м². Стены и пол подготовлены. Покрасить стены и уложить ламинат. Бюджет на материалы и работы 73 000 рублей. Начало 1 февраля 2027, крайний срок включительно 15 февраля 2027. Хочу тёплый спокойный интерьер."
EDIT = "Мне не нравится цвет стен. Сделай стены шалфейно-зелёными #8E9A73. Измени только стены. Сохрани пол, диван, мебель, товары, укладку и размеры."


async def trial(studio, row):
    owner = "chat:" + uuid4().hex

    async def invoke(tool, **args):
        row["stage"] = args.get("action", tool)
        end = time.monotonic() + 150
        while True:
            result = await call(studio, owner, tool, args)
            s = result["structuredContent"]
            row.update(status=s["status"], plan=(s["plan"] or {}).get("status"))
            if row["status"] not in {"queued", "running"} and row["plan"] not in ACTIVE:
                return s
            if time.monotonic() > end:
                raise TimeoutError
            tool, args = "room_status", {"room_id": s["id"]}

    async def act(current, action, target="", text=""):
        return await invoke(
            "change_room",
            room_id=current["id"],
            version=current["version"],
            action_id=uuid4().hex,
            action=action,
            target=target,
            text=text,
        )

    s = await invoke(
        "new_room", name="Гостиная", kind="living", action_id=uuid4().hex, text=BRIEF
    )
    scene = s["scene"] or {}
    row["geometry"] = [scene.get(k) for k in ("length", "width", "height", "openings")]
    row["budget"] = s["budget_minor"]
    if (
        s["status"] != "ready_to_confirm"
        or row["geometry"] != [5, 4, 2.7, 3]
        or row["budget"] != 7300000
    ):
        return
    s = await act(s, "confirm")
    s = await act(s, "design")
    row["concepts"] = len((s["plan"] or {}).get("options", []))
    s = await act(s, "choose", "calm")
    if not s.get("quote"):
        return
    s = await invoke("show_room", room_id=s["id"])
    row.update(
        amount=s["quote"]["grand_total_minor"],
        partial=s["quote"]["partial"],
        finish=s["schedule_view"]["finish_at"],
        wall=s["scene"]["wall"],
        checks=[f["code"] for f in s["studio_audit"]["findings"]],
        baskets=len(s.get("basket_options", {}).get("baskets", [])),
    )
    t = await act(s, "style", text=EDIT)
    row["edit_ok"] = t["scene"]["wall"].lower() == "#8e9a73"
    row["drift"] = [
        k
        for k in s["scene"]
        if k not in {"description", "wall"} and s["scene"][k] != t["scene"][k]
    ]
    row["visual_drift"] = [
        k
        for k in row["drift"]
        if str(s["scene"][k]).lower() != str(t["scene"][k]).lower()
    ]
    row["same_quote"] = s["quote"] == t["quote"]
    row["same_dates"] = s["schedule_view"] == t.get("schedule_view")
    row["stage"] = "done"


async def evaluate(path):
    import os

    os.environ["RENOVATION_DATA_DIR"] = str(path)
    from app.main import app

    async with app.router.lifespan_context(app):
        for i in range(10):
            start = time.monotonic()
            row = {"trial": i + 1}
            try:
                await trial(app.state.studio, row)
            except Exception as exc:  # noqa: BLE001 - record failures without leaking provider payloads
                row["error"] = type(exc).__name__
                if "Другой расчёт ещё выполняется" in str(exc):
                    row["busy"] = True
            row["seconds"] = round(time.monotonic() - start, 2)
            print(json.dumps(row), flush=True)
        with sqlite3.connect(path / "studio-usage.sqlite3") as db:
            print(
                json.dumps(
                    {
                        "usage": db.execute(
                            "SELECT model,status,count(*),sum(micros) FROM studio_spend GROUP BY model,status"
                        ).fetchall()
                    }
                )
            )


if __name__ == "__main__":
    import os

    if os.getenv("MODEL_PROVIDER") != "openai" or os.getenv("MODEL_BUDGET_USD") != "1":
        raise SystemExit("Set MODEL_PROVIDER=openai and MODEL_BUDGET_USD=1 to opt in.")
    with TemporaryDirectory() as d:
        asyncio.run(evaluate(Path(d)))
