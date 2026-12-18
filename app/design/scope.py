"""Conservative scope gate for the fixed paint-and-laminate MVP.

Only explicit, known out-of-scope exclusions are accepted. Arbitrary natural
language is not classified by keywords or silently delegated to the LLM.
"""
from decimal import Decimal

MAX_FLOOR_M2 = 25
MAX_WALLS_M2 = 60


def room_limit(room):
    keys = ('length_m', 'width_m', 'height_m', 'openings_m2')
    if not all(key in room for key in keys):
        return None
    floor, walls = room_areas(*(room[key] for key in keys))
    return area_limit_message(floor, walls)


def room_areas(length, width, height, openings):
    length, width, height, openings = (
        n if isinstance(n, Decimal) else Decimal(str(n))
        for n in (length, width, height, openings)
    )
    return length * width, 2 * (length + width) * height - openings


def area_limit_message(floor, walls):
    if floor <= MAX_FLOOR_M2 and walls <= MAX_WALLS_M2:
        return None

    def area(n):
        return format(n.normalize(), 'f').replace('.', ',')

    return (f'Площадь пола — {area(floor)} м², стен без проёмов — {area(walls)} м². '
            f'Учебные расценки позволяют рассчитать до {MAX_FLOOR_M2} м² пола '
            f'и до {MAX_WALLS_M2} м² стен. Проверьте размеры и площадь проёмов.')


ALLOWED_EXCLUSIONS = frozenset({'потолок', 'мебель', 'электрика', 'сантехника', 'перепланировка'})
SCOPE_MESSAGE = ('В текущем MVP вместе рассчитываются подготовка, покраска стен и укладка ламината. '
                 'Указанные исключения нельзя проверить в этом сценарии. Уточните объём работ; '
                 'не убирайте важные для вас ограничения ради запуска расчёта.')


def unsupported_exclusions(brief):
    return [value for value in brief.get('excluded_work', [])
            if value.strip().casefold() not in ALLOWED_EXCLUSIONS]
