"""Bounded search over the existing catalogue; never changes the user's brief."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, time
from itertools import product
from zoneinfo import ZoneInfo

from app.procurement import agents, calc, service
from app.procurement.stages import load
from app.planning.common import InputError
from app.planning.schedule import build_schedule
from contracts.handoff import make_context

MAX_BASKETS = 128


def documents(bundle):
    return {a['kind']: a['payload'] for a in bundle['artifacts']}


def limits(bundle):
    docs = documents(bundle)
    estimate, schedule, brief = (docs[k] for k in ('estimate', 'schedule', 'brief'))
    if estimate['total_minor'] is None or schedule['deadline_status'] == 'unknown':
        return None
    deadline = datetime.combine(datetime.fromisoformat(brief['deadline']).date(), time.max,
                                ZoneInfo(brief['calendar']['timezone']))
    finish = datetime.fromisoformat(schedule['finish_at'])
    return (max(0, estimate['total_minor'] - brief['budget_minor']),
            max(0, (finish - deadline).total_seconds()))


class CatalogueLimit(ValueError):
    pass


@dataclass(frozen=True)
class Basket:
    choices: dict[str, str]
    total_minor: int
    finish_at: str
    budget_gap: int
    delay_seconds: float


async def baskets(bundle, *, skip=(), locked=None):
    """Price compatible options and estimate finish dates using the frozen catalogue."""
    rates = load('rates.json')
    _, upstream, _, context = service.contexts_from(bundle, rates)
    candidates = agents.candidates(context, rates)
    locked = locked or {}
    keys = sorted(candidates)
    options = [[x['offer_id'] for x in candidates[key]
                if x['available_on'] is not None and x['delivery_minor'] is not None
                and (key not in locked or x['offer_id'] == locked[key])] for key in keys]
    total = 1
    for values in options:
        total *= len(values)
    if total > MAX_BASKETS:
        raise CatalogueLimit('Каталог превышает предел автоматического поиска; нужен ручной выбор.')
    base = {**bundle, 'artifacts': upstream}
    suppliers = {s['id']: s for s in rates['suppliers']}
    goods = {(key, x['offer_id']): (x['supplier_id'], x['amount_minor'])
             for key, group in candidates.items() for x in group}
    for values in product(*options):
        await asyncio.sleep(0)
        choices = dict(zip(keys, values))
        if choices in skip or calc.unmet_minimum((goods[pair] for pair in choices.items()), suppliers):
            continue
        calculated = await service.run(base, choices=choices, rates=rates)
        docs = upstream + [calculated['procurement'], calculated['estimate']]
        try:
            schedule, _, _ = build_schedule(make_context(
                bundle, 'schedule', docs, calculated['sources'], bundle['offers']))
        except InputError as error:
            # A distant delivery can put one combination outside the one-year horizon.
            if error.code == 'LIMIT_REACHED' and error.paths in (['schedule'], ['schedule.finish_at']):
                continue
            raise
        preview = {'artifacts': docs + [{'kind': 'schedule', 'payload': schedule}]}
        after = limits(preview)
        if after is not None:
            yield Basket(choices, calculated['estimate']['payload']['total_minor'],
                         schedule['finish_at'], *after)


async def alternative(bundle, tried):
    """Find a strictly better basket without worsening either constraint."""
    before = limits(bundle)
    if before is None or before == (0, 0):
        return None, 'Бюджет и срок не требуют пересмотра корзины либо данных недостаточно.'
    best = None
    try:
        async for candidate in baskets(bundle, skip=tried):
            after = (candidate.budget_gap, candidate.delay_seconds)
            if any(a > b for a, b in zip(after, before)) or after == before:
                continue
            score = (sum(x > 0 for x in after), *after, candidate.total_minor,
                     candidate.finish_at, tuple(candidate.choices.values()))
            if best is None or score < best[0]:
                best = (score, candidate.choices)
    except CatalogueLimit as error:
        return None, str(error)
    if best is None:
        return None, 'В проверенном каталоге нет другой корзины, улучшающей бюджет или срок без ухудшения второго ограничения.'
    return best[1], 'Подобрана другая совместимая корзина с учётом упаковок, доставки, резерва и графика; требуется повторный аудит.'
