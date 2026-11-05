from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pilot import PROJECT_ROOT

DEFAULT_PLAN = 'config/execution_plans/e2e_taxi_q1_2024.json'


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.part')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def append_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        stream.write(json.dumps(value, allow_nan=False) + '\n')
        stream.flush()


def load_plan(path: str = DEFAULT_PLAN) -> dict:
    plan = json.loads((PROJECT_ROOT / path).read_text())
    if plan['model']['model'] != 'qwen3:8b':
        raise ValueError('This frozen protocol requires qwen3:8b')
    return plan


def experiment_dir(plan: dict) -> Path:
    return PROJECT_ROOT / plan['experiment_dir']


def data_dir(plan: dict) -> Path:
    return PROJECT_ROOT / plan.get('data_dir', plan['experiment_dir'])


def tasks(plan: dict) -> dict:
    return json.loads((PROJECT_ROOT / plan['tasks_file']).read_text())


def reference_queries(plan: dict):
    for task_id, task in tasks(plan).items():
        for section, filename in task['references'].items():
            yield task_id, section, (PROJECT_ROOT / filename).read_text()


def union_s(records: list[dict]) -> float:
    total, end = 0.0, float('-inf')
    for start, stop in sorted((r['start_s'], r['end_s']) for r in records):
        total += max(0.0, stop - max(start, end))
        end = max(end, stop)
    return total
