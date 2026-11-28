from __future__ import annotations

import json
from pathlib import Path
import random
import time

import sqlglot

from .agent import new_database
from .common import append_json, experiment_dir, reference_queries, save_json
from .protocol import assert_frozen, check_sleep_prevention


def equivalent_result(a: dict, b: dict, ordered: bool = True) -> bool:
    if a['columns'] != b['columns'] or len(a['rows']) != len(b['rows']) or a['truncated'] != b['truncated']:
        return False
    if a['error'] or b['error']:
        return False

    def same_row(left, right):
        if len(left) != len(right):
            return False
        for x, y in zip(left, right):
            if type(x) in (int, float) and type(y) in (int, float):
                if abs(round(x, 6)-round(y, 6)) > 1.000001e-6:
                    return False
            elif x != y:
                return False
        return True

    if ordered:
        return all(same_row(left, right) for left, right in zip(a['rows'], b['rows']))
    # SQL without ORDER BY makes no promise about output order. Compare a multiset.
    remaining = list(b['rows'])
    for row in a['rows']:
        index = next((i for i, other in enumerate(remaining) if same_row(row, other)), None)
        if index is None:
            return False
        remaining.pop(index)
    return not remaining


def choose_calls(plan, task_id, source):
    directory = experiment_dir(plan)
    if source == 'reference':
        verdict = directory / 'replay_release.json'
        if not verdict.exists():
            raise ValueError('Reference replay requires a verified replay_release.json stating the fallback reason')
        release = json.loads(verdict.read_text())
        if release.get('label_source') not in plan.get('review_sources',['human']) or not release.get('reason'):
            raise ValueError('Verified fallback reason required')
        return ('HAND_VALIDATED_REFERENCE' if release['label_source']=='human' else 'ASSISTANT_VALIDATED_REFERENCE'), [
            {'function': {'name': 'run_sql', 'arguments': {'sql': sql}}}
            for tid, _, sql in reference_queries(plan) if tid == task_id]
    measured = directory / 'runs_e2e' / task_id / 'measure'
    rows = [json.loads(line) for line in (measured / 'trials.jsonl').read_text().splitlines()]
    candidates = []
    for trial in rows:
        if not trial['measured'] or trial['condition'] != 'B' or not trial['numeric_correct']:
            continue
        tools = json.loads((measured / trial['trial_id'] / 'tools.json').read_text())
        for response in sorted({r['response_index'] for r in tools}):
            batch = [r for r in tools if r['response_index'] == response]
            if sum(r['status']=='ok' for r in batch) >= 2:
                candidates.append((trial['trial_id'], response, batch))
    selection = directory / 'replay_selection.json'
    if not selection.exists():
        save_json(directory / 'replay_candidates.json', [
            {'trial_id': tid, 'response_index': index, 'calls': batch}
            for tid, index, batch in candidates])
        raise ValueError('Review replay_candidates.json in order; create explicitly labeled replay_selection.json. No automatic independence judgment.')
    review = json.loads(selection.read_text())
    if review.get('label_source') not in plan.get('review_sources',['human']) or not review.get('first_eligible_confirmed') or not review.get('rationale'):
        raise ValueError('First-eligible-batch verification required')
    for tid, index, batch in candidates:
        if (tid, index) == (review['trial_id'], review['response_index']):
            return 'CAPTURED_AGENT_BATCH', [
                {'id': r['call_id'], 'function': {'name': r['tool'], 'arguments': r['arguments']}} for r in batch]
    raise ValueError('Selected batch is not an eligible candidate')


def run_replay(plan_path, plan, task_id, source):
    frozen = assert_frozen(plan_path, plan)
    check_sleep_prevention()
    provenance, calls = choose_calls(plan, task_id, source)
    if len(calls) < 2:
        raise ValueError('Replay requires at least two calls')
    out = experiment_dir(plan) / 'replay' / task_id
    out.mkdir(parents=True, exist_ok=False)
    save_json(out / 'selection.json', {'provenance': provenance, 'calls': calls, **frozen})
    rng = random.Random(plan['replay']['seed'])
    schedule = [('warmup', 'sequential'), ('warmup', 'concurrent')]
    for index in range(plan['replay']['blocks']):
        arms = ['sequential', 'concurrent']
        rng.shuffle(arms)
        schedule.extend((f'b{index+1}', arm) for arm in arms)
    save_json(out / 'schedule.json', schedule)
    baseline, rows = None, []
    for index, (block, arm) in enumerate(schedule):
        db = new_database(plan)
        try:
            db.warm(plan)
            origin = time.perf_counter()
            tools = db.execute_response(calls, 0, origin, arm=='concurrent')
            total = time.perf_counter()-origin
        finally:
            db.close()
        result = [r['result'] for r in tools]
        if baseline is None:
            baseline = result
        correct = all(equivalent_result(a, b, ordered=bool(sqlglot.parse_one(call['function']['arguments']['sql'], read='duckdb').args.get('order')))
                      for call, a, b in zip(calls, result, baseline))
        row = {'trial_id': f'{index+1:02d}_{block}_{arm}', 'block': block, 'condition': arm,
               'measured': block!='warmup', 'provenance': provenance, 'total_latency_s': total,
               'correct': correct, 'tools': tools}
        append_json(out / 'trials.jsonl', row)
        rows.append(row)
        print(f'{row["trial_id"]}: {total:.4f}s; equivalent={correct}', flush=True)
    return rows
