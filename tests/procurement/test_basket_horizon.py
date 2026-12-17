import pytest

from app.basket_revision import baskets
from app.planning.common import InputError
from oleg_helpers import bundle, EXAMPLE_CHOICES


@pytest.mark.asyncio
async def test_out_of_range_delivery_does_not_hide_other_baskets():
    data = bundle()
    late = next(x for x in data['offers'] if x['id'] == 'floor-s2')
    late['available_on'] = '2032-01-01'
    allowed = {*EXAMPLE_CHOICES.values(), 'floor-s2', 'floor-s1-oak'}
    data['offers'] = [late] + [o for o in data['offers'] if o['id'] in allowed and o is not late]
    choices = [item.choices async for item in baskets(data)]
    assert choices == [EXAMPLE_CHOICES, {**EXAMPLE_CHOICES, 'floor-req': 'floor-s1-oak'}]


@pytest.mark.asyncio
async def test_invalid_calendar_is_not_a_skippable_delivery_date():
    data = bundle()
    brief = next(x['payload'] for x in data['artifacts'] if x['kind'] == 'brief')
    brief['calendar'].update(day_start_hour=20, hours_per_day=8)
    with pytest.raises(InputError, match='Рабочий день'):
        _ = [item async for item in baskets(data)]
