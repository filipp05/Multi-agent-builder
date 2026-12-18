"""Only these paths may be routed to the authenticated studio origin."""

import hmac
import os
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field

from app.brief.model import ModelError
from app.pipeline import ERRORS
from app.project_evidence import Document, Quotes, compare_quotes, measurements
from app.studio.catalog import product_list
from app.studio.schema import Change, NewRoom, Strict

WEB = Path(__file__).with_name("web")
router = APIRouter()


class Create(NewRoom):
    action_id: str = Field(min_length=1, max_length=100)


class SaveBasket(Strict):
    action_id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)
    run: str = Field(min_length=1, max_length=100)
    key: str = Field(pattern=r"^[a-f0-9]{64}$")


def identity(request, *, mcp=False, discovery=False):
    secret = os.environ.get("RENOVATION_MCP_SECRET", "")
    if (
        not secret
        and not mcp
        and request.client
        and request.client.host in {"127.0.0.1", "::1", "testclient"}
    ):
        return "local"
    key = request.headers.get("x-service-key", "")
    user = request.headers.get("x-user-id" if mcp else "x-studio-user", "")
    if (
        len(secret) < 32
        or not hmac.compare_digest(key.encode(), secret.encode())
        or (not discovery and not re.fullmatch(r"[a-zA-Z0-9@._-]{1,120}", user))
    ):
        raise HTTPException(403, "Нужен авторизованный вход в студию")
    return ("chat:" if mcp else "studio:") + user


@router.get("/studio", include_in_schema=False)
async def page(request: Request):
    identity(request)
    return FileResponse(WEB / "studio.html")


@router.get("/studio/assets/{name:path}", include_in_schema=False)
async def asset(request: Request, name: str):
    identity(request)
    if name not in {
        "documents.js",
        "report.css",
        "report.js",
        "studio.css",
        "studio.js",
        "vendor/three.js",
        "room.js",
    }:
        raise HTTPException(404)
    return FileResponse(WEB / name)


@router.get("/studio/api")
async def dashboard(request: Request):
    state = request.app.state.studio
    return {**state.apartment(identity(request)), "products": product_list()}


@router.get("/studio/api/rooms/{rid}")
async def view(request: Request, rid: str):
    return request.app.state.studio.view(identity(request), rid)


@router.get("/studio/api/rooms/{rid}/product-preview")
def product_preview(request: Request, response: Response, rid: str, version: int, product: str):
    response.headers["Cache-Control"] = "private, no-store"
    return request.app.state.studio.product_preview(identity(request), rid, version, product)


@router.get("/studio/api/rooms/{rid}/baskets")
def baskets(request: Request, response: Response, rid: str, version: int, run: str):
    studio = request.app.state.studio
    owner = identity(request)
    response.headers["Cache-Control"] = "private, no-store"

    def snapshot():
        state = studio.view(owner, rid)
        if state["version"] != version or (state["plan"] or {}).get("run") != run:
            raise HTTPException(409, "Смета изменилась. Обновите комнату и повторите сравнение.")
        return state

    result = studio.basket_options(owner, snapshot())
    snapshot()
    return result


@router.post("/studio/api/rooms/{rid}/baskets", status_code=202)
async def save_basket(request: Request, rid: str, command: SaveBasket):
    return await request.app.state.studio.save_basket(identity(request), rid, command)


@router.get("/studio/api/rooms/{rid}/images/{key}")
async def image(request: Request, rid: str, key: str):
    return FileResponse(
        request.app.state.studio.picture(identity(request), rid, key),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/studio/api/rooms")
async def create(request: Request, room: Create):
    return await request.app.state.studio.create(identity(request), room, room.action_id)


@router.post("/studio/api/rooms/{rid}")
async def update(request: Request, rid: str, command: Change):
    try:
        return await request.app.state.studio.change(identity(request), rid, command)
    except ModelError as e:
        raise HTTPException(503, ERRORS.get(e.code, "Провайдер временно недоступен")) from None


@router.post("/studio/api/documents/measure")
def measure(request: Request, document: Document):
    identity(request)
    return measurements(document)


@router.post("/studio/api/documents/compare")
def compare_documents(request: Request, quotes: Quotes):
    identity(request)
    return compare_quotes(quotes.documents)
