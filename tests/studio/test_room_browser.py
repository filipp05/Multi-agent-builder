"""Browser-only renderer checks. No external servers, credentials or model calls."""

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[2] / "app" / "studio" / "web"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    p = browser.new_page(viewport={"width": 720, "height": 510}, has_touch=True)
    errors, requests = [], []
    p.on("pageerror", lambda exc: errors.append(str(exc)))
    p.on("request", lambda request: requests.append(request.url))
    p.route("**/*", lambda route: route.abort())
    p.set_content(
        '<style>body{margin:0}#room{width:100%;height:100vh}</style><div id="room"></div>'
    )
    p.add_script_tag(path=str(WEB / "vendor" / "three.js"))
    p.add_script_tag(path=str(WEB / "room.js"))
    yield p
    p.close()
    assert not errors
    assert not requests


def mount(page, **spec):
    return page.evaluate(
        """s => {
        window.view = mountRoom(document.getElementById("room"),s);
        return document.querySelector("[data-room-mode]").dataset.roomMode;
    }""",
        spec,
    )


def snapshot(page):
    return page.evaluate("view.snapshot()")


def test_webgl_snapshot_variants_and_repeated_dispose(page):
    assert mount(page) == "webgl"
    original = snapshot(page)
    assert original.startswith("data:image/png;base64,")
    assert len(original) > 10_000
    for changes in (
        {"wall": "#728b9f"},
        {"sofa": "#f09266"},
        {"floor": "#744220"},
        {"kind": "bedroom"},
        {"wallpaper": True},
        {"furniture": False},
        {"layout": "diagonal"},
        {"height": 3.2, "length": 4.1, "width": 3.5},
    ):
        assert mount(page, **changes) == "webgl"
        assert snapshot(page) != original
        assert page.locator("canvas").count() == 1
    page.evaluate("view.dispose(); view.dispose()")
    assert snapshot(page) is None
    assert page.locator("#room > *").count() == 0


def test_controls_drag_zoom_resize_and_reset(page):
    assert mount(page) == "webgl"
    original = snapshot(page)
    page.mouse.move(150, 195)
    page.mouse.down()
    page.mouse.move(245, 283, steps=4)
    page.mouse.up()
    moved = snapshot(page)
    assert moved != original
    page.get_by_role("button", name="Приблизить").click()
    assert snapshot(page) != moved
    page.get_by_role("button", name="Исходный ракурс").click()
    assert snapshot(page) == original
    page.locator("canvas").press("ArrowLeft")
    assert snapshot(page) != original
    page.locator("canvas").press("0")
    assert snapshot(page) == original
    page.set_viewport_size({"width": 340, "height": 300})
    page.wait_for_function("document.querySelector('canvas').width === 340")
    assert page.evaluate("document.documentElement.scrollWidth <= 340")
    assert len(snapshot(page)) > 1_000


def test_fallback_keeps_camera_after_context_loss(page):
    assert mount(page) == "webgl"
    page.locator("canvas").dispatch_event("webglcontextlost")
    assert page.locator("[data-room-mode=svg] svg").count() == 1
    assert snapshot(page) is None
    before = page.locator("polygon").first.get_attribute("points")
    page.get_by_role("button", name="Повернуть влево").click()
    page.wait_for_function(
        "p => document.querySelector('polygon').getAttribute('points') !== p", arg=before
    )


def test_svg_no_webgl_safe_inputs_and_pinch(page):
    page.evaluate("HTMLCanvasElement.prototype.getContext = () => null")
    assert (
        mount(
            page,
            wall='"><script>window.unsafe=1</script>',
            floor="url(https://example.test/)",
            sofa="#decaff",
            length="nan",
            width=0,
            height=[],
            layout="diagonal",
        )
        == "svg"
    )
    assert not page.locator("svg script,svg image,svg [fill*=url]").count()
    assert page.evaluate("typeof window.unsafe") == "undefined"
    assert snapshot(page) is None
    first = page.locator("polygon").first
    before = first.get_attribute("points")
    assert "NaN" not in before
    cdp = page.context.new_cdp_session(page)

    def send(kind, points):
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    left = {"id": 0, "x": 110, "y": 120}
    send("touchStart", [left, {"id": 1, "x": 240, "y": 120}])
    send("touchMove", [left, {"id": 1, "x": 350, "y": 120}])
    send("touchEnd", [])
    page.wait_for_function(
        "p => document.querySelector('polygon').getAttribute('points') !== p", arg=before
    )
    assert mount(page, wallpaper=True, kind="bedroom") == "svg"
    assert page.locator("svg").count() == 1
    assert page.locator("polygon").count() > 90
