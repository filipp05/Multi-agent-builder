"""Optional DSPy GEPA pilot, scored on values and exact citations via the native adapter."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path

import dspy

from app.brief.model import CodexModel, ModelRequest

BRIEF = Path(__file__).resolve().parents[2] / 'app' / 'brief'
DEFAULT_PROMPT = BRIEF / 'prompts' / 'brief.txt'
SEED = 'Соблюдай основные инструкции и извлекай только явно подтверждённые значения.'
REFLECTION_SCHEMA = {
    'type': 'object', 'properties': {'instruction': {'type': 'string'}},
    'required': ['instruction'], 'additionalProperties': False,
}


class Extract(dspy.Signature):
    text: str = dspy.InputField()
    candidates: list[dict] = dspy.OutputField()


class NativeExtract(dspy.Predict):
    """Use the production JSON adapter in every candidate, including the seed."""

    def __init__(self, base_prompt):
        super().__init__(Extract.with_instructions(SEED))
        self.base_prompt = base_prompt

    def forward(self, *, text):
        schema = json.loads((BRIEF / 'schemas' / 'extraction.schema.json').read_text())
        record = {'id': 'user', 'text': text, 'fields': {}, 'field_path': None,
                  'received_at': '2026-12-15T12:00:00+03:00'}
        schema['$defs']['FactCandidate']['properties']['input_id']['enum'] = ['user']
        data = {'inputs': [record], 'current_values': {}, 'unresolved_conflicts': {}, 'unsupported_requests': []}
        request = ModelRequest(f'{self.base_prompt}\n{self.signature.instructions}', data, schema)
        reply = asyncio.run(CodexModel().generate(request))
        return self._forward_postprocess([{'candidates': reply.data['candidates']}], self.signature, text=text)


def metric(gold, pred, trace=None, pred_name=None, pred_trace=None):
    guesses = [item for item in pred.candidates if item['field_path'] == gold.field]
    if gold.value is None:
        correct = not guesses
    else:
        correct = bool(guesses) and all(
            item['value'] == gold.value and item['quote'] in gold.text
            and gold.evidence in item['quote'] for item in guesses
        )
    feedback = f'Целевое поле: {gold.field}. Значение: {gold.value!r}. Фрагмент: {gold.evidence!r}.'
    return dspy.Prediction(score=float(correct), feedback=feedback)


def propose(candidate, reflective_dataset, components_to_update):
    component, = components_to_update
    request = ModelRequest(
        'Предложи короткое дополнение на русском к базовым правилам извлечения. '
        'Опирайся на наблюдения об ошибках. Обобщай по типам ситуаций и не копируй значения из примеров. '
        'Не меняй формат, поддерживаемый объём или исходные правила из базовой инструкции. '
        'Верни только JSON с полем instruction.',
        {'current': candidate[component], 'observations': reflective_dataset[component]},
        REFLECTION_SCHEMA,
    )
    reply = asyncio.run(CodexModel().generate(request))
    return {component: reply.data['instruction']}


def score_test(program, examples):
    scores = []
    for case in examples:
        prediction = program(text=case.text)
        scores.append({'id': case.id, 'correct': bool(metric(case, prediction).score)})
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-metric-calls', type=int, default=22)
    parser.add_argument('--base-prompt', type=Path, default=DEFAULT_PROMPT)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    dataset = (Path(__file__).parent / 'data' / 'prompt_pilot.jsonl').read_bytes()
    rows = [json.loads(line) for line in dataset.splitlines()]
    splits = {split: [dspy.Example(**row).with_inputs('text') for row in rows if row['split'] == split]
              for split in ('train', 'validation', 'test')}
    base_prompt = args.base_prompt.read_text(encoding='utf-8')
    seed = NativeExtract(base_prompt)
    optimizer = dspy.GEPA(
        metric=metric, max_metric_calls=args.max_metric_calls, instruction_proposer=propose,
        skip_perfect_score=False, use_merge=False, num_threads=4, track_stats=True, seed=13,
        log_dir=str(args.output / 'gepa'),
    )
    selected = optimizer.compile(seed, trainset=splits['train'], valset=splits['validation'])
    stats = selected.detailed_results
    selected.save(str(args.output / 'selected.json'))
    (args.output / 'instruction.txt').write_text(selected.signature.instructions + '\n', encoding='utf-8')
    result = {
        'dataset_sha256': hashlib.sha256(dataset).hexdigest(),
        'base_prompt_sha256': hashlib.sha256(base_prompt.encode()).hexdigest(),
        'dspy_version': dspy.__version__, 'model': CodexModel().model,
        'split_sizes': dict(Counter(row['split'] for row in rows)),
        'seed_instruction': SEED, 'max_metric_calls': args.max_metric_calls,
        'validation_scores': stats.val_aggregate_scores,
        'selected_index': stats.best_idx,
        'test_seed': score_test(seed, splits['test']),
        'test_selected': score_test(selected, splits['test']),
    }
    (args.output / 'summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
