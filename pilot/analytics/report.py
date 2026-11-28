from __future__ import annotations

import json
from pathlib import Path
import statistics

from .common import experiment_dir, save_json, sha256
from .evaluation import reviewed_success


def paired(rows, baseline, treatment, success_key):
    by_block = {}
    for row in rows:
        block = row.get('block') or row['trial_id'].split('_')[0]
        by_block.setdefault(block, {})[row['condition']] = row
    diffs, reductions, matched = [], [], []
    for arms in by_block.values():
        if baseline not in arms or treatment not in arms:
            continue
        a, b = arms[baseline], arms[treatment]
        if a.get('total_latency_s') is None or b.get('total_latency_s') is None:
            continue
        difference = b['total_latency_s']-a['total_latency_s']
        diffs.append(difference)
        reductions.append(-100*difference/a['total_latency_s'])
        if a.get(success_key) and b.get(success_key):
            matched.append(difference)
    return {'n_pairs': len(diffs), 'paired_median_difference_s': statistics.median(diffs) if diffs else None,
            'paired_median_reduction_pct': statistics.median(reductions) if reductions else None,
            'faster_blocks': sum(d<0 for d in diffs), 'matched_success_blocks': len(matched),
            'matched_success_median_difference_s': statistics.median(matched) if matched else None,
            'differences_s': diffs, 'reductions_pct': reductions}


def report(plan):
    directory = experiment_dir(plan)
    output = directory / 'report'
    output.mkdir(exist_ok=True)
    summary = {'agent': {}, 'replay': {}}
    lines = ['# Taxi analytics experiment: observed results', '',
             'Real Q1 2024 TLC data; no injected tool delays. A/B/C use the fixed local Qwen3-8B profile.', '',
             'Verified correctness is distinct from automatic numeric correctness. Pending reviews are not passes.', '']
    for task_dir in sorted((directory / 'runs_e2e').glob('*')):
        path = task_dir / 'measure/trials.jsonl'
        if not path.exists():
            continue
        rows = [json.loads(s) for s in path.read_text().splitlines()]
        rows = [r for r in rows if r['measured']]
        for row in rows:
            review_path = task_dir / 'measure' / row['trial_id'] / 'review.json'
            review = json.loads(review_path.read_text()) if review_path.exists() else None
            if review and review.get('trial_sha256') != sha256(review_path.parent / 'trial.json'):
                raise ValueError('Review does not match saved trial')
            row['success_reviewed'] = reviewed_success(row, review, plan.get('review_sources', ['human'])) if review else None
        task_summary = {'arms': {}, 'contrasts': {}}
        lines += [f'## {task_dir.name}', '', '| Arm | Numeric correct | Verified correct | Pending review | Median total s | Median requests | Median overlap s |',
                  '|---|---:|---:|---:|---:|---:|---:|']
        for condition in 'ABC':
            arm = [r for r in rows if r['condition']==condition]
            if not arm:
                continue
            timed = [r['total_latency_s'] for r in arm if r['total_latency_s'] is not None]
            item = {'n': len(arm), 'numeric_correct': sum(r['numeric_correct'] for r in arm),
                    'reviewed_correct': sum(r['success_reviewed'] is True for r in arm),
                    'pending_review': sum(r['success_reviewed'] is None for r in arm),
                    'median_total_s': statistics.median(timed) if timed else None,
                    'median_requests': statistics.median(r['n_model_requests'] for r in arm),
                    'median_overlap_s': statistics.median(r['tool_overlap_s'] for r in arm),
                    'latencies_s': [r['total_latency_s'] for r in arm]}
            task_summary['arms'][condition] = item
            lines.append(f'| {condition} | {item["numeric_correct"]}/{len(arm)} | {item["reviewed_correct"]}/{len(arm)} | {item["pending_review"]} | {item["median_total_s"]} | {item["median_requests"]} | {item["median_overlap_s"]:.6f} |')
        for baseline, treatment in [('A','B'),('B','C'),('A','C')]:
            task_summary['contrasts'][f'{treatment}-{baseline}'] = paired(rows, baseline, treatment, 'success_reviewed')
        task_summary['trials'] = rows
        summary['agent'][task_dir.name] = task_summary
    for path in sorted((directory / 'replay').glob('*/trials.jsonl')):
        rows = [json.loads(s) for s in path.read_text().splitlines()]
        measured = [r for r in rows if r['measured']]
        item = {'provenance': rows[0]['provenance'], 'trials': len(rows), 'measured': len(measured),
                'correct': sum(r['correct'] for r in measured),
                **paired(measured, 'sequential', 'concurrent', 'correct')}
        summary['replay'][path.parent.name] = item
        lines += [f'## Replay {path.parent.name}', '', f'Provenance: **{item["provenance"]}**.', '',
                  f'Measured trials: {len(measured)}; equivalent outcomes: {item["correct"]}/{len(measured)}.', '',
                  f'Paired median concurrent-minus-sequential seconds: {item["paired_median_difference_s"]}.', '',
                  f'Paired median percentage reduction: {item["paired_median_reduction_pct"]}.', '']
    if not summary['agent'] and not summary['replay']:
        lines += ['No measured trials yet. Preparation, preflight, screen and warm-ups are excluded.']
    save_json(output / 'summary.json', summary)
    (output / 'summary.md').write_text('\n'.join(lines)+'\n')
    print(output / 'summary.md')
    return summary
