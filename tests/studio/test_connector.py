"""Integration checks with real HTTP, persistence and deterministic offline providers."""

import base64
import json
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from app.brief.model import ModelReply
from app.main import create_app

SERVICE = {"x-service-key": "offline-service-" * 3}
CHAT = {**SERVICE, "x-user-id": "alice"}
WEB = {**SERVICE, "x-studio-user": "alice"}
OTHER_CHAT = {**CHAT, "x-user-id": "bob"}
OTHER_WEB = {**WEB, "x-studio-user": "bob"}
ROOMS = "/studio/api/rooms"
CREATE = {
    "name": "Гостиная",
    "text": "Комната 5 × 4 м, высота 2.7 м, проёмы 3 м²",
    "kind": "living",
    "action_id": "create",
}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class Measurements:
    def __init__(self):
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        source = request.data["inputs"][0]
        assert source["text"] == CREATE["text"]
        values = {
            "length_m": "5",
            "width_m": "4",
            "height_m": "2.7",
            "openings_m2": "3",
        }
        facts = [
            {
                "field_path": "room." + key,
                "value": value,
                "input_id": source["id"],
                "quote": source["text"],
            }
            for key, value in values.items()
        ]
        return ModelReply(
            {"candidates": facts, "ambiguities": [], "unsupported_requests": []},
            {"provider": "offline"},
        )


class Pictures:
    model = "local-pixel"
    configured = True

    def __init__(self):
        self.calls = []

    async def generate(self, prompt, *, references):
        self.calls.append(references)
        return PNG


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RENOVATION_MCP_SECRET", SERVICE["x-service-key"])
    with TestClient(
        create_app(data_dir=tmp_path, model=Measurements(), images=Pictures())
    ) as session:
        yield session


def rpc(client, method, params=None, headers=CHAT):
    payload = {"jsonrpc": "2.0", "id": 42, "method": method, "params": params or {}}
    response = client.post("/mcp", json=payload, headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["jsonrpc"] == "2.0" and data["id"] == 42
    return data


def tool(client, name, args=None, headers=CHAT, *, error=False):
    result = rpc(client, "tools/call", {"name": name, "arguments": args or {}}, headers)["result"]
    if error:
        assert result.get("isError") and "structuredContent" not in result
        return result["content"][0]["text"]
    assert not result.get("isError"), result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def wait_web(client, path):
    stop = monotonic() + 5
    while monotonic() < stop:
        data = client.get(path, headers=WEB).json()
        if (
            data["status"] not in {"running", "queued"}
            and (data["render"] or {}).get("state") != "pending"
        ):
            return data
        sleep(0.01)
    pytest.fail("Offline room did not settle")


def test_mcp_discovery_and_widget_require_the_correct_identity(client):
    init = rpc(client, "initialize", {"protocolVersion": "2025-06-18"}, SERVICE)["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert {"tools", "resources"} <= init["capabilities"].keys()
    tools = rpc(client, "tools/list", headers=SERVICE)["result"]["tools"]
    by_name = {item["name"]: item for item in tools}
    assert {
        "new_room",
        "change_room",
        "apartment",
        "products",
        "show_room",
    } <= by_name.keys()
    assert by_name["show_room"]["annotations"]["readOnlyHint"]
    assert not by_name["change_room"]["annotations"]["readOnlyHint"]
    assert {n for n, t in by_name.items() if "_meta" in t} == {"show_room", "apartment"}
    for name in ("room_status", "list_rooms"):
        assert by_name[name]["annotations"]["readOnlyHint"]
    uri = by_name["show_room"]["_meta"]["ui"]["resourceUri"]
    assert uri in [
        r["uri"] for r in rpc(client, "resources/list", headers=SERVICE)["result"]["resources"]
    ]
    (page,) = rpc(client, "resources/read", {"uri": uri})["result"]["contents"]
    assert page["mimeType"] == "text/html;profile=mcp-app"
    assert "ui/initialize" in page["text"] and "/*ROOM_BUNDLE*/" not in page["text"]
    assert "/*THREE_BUNDLE*/" not in page["text"]
    assert SERVICE["x-service-key"] not in page["text"]
    assert (
        client.post(
            "/mcp",
            headers=SERVICE,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        ).status_code
        == 202
    )
    assert (
        client.post("/mcp", json={"jsonrpc": "2.0", "method": "initialize", "id": 1}).status_code
        == 403
    )
    for headers in (
        SERVICE,
        WEB,
        {**CHAT, "x-service-key": "invalid"},
        {**CHAT, "x-user-id": "bad user"},
    ):
        for method in ("tools/call", "resources/read"):
            assert (
                client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": method, "id": 1},
                ).status_code
                == 403
            )
    for headers in ({}, SERVICE, CHAT, {**WEB, "x-service-key": "invalid"}):
        assert client.get("/studio/api", headers=headers).status_code == 403


def test_mcp_owner_isolation_and_idempotent_versioned_changes(client):
    room = tool(client, "new_room", CREATE)
    rid = room["id"]
    assert room["scene"]["length"] == 5 and room["version"] == 1
    assert tool(client, "new_room", CREATE) == room
    assert client.app.state.studio.model.calls == 1
    tool(client, "new_room", {**CREATE, "name": "Подмена"}, error=True)
    assert tool(client, "apartment", headers=OTHER_CHAT)["rooms"] == []
    assert client.get("/studio/api", headers=WEB).json()["rooms"] == []
    assert client.get(f"{ROOMS}/{rid}", headers=WEB).status_code == 404
    assert (
        client.get(f"{ROOMS}/{rid}/baskets?version=1&run=unknown", headers=WEB).status_code == 404
    )
    save = {"action_id": "save", "version": 1, "key": "0" * 64, "run": "other"}
    assert client.post(f"{ROOMS}/{rid}/baskets", json=save, headers=WEB).status_code == 404
    assert client.post(f"{ROOMS}/{rid}/baskets", json=save, headers=CHAT).status_code == 403
    assert tool(client, "new_room", CREATE, OTHER_CHAT)["id"] != rid
    assert tool(client, "show_room", {"room_id": rid}, OTHER_CHAT, error=True)
    cmd = {
        "room_id": rid,
        "action": "product",
        "target": "oak-natural",
        "action_id": "add",
        "version": 1,
    }
    tool(client, "change_room", cmd, OTHER_CHAT, error=True)
    tool(client, "change_room", {**cmd, "owner": "alice"}, OTHER_CHAT, error=True)
    assert tool(client, "room_status", {"room_id": rid}) == room
    updated = tool(client, "change_room", cmd)
    assert updated["version"] == 2 and updated["scene"]["products"] == ["oak-natural"]
    assert updated["shopping"]["items"][0]["quantity"] == 12
    assert tool(client, "change_room", cmd) == updated
    tool(client, "change_room", {**cmd, "action_id": "stale"}, error=True)
    tool(client, "change_room", {**cmd, "version": 2, "target": "oak-smoke"}, error=True)
    assert tool(client, "room_status", {"room_id": rid}) == updated
    assert len(tool(client, "apartment")["rooms"]) == 1


@pytest.mark.parametrize(
    "optional", [{"text": None}, {"target": None}, {"text": None, "target": None}]
)
def test_mcp_null_optionals_match_omitted_fields_on_retry(client, optional):
    rid = tool(client, "new_room", CREATE)["id"]
    cmd = {"room_id": rid, "version": 1, "action": "render", "action_id": "draw"}
    rendered = tool(client, "change_room", {**cmd, **optional})
    assert rendered["render"]["state"] == "ready"
    assert tool(client, "change_room", cmd) == rendered
    assert client.app.state.studio.images.calls == [[]]
    # Required fields still reject null and an unknown target stays invalid.
    tool(client, "change_room", {**cmd, "action_id": None, "version": 2}, error=True)
    tool(
        client,
        "change_room",
        {**cmd, "action_id": "new", "action": "product", "target": None, "version": 2},
        error=True,
    )
    assert tool(client, "room_status", {"room_id": rid}) == rendered


def test_mcp_render_is_idempotent_and_image_access_requires_owner_and_room(client):
    rid = tool(client, "new_room", CREATE)["id"]
    cmd = {"room_id": rid, "version": 1, "action": "render", "action_id": "draw"}
    rendered = tool(client, "change_room", cmd)
    assert rendered["render"]["state"] == "ready"
    assert tool(client, "change_room", cmd) == rendered
    assert client.app.state.studio.images.calls == [[]]
    key = rendered["render"]["id"]
    uri = f"studio://images/{rid}/{key}.png"
    (content,) = rpc(client, "resources/read", {"uri": uri})["result"]["contents"]
    assert content["mimeType"] == "image/png" and base64.b64decode(content["blob"]) == PNG
    assert rpc(client, "resources/read", {"uri": uri}, OTHER_CHAT)["error"]["code"] == -32002
    assert client.get(f"{ROOMS}/{rid}/images/{key}", headers=WEB).status_code == 404
    other = tool(client, "new_room", {**CREATE, "action_id": "second"})["id"]
    for wrong in (
        uri.replace(rid, other),
        uri.replace(key, "0" * 64),
        "studio://images/other.png",
    ):
        assert rpc(client, "resources/read", {"uri": wrong})["error"]["code"] == -32002


def test_studio_owner_and_version_checks_include_images_and_command_retries(client):
    data = {
        "name": CREATE["name"],
        "kind": CREATE["kind"],
        "action_id": CREATE["action_id"],
        "brief": {"text": CREATE["text"]},
    }
    assert client.post(ROOMS, headers=WEB, json={**data, "owner": "bob"}).status_code == 422
    created = client.post(ROOMS, headers=WEB, json=data)
    assert created.status_code == 200
    rid = created.json()["id"]
    path = f"{ROOMS}/{rid}"
    room = wait_web(client, path)
    assert client.post(ROOMS, headers=WEB, json=data).json() == room
    assert client.post(ROOMS, headers=WEB, json={**data, "name": "Другая"}).status_code == 409
    assert client.get(path, headers=OTHER_WEB).status_code == 404
    assert client.get("/studio/api", headers=OTHER_WEB).json()["rooms"] == []
    assert tool(client, "apartment")["rooms"] == []
    tool(client, "show_room", {"room_id": rid}, error=True)
    cmd = {"action_id": "draw", "version": 1, "action": "render"}
    assert client.post(path, headers=OTHER_WEB, json=cmd).status_code == 404
    assert client.post(path, headers=WEB, json={**cmd, "owner": "alice"}).status_code == 422
    assert client.post(path, headers=WEB, json=cmd).status_code == 200
    ready = wait_web(client, path)
    assert ready["version"] == 2 and ready["render"]["state"] == "ready"
    assert client.post(path, headers=WEB, json=cmd).json() == ready
    assert client.app.state.studio.images.calls == [[]]
    assert client.post(path, headers=WEB, json={**cmd, "action_id": "stale"}).status_code == 409
    assert (
        client.post(
            path,
            headers=WEB,
            json={**cmd, "version": 2, "action": "restore", "target": "1"},
        ).status_code
        == 409
    )
    key = ready["render"]["id"]
    image = client.get(f"{path}/images/{key}", headers=WEB)
    assert image.content == PNG and image.headers["content-type"] == "image/png"
    assert image.headers["cache-control"] == "private, no-store"
    assert client.get(f"{path}/images/{key}", headers=OTHER_WEB).status_code == 404
    uri = f"studio://images/{rid}/{key}.png"
    assert rpc(client, "resources/read", {"uri": uri})["error"]["code"] == -32002
    assert client.get(path, headers=WEB).json() == ready


def test_mcp_one_presentation_for_a_multi_step_turn(client):
    tools = rpc(client, "tools/list", headers=SERVICE)["result"]["tools"]
    visible = {t["name"] for t in tools if t.get("_meta", {}).get("ui")}
    opened = []

    def step(name, /, **args):
        if name in visible:
            opened.append(name)
        return tool(client, name, args)

    room = step("new_room", **CREATE)
    rid = room["id"]
    assert step("list_rooms")["rooms"] == [
        {"id": rid, "version": 1, "name": CREATE["name"], "kind": "living"}
    ]
    assert tool(client, "list_rooms", headers=OTHER_CHAT)["rooms"] == []
    assert tool(client, "room_status", {"room_id": rid}, OTHER_CHAT, error=True)
    state = step("room_status", room_id=rid)
    changed = step(
        "change_room",
        room_id=rid,
        version=state["version"],
        action_id="paper",
        action="product",
        target="paper-leaves",
    )
    assert changed["version"] == 2 and changed["scene"]["wallpaper"]
    assert "comparison_scene" not in changed
    assert step("room_status", room_id=rid) == changed
    assert not opened
    card = step("show_room", room_id=rid)
    assert opened == ["show_room"]
    assert "show_room" in room["view_hint"] and "show_room" in changed.pop("view_hint")
    assert "view_hint" not in card
    assert all(card[key] == value for key, value in changed.items())
    assert card["comparison_scene"]["revision"] == 1
    assert not card["comparison_scene"]["scene"]["wallpaper"]
    assert client.app.state.studio.model.calls == 1
    assert not client.app.state.studio.images.calls
