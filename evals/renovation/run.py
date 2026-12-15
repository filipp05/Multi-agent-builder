"""Reproducible whole-workflow benchmark using production stage contracts."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path

from app.basket_revision import documents, limits
from app.design.stages import work_plan_handler, output
from app.planning.service import run as plan
from app.procurement.service import example_bundle, run as procure
from contracts.handoff import call_stage, make_context
from evals.brief.tradeoffs import baseline

DATA = Path(__file__).parent


def fixture(case):
    bundle = example_bundle()
    bundle['artifacts'] = bundle['artifacts'][:2]
    docs = documents(bundle)
    docs['brief'].update({key: case[key] for key in ('budget_minor', 'deadline', 'start_date')})
    concept = docs['design_options']['concepts'][0]
    concept.update(id='calm')
    other = deepcopy(concept)
    other.update(id='accent', name='Акцентная комната')
    docs['design_options']['concepts'] = [concept, other]
    if case.get('unknown_floor'):
        for offer in bundle['offers']:
            if offer['category'] == 'laminate':
                offer['available_on'] = None
    return bundle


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


async def run(improved):
    results = []
    for case in json.loads((DATA / 'cases.json').read_text()):
        bundle = fixture(case)
        original, _, _ = await baseline(with_concept(bundle, case['preferred']))
        row = {'id': case['id'], 'preferred': case['preferred'], 'baseline_feasible': limits(original) == (0, 0)}
        if improved:
            from app.concept_preview import compare_concepts
            comparison = await compare_concepts(bundle)
            feasible = [p['concept_id'] for p in comparison if p['status'] == 'feasible']
            row['feasible_concepts'] = feasible
            row['selected'] = case['preferred'] if case['preferred'] in feasible else next(iter(feasible), None)
            row['concepts'] = comparison
        results.append(row)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compare', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.output.open('x') as out:
        json.dump(asyncio.run(run(args.compare)), out, ensure_ascii=False, indent=2)
        out.write('\n')


if __name__ == '__main__':
    main()
