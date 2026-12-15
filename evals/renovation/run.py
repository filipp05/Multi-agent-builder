"""Reproducible whole-workflow benchmark using production stage contracts."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path

from app.basket_revision import documents, limits
from app.design.stages import SOURCE
from app.concept_preview import compare_concepts, with_concept
from app.procurement.service import example_bundle
from evals.brief.tradeoffs import baseline

DATA = Path(__file__).parent


def fixture(case):
    bundle = example_bundle()
    bundle['artifacts'] = bundle['artifacts'][:2]
    if SOURCE not in bundle['sources']:
        bundle['sources'].append(SOURCE)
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


async def run(improved):
    results = []
    for case in json.loads((DATA / 'cases.json').read_text()):
        bundle = fixture(case)
        original, _, _ = await baseline(with_concept(bundle, case['preferred']))
        row = {'id': case['id'], 'preferred': case['preferred'], 'baseline_feasible': limits(original) == (0, 0)}
        if improved:
            comparison = await compare_concepts(bundle)
            feasible = [p['concept_id'] for p in comparison if p['status'] == 'feasible']
            row['feasible_concepts'] = feasible
            row['selected'] = case['preferred'] if case['preferred'] in feasible else next(iter(feasible), None)
            row['concepts'] = comparison
            from app.basket_revision import baskets
            from app.plan_tradeoffs import checked_preview
            oracle = []
            for concept in ('calm', 'accent'):
                branch = with_concept(bundle, concept)
                async for candidate in baskets(branch):
                    if candidate.budget_gap or candidate.delay_seconds:
                        continue
                    checked = await checked_preview(branch, {}, candidate.choices)
                    if documents(checked)['audit']['status'] != 'failed' and limits(checked) == (0, 0):
                        oracle.append(concept)
                        break
            row['oracle_feasible_concepts'] = oracle
        results.append(row)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compare', action='store_true')
    parser.add_argument('--additional', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.additional:
        from evals.renovation.additional import evidence, execution, robustness
        results = {'execution': asyncio.run(execution()), 'robustness': asyncio.run(robustness()), **evidence()}
    else:
        results = asyncio.run(run(args.compare))
    with args.output.open('x') as out:
        json.dump(results, out, ensure_ascii=False, indent=2)
        out.write('\n')


if __name__ == '__main__':
    main()
