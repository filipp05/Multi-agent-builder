"""Production MCP boundary, dated catalog, owner-scoped web references, geometry and pricing."""

from copy import deepcopy

import pytest
from test_connector import CREATE, OTHER_CHAT, tool
from test_linked import Model, TestClient, act, create, create_app

from app.studio.catalog import sofa_fit
from app.studio.furniture import SOFAS
from app.studio.product_search import search_products
from app.studio.quote import quote
from app.studio.service import visual_key

pytest_plugins = ("test_connector",)


@pytest.mark.parametrize("divider", ["x", "х", " × ", " X "])
def test_sizes_are_ordered(divider):
    assert search_products(query=f"диван 177{divider}86{divider}72")["products"] == [
        SOFAS["sofa-arklow"]
    ]
    for dims in ("177×177×177", "72x86x177", "160х160"):
        assert not search_products(query="диван " + dims)["products"]


def test_long_wall_and_no_phantom_rounding():
    room = {"length": 0.86, "width": 1.77, "height": 2.7}
    p = SOFAS["sofa-arklow"]
    fit = sofa_fit(room, p)
    assert fit["fits"] and fit["wall_axis"] == "width" and fit["clearance_cm"] == 0
    assert not sofa_fit(dict(room, width=1.769), p)["fits"]
    assert not sofa_fit(dict(room, length=0.85), p)["fits"]
    assert not sofa_fit(dict(room, height=0.71), p)["fits"]


def test_preview_only_then_purchase_once(client):
    room = tool(client, "new_room", CREATE)
    rid = room["id"]
    item = tool(
        client, "products", {"room_id": rid, "url": SOFAS["sofa-arklow"]["url"], "query": None}
    )["products"][0]
    assert item["sofa_fit"]["clearance_cm"] == 314 and not item["selected"]
    args = {"room_id": rid, "preview_product_id": item["preview_product_id"]}
    preview = tool(client, "show_room", args)
    assert (
        preview["panel"] == "space"
        and preview["comparison_scene"]["scene"]["sofa_fit"] == item["sofa_fit"]
    )
    assert preview["version"] == room["version"] and preview["shopping"] == room["shopping"]
    assert not preview["scene"]["products"]
    selected = tool(
        client,
        "change_room",
        {
            "room_id": rid,
            "action_id": "choose",
            "action": "product",
            "target": item["id"],
            "version": room["version"],
        },
    )
    assert selected["scene"]["sofa_fit"] == item["sofa_fit"]
    assert selected["shopping"]["subtotal_minor"] == 6499000
    assert tool(client, "products", {"room_id": rid, "query": "Арклоу"})["products"][0]["selected"]
    assert tool(client, "show_room", {"room_id": rid, "panel": "goods"})["panel"] == "goods"
    manual = tool(client, "show_room", {"room_id": rid, "sofa_cm": [501, 80, 74]})
    assert not manual["comparison_scene"]["scene"]["sofa_fit"]["fits"]
    assert manual["scene"] == selected["scene"]
    tool(client, "show_room", dict(**args, sofa_cm=[123, 80, 74]), error=True)
    tool(client, "show_room", {"room_id": rid, "sofa_cm": [0, 80, 74]}, error=True)


def test_web_is_read_only_scoped_and_expires(client, monkeypatch):
    room = tool(client, "new_room", CREATE)
    finder = client.app.state.studio.finder
    calls = []

    class MockSearch:
        async def search(self, **args):
            calls.append(args)
            item = {k: v for k, v in SOFAS["sofa-arklow"].items() if k != "id"}
            return {"products": [item, dict(item, dimensions_cm=None)]}

    finder.client = MockSearch()
    query = {"query": "диван", "room_id": room["id"], "max_price_minor": 8000000}
    tool(client, "search_web", query, OTHER_CHAT, error=True)
    tool(client, "search_web", {}, error=True)
    assert not calls
    a, b = tool(client, "search_web", query)["products"]
    assert calls == [{"query": "диван", "max_price_minor": 8000000}]
    assert "preview_product_id" not in b and "question" in b
    key = a["preview_product_id"]
    args = {"room_id": room["id"], "preview_product_id": key}
    preview = tool(client, "show_room", args)
    assert preview["comparison_scene"]["scene"]["sofa_fit"] == a["sofa_fit"]
    assert not preview["scene"]["products"]
    second = tool(client, "new_room", CREATE, OTHER_CHAT)
    tool(client, "show_room", dict(args, room_id=second["id"]), OTHER_CHAT, error=True)
    tool(
        client,
        "change_room",
        {
            "room_id": room["id"],
            "action": "product",
            "target": key,
            "version": room["version"],
            "action_id": "web",
        },
        error=True,
    )
    monkeypatch.setattr("app.studio.finder.monotonic", lambda: float("inf"))
    assert "устарела" in tool(client, "show_room", args, error=True)


def test_resize_after_purchase_invalidates_furniture_total_not_repair_or_old_photo(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("RENOVATION_MCP_SECRET", raising=False)
    with TestClient(create_app(data_dir=tmp_path, model=Model())) as c:
        base = create(c, "Гостиная")
        selected = act(c, base, "product", "sofa-arklow")
        q = selected["quote"]
        assert not q["partial"] and q["grand_total_minor"] == base["quote"]["total_minor"] + 6499000
        raw = deepcopy(selected["scene"])
        old = {k: v for k, v in raw.items() if k != "sofa_fit"}
        assert visual_key("id", raw, "model") == visual_key("id", old, "model")
        raw.update(length=1.7, width=1.50)
        # Re-evaluate from dimensions rather than trusting stale display data.
        assert raw["sofa_fit"]["fits"]
        invalid = quote(raw, selected["plan"])
        assert invalid["partial"] and invalid["grand_total_minor"] is None
        assert any("7 см" in msg for msg in invalid["warnings"])
        assert invalid["furniture_minor"] is None


def test_visual_edit_cannot_replace_or_reorder_purchases(client, monkeypatch):
    from app.brief.model import ModelReply
    from app.studio.schema import Finish

    async def wrong_cart(request):
        return ModelReply(
            Finish(
                wall="#337799", furniture=False, products=["sofa-pipel", "paint-oasis"]
            ).model_dump(),
            {},
        )

    room = tool(client, "new_room", CREATE)
    for pid in ["sofa-arklow", "oak-natural"]:
        room = tool(
            client,
            "change_room",
            {
                "room_id": room["id"],
                "version": room["version"],
                "action": "product",
                "target": pid,
                "action_id": pid,
            },
        )
    monkeypatch.setattr(client.app.state.studio.model, "generate", wrong_cart)
    updated = tool(
        client,
        "change_room",
        {
            "room_id": room["id"],
            "version": room["version"],
            "action": "style",
            "text": "Только синие стены",
            "action_id": "blue",
        },
    )
    assert updated["scene"]["wall"] == "#337799"
    assert updated["scene"]["products"] == room["scene"]["products"]
    assert updated["scene"]["sofa_fit"] == room["scene"]["sofa_fit"]
    assert updated["shopping"] == room["shopping"]


def test_missing_action_id_is_actionable_without_duplicate_write(client):
    room = tool(client, "new_room", CREATE)
    message = tool(
        client,
        "change_room",
        {"room_id": room["id"], "version": 1, "action": "answer", "target": "q", "text": "5 м"},
        error=True,
    )
    assert "action_id" in message and "edit" in message
    assert tool(client, "room_status", {"room_id": room["id"]})["version"] == 1
