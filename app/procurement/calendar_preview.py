"""Use the shared planner for delivery scenarios within a single comparison."""
from uuid import uuid4

from app.planning.common import InputError, artifact
from app.planning.schedule import build_schedule
from contracts.handoff import make_context


class CalendarPreview:
    def __init__(self, context, *, include_schedule=False):
        self.context = context
        self.include_schedule = include_schedule
        self.offers = {o['id']: o for o in context['offers']}
        self.upstream = context['input_artifacts'] + context['referenced_artifacts']
        self.cache = {}

    def add_schedule(self, basket):
        if basket['available_on'] is None:
            basket.update(finish_at=None, deadline_status='unknown', delay_days=None)
            return basket
        # A supplier delivers all their items on the latest availability date.
        dates = {d['supplier_id']: d['available_on'] for d in basket['deliveries']}
        key = tuple((rid, dates[self.offers[oid]['supplier_id']])
                    for rid, oid in sorted(basket['choices'].items()))
        if key not in self.cache:
            self.cache[key] = self._plan(basket)
        basket.update(self.cache[key])
        return basket

    def _plan(self, basket):
        offers = [self.offers[oid] for oid in sorted(set(basket['choices'].values()))]
        sources = {s for row in offers + basket['deliveries'] for s in row['source_ids']}
        payload = {k: basket[k] for k in ('purchases', 'deliveries')}
        document = artifact(self.context, 'procurement', payload, str(uuid4()), source_ids=sources)
        return self.schedule_for(document)

    def schedule_for(self, document):
        payload = document['payload']
        if any(d['available_on'] is None for d in payload['deliveries']):
            return {'finish_at': None, 'deadline_status': 'unknown', 'delay_days': None}
        offers = [self.offers[oid] for oid in sorted({p['offer_id'] for p in payload['purchases']})]
        context = make_context(self.context, 'schedule', self.upstream + [document],
                               self.context['sources'], offers)
        try:
            schedule, _, details = build_schedule(context)
        except InputError as error:
            if error.code != 'LIMIT_REACHED' or error.paths not in (['schedule'], ['schedule.finish_at']):
                raise
            return {'finish_at': None, 'deadline_status': 'unknown', 'delay_days': None,
                    'schedule_limit': True}
        result = {'finish_at': schedule['finish_at'], 'deadline_status': schedule['deadline_status'],
                  'delay_days': details['delay_days']}
        if self.include_schedule:
            result['schedule'] = schedule
        return result
