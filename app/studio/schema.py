"""State shared by the standalone studio and the LibreChat connector."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.brief.types import UserInput
from app.design.scope import area_limit_message, room_areas

Colour = Annotated[str, Field(pattern=r"^#[a-fA-F0-9]{6}$")]
RoomId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Finish(Strict):
    wall: Colour = "#969e7e"
    floor: Colour = "#d7ad79"
    sofa: Colour = "#f2e7d2"
    wallpaper: bool = False
    furniture: bool = True
    layout: Literal["straight", "diagonal"] = "straight"
    products: list[str] = Field(default_factory=list, max_length=6)
    description: str = Field(default="", max_length=1200)


class Scene(Finish):
    length: float = Field(ge=0.5, le=25)
    width: float = Field(ge=0.5, le=25)
    height: float = Field(ge=1.5, le=6)
    openings: float = Field(ge=0, le=60)
    kind: Literal["living", "bedroom"] = "living"

    @model_validator(mode="after")
    def usable(self):
        if self.openings >= 2 * (self.length + self.width) * self.height:
            raise ValueError("Проёмы занимают всю площадь стен")
        return self

    def scope(self):
        areas = room_areas(self.length, self.width, self.height, self.openings)
        limit = area_limit_message(*areas)
        return f"{limit} Доступна визуализация." if limit else None


class NewRoom(Strict):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["living", "bedroom"] = "living"
    brief: UserInput


class Change(Strict):
    action: Literal[
        "edit",
        "answer",
        "confirm",
        "retry",
        "design",
        "choose",
        "style",
        "product",
        "restore",
        "render",
        "resolve",
        "delay",
        "paint",
        "cancel",
    ]
    version: int = Field(ge=1)
    action_id: str = Field(min_length=1, max_length=100)
    text: str = Field(default="", max_length=3000)
    target: str = Field(default="", max_length=100)
    correct_delivery: bool = False
    snapshot: str = Field(default="", max_length=3300000)
    reference: str = Field(default="", max_length=3300000)


def scene_from(values, kind, finish):
    params = {}
    for key, path in [
        ("length", "length_m"),
        ("width", "width_m"),
        ("height", "height_m"),
        ("openings", "openings_m2"),
    ]:
        value = values.get("room." + path)
        if value is None:
            return None
        params[key] = value
    return Scene(**params, kind=kind, **finish)
