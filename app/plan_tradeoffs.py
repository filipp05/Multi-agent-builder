"""Checked budget/deadline alternatives for one confirmed concept."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from zoneinfo import ZoneInfo

from jsonschema import ValidationError

from app.basket_revision import CatalogueLimit, baskets, documents, limits
from app.planning import service as planning
from app.procurement import service as procurement
from contracts.validate import validate_bundle

MAX_AUDITS = 12
MAX_OPTIONS = 3


def local_end_day(timestamp, brief):
    return datetime.fromisoformat(timestamp).astimezone(ZoneInfo(brief['calendar']['timezone'])).date().isoformat()


def proposal_id(patch, choices):
    payload = json.dumps([patch, choices], sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()[:20]


async def checked_preview(bundle, patch, choices):
    """Run the actual calculator and deterministic independent audit on a detached copy."""
    candidate = deepcopy(bundle)
    documents(candidate)['brief'].update(patch)
    result = await procurement.run(candidate, choices=choices)
    candidate['sources'] = result['sources']
    candidate['artifacts'] = [item for item in candidate['artifacts'] if item['kind'] in procurement.UPSTREAM]
    candidate['artifacts'] += [result['procurement'], result['estimate']]
    return (await planning.run(candidate))['bundle']


async def search(bundle):
    """Retain the cheapest/earliest constraint changes that survive independent checks."""
    report = {'state': 'not_needed', 'checked_baskets': 0, 'audited_options': 0, 'options': []}
    before = limits(bundle)
    if before is None:
        return {**report, 'state': 'missing_data'}
    if before == (0, 0):
        return report
    docs = documents(bundle)
    brief = docs['brief']
    # Changing the basket, ceiling or deadline cannot satisfy a hard requirement
    # already lost by the chosen design.
    if any(finding['code'] == 'LOST_PREFERENCE' for finding in docs['audit']['findings']):
        return {**report, 'state': 'blocked_by_design'}
    reported = []
    try:
        async for basket in baskets(bundle):
            report['checked_baskets'] += 1
            ceiling = max(brief['budget_minor'], basket.total_minor)
            deadline = max(brief['deadline'], local_end_day(basket.finish_at, brief))
            reported.append((ceiling, deadline, basket))
    except CatalogueLimit:
        return {**report, 'state': 'search_limited'}
    # An earlier accepted candidate with no higher ceiling and no later deadline
    # dominates the following candidate. Failed audits never dominate anything.
    reported.sort(key=lambda item: (*item[:2], item[2].total_minor, item[2].finish_at, tuple(item[2].choices.values())))
    frontier = []
    for ceiling, deadline, basket in reported:
        if frontier and deadline >= frontier[-1][0]:
            continue
        if report['audited_options'] >= MAX_AUDITS:
            report['state'] = 'search_limited'
            break
        patch = {key: value for key, value in {'budget_minor': ceiling, 'deadline': deadline}.items()
                 if value != brief[key]}
        report['audited_options'] += 1
        try:
            preview = await checked_preview(bundle, patch, basket.choices)
        except (procurement.StageFailed, planning.StageFailed):
            continue
        docs = documents(preview)
        audit = docs['audit']
        if audit['status'] == 'failed' or limits(preview) != (0, 0):
            continue
        try:
            validate_bundle(preview)
        except (ValueError, ValidationError):
            continue
        if not patch:
            # A feasible basket takes precedence over suggesting relaxed requirements.
            return report
        frontier.append((deadline, {
            'id': proposal_id(patch, basket.choices), 'patch': patch, 'choices': basket.choices,
            'total_minor': docs['estimate']['total_minor'], 'finish_at': docs['schedule']['finish_at'],
            'audit_status': audit['status'], 'findings': [
                {key: finding[key] for key in ('code', 'severity', 'message')}
                for finding in audit['findings']
            ],
        }))
    if len(frontier) > MAX_OPTIONS:
        frontier = [frontier[0], frontier[len(frontier) // 2], frontier[-1]]
    report['options'] = [item for _, item in frontier]
    if report['state'] != 'search_limited':
        report['state'] = 'options' if frontier else 'no_options'
    return report
