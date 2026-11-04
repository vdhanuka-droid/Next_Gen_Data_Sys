from __future__ import annotations

import json
import platform
import os
import subprocess
import urllib.request

import duckdb
import sqlglot

from pilot import PROJECT_ROOT
from pilot.exec_bench import plan_meta
from .common import experiment_dir, sha256


def tracked_inputs(plan_path: str, plan: dict) -> list[str]:
    files = [plan_path, plan['tasks_file'], plan['build_sql'], 'requirements-analytics.txt',
             'pilot/sql_agent.py', 'pilot/__init__.py', 'pilot/e2e_agent.py', 'pilot/exec_bench.py']
    files += [str(p.relative_to(PROJECT_ROOT)) for p in (PROJECT_ROOT / 'pilot/analytics').glob('*.py')]
    files += [str(p.relative_to(PROJECT_ROOT)) for p in (PROJECT_ROOT / 'config/analytics_sql').glob('reference_*.sql')]
    return sorted(set(files))


def assert_frozen(plan_path: str, plan: dict) -> dict:
    changed = [path for path in tracked_inputs(plan_path, plan) if not plan_meta(PROJECT_ROOT / path)['committed_unchanged']]
    if changed:
        raise ValueError('Commit approval and an unchanged committed protocol are required before live runs: ' + ', '.join(changed))
    if duckdb.__version__ != plan['dependencies']['duckdb'] or sqlglot.__version__ != plan['dependencies']['sqlglot']:
        raise ValueError('Installed dependencies differ from the fixed protocol')
    manifest = json.loads((experiment_dir(plan) / 'data_manifest.json').read_text())
    if manifest['build_sql_sha256'] != sha256(PROJECT_ROOT / plan['build_sql']):
        raise ValueError('Build SQL changed after preparation')
    if sha256(experiment_dir(plan) / 'taxi.duckdb') != manifest['database_sha256']:
        raise ValueError('Database changed after preparation')
    return {'git_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=PROJECT_ROOT, text=True).strip(),
            'input_hashes': {path: sha256(PROJECT_ROOT / path) for path in tracked_inputs(plan_path, plan)},
            'plan_sha256': sha256(PROJECT_ROOT / plan_path), 'dataset_sha256': manifest['database_sha256']}


def http_json(endpoint: str, data: dict | None = None):
    body = json.dumps(data).encode() if data is not None else None
    request = urllib.request.Request('http://127.0.0.1:11434' + endpoint, data=body,
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def environment(plan: dict) -> dict:
    models = http_json('/api/tags')['models']
    matches = [m for m in models if m['name'] == plan['model']['model']]
    if len(matches) != 1:
        raise ValueError('Exactly one installed qwen3:8b model is required')
    hardware = subprocess.check_output(['system_profiler', 'SPHardwareDataType'], text=True, stderr=subprocess.DEVNULL)
    hardware = '\n'.join(line.strip() for line in hardware.splitlines() if any(key in line for key in ('Model Name:', 'Model Identifier:', 'Chip:', 'Number of Cores:', 'Memory:')))
    return {'model_digest': matches[0]['digest'], 'model_details': matches[0],
            'ollama_version': http_json('/api/version'), 'duckdb_version': duckdb.__version__,
            'sqlglot_version': sqlglot.__version__, 'python': platform.python_version(),
            'platform': platform.platform(),
            'hardware': hardware,
            'memory_bytes': subprocess.check_output(['sysctl', '-n', 'hw.memsize'], text=True).strip(),
            'db_threads': plan['database']['threads'], 'memory_limit': plan['database']['memory_limit']}


def check_sleep_prevention():
    assertions = subprocess.check_output(['pmset', '-g', 'assertions'], text=True)
    if f'(pid {os.getpid()})' not in assertions:
        raise ValueError('Run live phases under caffeinate -i')
