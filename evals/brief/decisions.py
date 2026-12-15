"""Paired, multi-turn evaluation of the production brief service."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4

from app.brief.repository import Repository
from app.brief.service import Service
from app.brief.types import UserInput
from app.brief.presentation import present
from evals.brief.parallel import parallel_map
from evals.brief.run import RecordedModel, count_exec_attempts, meta, wait

CASES = Path(__file__).parent / 'data' / 'decisions.jsonl'
INFRA_ERRORS = {'auth', 'quota', 'cli_missing', 'timeout', 'execution', 'temporary', 'output_limit'}
DEFAULT_FIELDS = {
    'currency', 'room.surface_condition', 'hard_preferences', 'soft_preferences', 'excluded_work',
    'calendar.timezone', 'calendar.work_weekdays', 'calendar.day_start_hour',
    'calendar.hours_per_day', 'calendar.crew_count',
}


async def trial(case, repeat, model):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='brief-decisions-') as folder:
        repo = Repository(Path(folder) / 'trial.sqlite3')
        service = Service(repo, model)
        try:
            row = await exercise(case, service, repo)
        finally:
            await service.close()
    return {
        'case': case['id'], 'family': case['family'], 'repeat': repeat, **row,
        'seconds': round(time.monotonic() - start, 3), 'model_calls': count_exec_attempts(model.calls),
        'provider_errors': [call['error'] for call in model.calls if call['status'] == 'failed'],
        'usage': [call['metadata'].get('usage') for call in model.calls if call['status'] == 'ok'],
    }


async def exercise(case, service, repo):
    state = await service.create_project(UserInput.model_validate(case['input']), str(uuid4()))
    pid = state['project_id']
    state = await wait(repo, pid)
    expected = case['expected']
    remaining = {field: list(replies) for field, replies in case['replies'].items()}
    rounds, field_errors, unsupported_confirmations = [], [], 0
    irrelevant = 0
    repeated_with_answer = 0
    answered = set()
    turns = 0

    async def resolve(state):
        nonlocal irrelevant, repeated_with_answer, turns
        while state['status'] == 'waiting_input':
            questions = state['draft']['questions']
            fields = [question['field_path'] for question in questions]
            available = {field for field, replies in remaining.items() if replies}
            rounds.append(fields)
            irrelevant += sum(field not in available and field not in answered for field in fields)
            # A repeat after "I don't know" is valid while a scripted real answer remains.
            repeated_with_answer += sum(field in answered and field not in available for field in fields)
            answers = []
            for question in questions:
                field = question['field_path']
                if field in available:
                    answers.append({'question_id': question['id'], 'text': remaining[field].pop(0)})
                    answered.add(field)
                    available.remove(field)
            if not answers or turns >= 4:
                break
            state = await service.act(pid, 'answers', meta(state), {'answers': answers})
            state = await wait(repo, pid)
            turns += 1
        return state

    initial_waiting = state['status'] == 'waiting_input'
    state = await resolve(state)
    first = rounds[0] if initial_waiting else []
    first_priority_ok = not case['first'] or set(case['first']) == set(first[:len(case['first'])])
    diff_ok = None
    if state['status'] == 'ready_to_confirm':
        if case['outcome'] == 'blocked_scope':
            unsupported_confirmations += 1
        else:
            state = await service.act(pid, 'confirm', meta(state))

    if state['status'] == 'confirmed':
        field_errors += check_fields(state, expected, 'initial')
        if case['edit']:
            state = await service.act(pid, 'edit', meta(state), {'input': case['edit']['input']})
            state = await resolve(await wait(repo, pid))
            changes = case['edit']['changes']
            diff_ok = {item['field']: item['after'] for item in present(state).get('revision_changes', [])} == changes
            if state['status'] == 'ready_to_confirm':
                state = await service.act(pid, 'confirm', meta(state))
                field_errors += check_fields(state, {**expected, **changes}, 'revision')
                if state['revision'] != 2:
                    field_errors.append('incorrect_revision_number')

    success = state['status'] == case['outcome'] and not field_errors and not unsupported_confirmations
    return {
        'success': success, 'outcome': state['status'], 'error': (state.get('error') or {}).get('code'),
        'field_errors': field_errors, 'unsupported_confirmations': unsupported_confirmations,
        'first_priority_ok': first_priority_ok if case['first'] else None, 'question_fields': rounds,
        'irrelevant_questions': irrelevant, 'repeated_after_answer': repeated_with_answer,
        'answer_turns': turns, 'revision_diff_ok': diff_ok,
    }


def check_fields(state, expected, phase):
    values = state['draft']['values']
    fields = {key for key, value in expected.items() if values.get(key) != value}
    fields.update(values.keys() - expected.keys() - DEFAULT_FIELDS)
    return [f'{phase}:{key}' for key in sorted(fields)]


def summarize(rows, planned):
    completed = len(rows)
    stable = Counter(row['case'] for row in rows if row['success'])
    expected_repeats = len({row['repeat'] for row in rows})
    times = sorted(row['seconds'] for row in rows)
    return {
        'planned': planned, 'completed': completed, 'successful': sum(stable.values()),
        'all_repeats_successful': sum(n == expected_repeats for n in stable.values()) if completed == planned else None,
        'errors': dict(Counter(row['error'] for row in rows if row['error'])),
        'infrastructure_failures': sum(bool(set(row['provider_errors']) & INFRA_ERRORS) for row in rows),
        'incorrect_fields': dict(Counter(error for row in rows for error in row['field_errors'])),
        'unsupported_confirmations': sum(row['unsupported_confirmations'] for row in rows),
        'first_priority': [sum(row['first_priority_ok'] is True for row in rows),
                           sum(row['first_priority_ok'] is not None for row in rows)],
        'revision_diff': [sum(row['revision_diff_ok'] is True for row in rows),
                          sum(row['family'] == 'revision' for row in rows)],
        'irrelevant_questions': sum(row['irrelevant_questions'] for row in rows),
        'repeated_after_answer': sum(row['repeated_after_answer'] for row in rows),
        'answer_turns': sum(row['answer_turns'] for row in rows),
        'model_calls': sum(row['model_calls'] for row in rows),
        'p95_s': times[math.ceil(.95 * completed) - 1] if times else None,
    }


async def run(args):
    data = args.cases.read_bytes()
    cases = [json.loads(line) for line in data.splitlines()]
    if args.family:
        cases = [case for case in cases if case['family'] == args.family]
    if not cases:
        raise ValueError('No matching cases')
    jobs = [(case, repeat) for repeat in range(1, args.repeats + 1) for case in cases]
    root = Path(__file__).resolve().parents[2]
    paths = sorted([*Path('app/brief').rglob('*.py'), *Path('app/brief/prompts').glob('*.txt'),
                    *Path('app/brief/schemas').glob('*.json'), Path(__file__).relative_to(root),
                    Path('contracts/schemas/plan.schema.json')])
    metadata = {
        'commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'cli': subprocess.check_output(['codex', '--version'], text=True).strip(),
        'files': {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths},
        'data_sha256': hashlib.sha256(data).hexdigest(),
        'model': RecordedModel().real.model, 'concurrency': args.concurrency,
        'repeats': args.repeats, 'family': args.family, 'dataset': args.cases.name,
    }
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
    rows = []

    async def measure(job):
        return await trial(*job, RecordedModel())

    with (args.output / 'trials.jsonl').open('w', encoding='utf-8') as receipt:
        async for job, row, error in parallel_map(
            jobs, measure, args.concurrency,
            halt=lambda result: bool(set(result['provider_errors']) & {'auth', 'quota', 'cli_missing'}),
        ):
            if error:
                raise RuntimeError(f"Trial {job[0]['id']} / {job[1]} crashed") from error
            rows.append(row)
            receipt.write(json.dumps(row, ensure_ascii=False) + '\n')
            receipt.flush()
    summary = summarize(rows, len(jobs))
    (args.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    return len(rows) != len(jobs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--concurrency', type=int, default=3)
    parser.add_argument('--family')
    parser.add_argument('--cases', type=Path, default=CASES)
    arguments = parser.parse_args()
    if arguments.repeats < 1 or arguments.concurrency < 1:
        parser.error('repeats and concurrency must be positive')
    raise SystemExit(asyncio.run(run(arguments)))
