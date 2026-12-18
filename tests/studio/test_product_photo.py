"""Offline checks for standalone Studio product photos and Gemini's wire format."""

import base64
import json
from uuid import uuid4

import httpx
import pytest
from playwright.sync_api import expect
from test_connector import CREATE, OTHER_WEB, PNG, ROOMS, WEB, wait_web
from test_studio_browser import button, example, fits

from app.providers.budget import Budget
from app.providers.gemini import GeminiImageModel

pytest_plugins = ("test_connector", "test_studio_browser")


def url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


def room_path(client):
    data = {
        "name": CREATE["name"],
        "kind": CREATE["kind"],
        "action_id": uuid4().hex,
        "brief": {"text": CREATE["text"]},
    }
    res = client.post(ROOMS, headers=WEB, json=data)
    assert res.status_code == 200
    path = ROOMS + "/" + res.json()["id"]
    wait_web(client, path)
    return path


def change(client, path, status=200, **args):
    version = client.get(path, headers=WEB).json()["version"]
    cmd = {"action": "render", "action_id": uuid4().hex, "version": version, **args}
    res = client.post(path, headers=WEB, json=cmd)
    assert res.status_code == status, res.text[:250]
    if status == 200:
        return wait_web(client, path)


def test_photo_changes_same_room_and_restore_without_duplicate_billing(client, tmp_path):
    studio = client.app.state.studio
    requests = []

    def serve(request):
        body = json.loads(request.content)
        requests.append(body["input"])
        part = {"type": "image", "mime_type": "image/png", "data": base64.b64encode(PNG).decode()}
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "steps": [{"type": "model_output", "content": [part]}],
                "usage": {
                    "total_input_tokens": 10,
                    "total_output_tokens": 20,
                    "total_thought_tokens": 0,
                },
            },
        )

    studio.images = GeminiImageModel(
        budget=Budget(tmp_path / "offline.sqlite3", "5"),
        token="offline",
        transport=httpx.MockTransport(serve),
    )
    path = room_path(client)
    second = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    )
    original = change(client, path)
    a = change(client, path, reference=url(PNG), snapshot=url(second))
    b = change(client, path, reference=url(second))
    assert a["render"]["has_reference"] and b["render"]["has_reference"]
    assert len({x["render"]["id"] for x in (original, a, b)}) == 3
    assert len(b["image_options"]) == 3
    assert [base64.b64decode(p["data"]) for p in requests[1][:-1]] == [second, PNG]
    assert "Image 2 is a product photograph" in requests[1][-1]["text"]
    assert [base64.b64decode(p["data"]) for p in requests[2][:-1]] == [second]
    assert "Image 1 is a product photograph" in requests[2][-1]["text"]
    assert url(PNG) not in json.dumps(b)
    assert change(client, path, reference=url(PNG))["render"] == a["render"]
    choice = "photo:" + b["render"]["id"]
    assert change(client, path, target=choice)["render"] == b["render"]
    assert change(client, path, target=choice)["version"] == 6
    assert client.get(path, headers=OTHER_WEB).status_code == 404
    change(client, room_path(client), 409, target=choice)
    change(client, path, action="product", target="sofa-arklow")
    change(client, path, 409, target=choice)
    restored = change(client, path, action="restore", target="1")
    assert restored["render"] == b["render"]
    assert change(client, path)["render"] == b["render"]
    assert change(client, path, target="base")["render"] == original["render"]
    new_scene = change(client, path, action="product", target="sofa-pipel")
    assert new_scene["previous_image"] == original["render"]["id"]
    assert len(requests) == 3


@pytest.mark.parametrize(
    "bad", ["https://invalid.example", url(PNG[:8] + PNG[-12:]), url(PNG + b"x")]
)
def test_bad_reference_cannot_fall_back_to_paid_render(client, bad):
    path = room_path(client)
    change(client, path, 422, reference=bad)
    assert not client.app.state.studio.images.calls


def test_rejected_sofa_never_triggers_paid_render(client, monkeypatch):
    path = room_path(client)
    studio = client.app.state.studio
    view = studio.view

    def too_small(owner, rid):
        data = view(owner, rid)
        data["scene"]["sofa_fit"] = {"fits": False, "message": "Нет места"}
        return data

    monkeypatch.setattr(studio, "view", too_small)
    change(client, path, 409, reference=url(PNG))
    assert not studio.images.calls


def test_preview_is_local_and_existing_photo_can_be_replaced(studio):
    page, images = studio
    example(page)
    button(page, "Создать фото · платный вызов Gemini").click()
    expect(page.locator("#stage img")).to_be_visible()
    page.get_by_text("Примерить товар по фото", exact=True).click()
    upload = page.get_by_label("Фото товара", exact=True)
    file = {"name": "item.png", "mimeType": "image/png", "buffer": PNG}
    upload.set_input_files(file)
    preview = page.get_by_alt_text("Выбранное фото товара")
    expect(preview).to_be_visible()
    assert len(images.calls) == 1
    button(page, "Убрать фото").click()
    expect(preview).to_have_count(0)
    upload.set_input_files(file)
    expect(preview).to_be_visible()
    fits(page, 320)
    button(page, "Примерить по фото · платный вызов Gemini").click()
    button(page, "Без фото товара").click()
    expect(button(page, "Без фото товара")).to_be_disabled()
    assert len(images.calls) == 2 and len(images.calls[1]) == 1


def test_failed_photo_keeps_last_ready_and_requires_manual_retry(client):
    path = room_path(client)
    studio = client.app.state.studio
    original = change(client, path)

    async def fail(prompt, *, references):
        raise RuntimeError("offline")

    generate = studio.images.generate
    studio.images.generate = fail
    failure = change(client, path, reference=url(PNG))
    assert failure["render"]["state"] == "failed"
    assert failure["previous_image"] == original["render"]["id"]
    assert failure["image_options"] == original["image_options"]
    studio.images.generate = generate
    change(client, path, 409)
    assert change(client, path, reference=url(PNG))["render"]["state"] == "ready"
    assert studio.images.calls == [[], [PNG]]


def test_no_accidental_purchase_after_reference_or_stale_retry(client):
    path = room_path(client)
    first = change(client, path, reference=url(PNG))
    assert change(client, path) == first
    assert change(client, path, snapshot=url(PNG)) == first
    change(client, path, 409, reference=url(PNG), version=1)
    change(client, path, 409, target="unknown")
    change(client, path, 409, target="base", reference=url(PNG))
    images = client.app.state.studio.images
    assert images.calls == [[PNG]]
    assert change(client, path, target="base")["render"]["has_reference"] is False
    assert images.calls == [[PNG], []]
