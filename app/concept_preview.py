"""Price and schedule each concept before the user commits to one."""
from copy import deepcopy

from jsonschema import ValidationError

from app.basket_revision import CatalogueLimit, baskets, documents
from app.design.stages import output, work_plan_handler
from app.plan_tradeoffs import MAX_AUDITS, checked_preview
from app.planning.service import StageFailed as PlanningFailed
from app.procurement.service import StageFailed as ProcurementFailed
from contracts.handoff import call_stage, make_context
from contracts.validate import validate_bundle


def with_concept(bundle, concept_id):
    branch = deepcopy(bundle)
    context = make_context(branch, 'design_selection', branch['artifacts'], branch['sources'], branch['offers'],
                           selected_concept_id=concept_id)
    _, selection = call_stage(lambda ctx: output(ctx, {'concept_id': concept_id}), context)
    branch['artifacts'].append(selection)
    context = make_context(branch, 'work_plan', branch['artifacts'], branch['sources'], branch['offers'])
    result, work = call_stage(work_plan_handler(), context)
    if result['status'] != 'ok':
        raise ValueError(result['error']['message'])
    branch['artifacts'].append(work)
    return branch


async def preview(branch, concept_id):
    result = {'concept_id': concept_id, 'status': 'unavailable'}
    try:
        candidates = [candidate async for candidate in baskets(branch)]
    except CatalogueLimit:
        return {**result, 'status': 'search_limited'}
    candidates.sort(key=lambda c: (bool(c.budget_gap) + bool(c.delay_seconds), c.budget_gap,
                                   c.delay_seconds, c.total_minor, c.finish_at, tuple(c.choices.values())))
    for candidate in candidates[:MAX_AUDITS]:
        try:
            checked = await checked_preview(branch, {}, candidate.choices)
            audit = documents(checked)['audit']
            if audit['status'] == 'failed':
                continue
            validate_bundle(checked)
        except (ValueError, ValidationError, PlanningFailed, ProcurementFailed):
            continue
        return {**result, 'status': 'requires_change' if candidate.budget_gap or candidate.delay_seconds else 'feasible',
                'total_minor': candidate.total_minor, 'finish_at': candidate.finish_at, 'choices': candidate.choices,
                'budget_gap_minor': candidate.budget_gap, 'audit_status': audit['status'],
                'deadline_met': not candidate.delay_seconds}
    if len(candidates) > MAX_AUDITS:
        result['status'] = 'search_limited'
    return result


async def compare_concepts(bundle):
    results = []
    for concept in documents(bundle)['design_options']['concepts']:
        concept_id = concept['id']
        try:
            branch = with_concept(bundle, concept_id)
        except (ValueError, ValidationError):
            results.append({'concept_id': concept_id, 'status': 'unavailable'})
        else:
            results.append(await preview(branch, concept_id))
    return results
