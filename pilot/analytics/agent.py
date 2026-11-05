from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import socket
import time

from pilot.e2e_agent import FLUSH, Ollama
from .common import append_json, data_dir, experiment_dir, save_json, sha256, tasks, union_s
from .database import Database
from .data import make_reference
from .evaluation import evaluate, reviewed_success
from .protocol import assert_frozen, check_sleep_prevention, environment

TOOLS = [{'type': 'function', 'function': {
    'name': 'run_sql',
    'description': 'Execute one read-only SQL SELECT or WITH query over trips, zones and calendar. Returns column names and up to 100 rows. No writes or external files are allowed.',
    'parameters': {'type': 'object', 'properties': {'sql': {'type': 'string'}}, 'required': ['sql']}}}]


def system_prompt(plan, task, condition, actual_schema=None):
    prompts = plan['system_prompts']
    suffix = prompts['single_call_instruction'] if condition == 'A' else prompts['batching_instruction']
    schema = dict(task['output_schema'])
    output = ('Final JSON output sections: ' + json.dumps(schema)
              + '. For kind=array return an array of row objects; kind=object is a single row object. '
              + 'Include exactly the named fields in each row. Also include interpretation as a nonempty string.')
    if plan.get('prompt_version') == 2:
        output = task['output_instruction']+'\n'+json.dumps(task['output_example'],indent=2)
    return '\n\n'.join([prompts['base'], actual_schema or '', prompts['schema'], output, suffix])


def new_database(plan):
    return Database(data_dir(plan) / 'taxi.duckdb', threads=plan['database']['threads'],
                    memory_limit=plan['database']['memory_limit'], timeout_s=plan['limits']['tool_timeout_s'],
                    max_rows=plan['limits']['max_result_rows'], row_order=plan['database'].get('row_order','engine'))


def run_trial(plan, task_id, condition, trial_id, phase, out: Path, client, expected, provenance=None):
    task = tasks(plan)[task_id]
    directory = out / trial_id
    directory.mkdir(parents=True, exist_ok=False)
    database = new_database(plan)
    requests, records = [], []
    messages = [{'role': 'system', 'content': system_prompt(plan, task, condition, database.schema_text())},
                {'role': 'user', 'content': task['user_request']}]
    status, final, error = 'max_model_requests', None, None
    started = None
    try:
        database.warm(plan)
        flush, a, b = client.chat(FLUSH)
        save_json(directory / 'flush.json', {'raw': flush, 'wall_s': b-a})
        started = time.perf_counter()
        for index in range(plan['limits']['max_model_requests_per_trial']):
            response, a, b = client.chat(messages, TOOLS)
            message = response.get('message', {})
            calls = message.get('tool_calls') or []
            requests.append({'n': index, 'start_s': a-started, 'end_s': b-started, 'wall_s': b-a,
                             'prompt_tokens': response.get('prompt_eval_count', 0),
                             'gen_tokens': response.get('eval_count', 0),
                             'n_tool_calls': len(calls), 'done_reason': response.get('done_reason'),
                             **{target: (response.get(source) or 0)/1e9 for target, source in (
                                 ('total_s','total_duration'), ('load_s','load_duration'),
                                 ('prompt_eval_s','prompt_eval_duration'), ('eval_s','eval_duration'))}, 'raw': response})
            messages.append({'role': 'assistant', 'content': message.get('content') or '', **({'tool_calls': calls} if calls else {})})
            if sum(response.get(k) or 0 for k in ('prompt_eval_count', 'eval_count')) >= plan['model']['settings']['options']['num_ctx']-64:
                status = 'context_limit'
                break
            if response.get('done_reason') == 'length':
                status = 'output_limit'
                break
            if not calls:
                final, status = message.get('content'), 'final_text'
                break
            batch = database.execute_response(calls, index, started, condition == 'C')
            records.extend(batch)
            for record in batch:
                messages.append({'role': 'tool', 'tool_name': record['tool'], 'content': record['content']})
            save_json(directory / 'messages.json', messages)
            save_json(directory / 'requests.json', requests)
            save_json(directory / 'tools.json', records)
    except (TimeoutError, socket.timeout) as exc:
        status, error = 'model_timeout', repr(exc)
    except Exception as exc:
        status, error = 'exception', repr(exc)
    finally:
        elapsed = time.perf_counter()-started if started is not None else None
        database.close()
        save_json(directory / 'messages.json', messages)
        save_json(directory / 'requests.json', requests)
        save_json(directory / 'tools.json', records)
    accuracy = evaluate(final, task, expected)
    tool_sum = sum(r['duration_s'] for r in records)
    tool_union = union_s(records)
    model_wall = sum(r['wall_s'] for r in requests)
    auto = status == 'final_text' and accuracy['numeric_correct'] and accuracy['interpretation_present'] and any(r['status']=='ok' for r in records)
    successful_batch = any(sum(r['status']=='ok' for r in records if r['response_index']==i) >= 2 for i in range(len(requests)))
    query_hashes = [hashlib.sha256(r['sql'].encode()).hexdigest() for r in records if isinstance(r['sql'], str)]
    trial = {**(provenance or {}), 'trial_id': trial_id, 'task_id': task_id, 'condition': condition,
             'executor': 'concurrent' if condition=='C' else 'sequential',
             'phase': phase, 'measured': phase=='measure', 'status': status, 'error': error,
             'system_prompt': messages[0]['content'], 'final_answer': final,
             'total_latency_s': elapsed, 'n_model_requests': len(requests),
             'gen_tokens': sum(r['gen_tokens'] or 0 for r in requests),
             'prompt_tokens': sum(r['prompt_tokens'] or 0 for r in requests),
             'model_wall_s': model_wall,
             'model_breakdown_s': {k: sum(r[k] for r in requests) for k in ('total_s','load_s','prompt_eval_s','eval_s')},
             'tool_calls_per_response': [r['n_tool_calls'] for r in requests],
             'batched_both_in_one_response': successful_batch,
             'n_multi_call_responses': sum(r['n_tool_calls']>1 for r in requests),
             'n_tool_calls': len(records), 'duplicate_tool_calls': len(query_hashes)-len(set(query_hashes)),
             'failed_tool_calls': sum(r['status']!='ok' for r in records),
             'single_call_instruction_violations': sum(r['n_tool_calls']>1 for r in requests) if condition=='A' else 0,
             'tool_wall_s_sum': tool_sum, 'tool_wall_union_s': tool_union,
             'tool_overlap_s': max(0., tool_sum-tool_union),
             'residual_overhead_s': elapsed-model_wall-tool_union if elapsed is not None else None,
             **accuracy, 'accuracy_auto': accuracy, 'success_auto': auto,
             'evidence_ok': None, 'interpretation_ok': None, 'success_reviewed': None,
             'success': None, 'tools': records}
    save_json(directory / 'trial.json', trial)
    append_json(out / 'trials.jsonl', {k:v for k,v in trial.items() if k not in ('tools','system_prompt')})
    print(f'{trial_id}: {status}; numeric={accuracy["numeric_correct"]}; requests={len(requests)}; calls={len(records)}; latency={elapsed}; evidence/interpretation review pending', flush=True)
    return trial


def run_phase(plan_path, plan, task_id, phase):
    frozen = assert_frozen(plan_path, plan)
    check_sleep_prevention()
    directory = experiment_dir(plan)
    references = make_reference(plan)
    checks = json.loads((directory / 'preflight_model/checks.json').read_text())
    if checks.get('model_probe') != 'passed':
        raise ValueError('Successful model integration preflight required')
    if references['database_sha256'] != frozen['dataset_sha256']:
        raise ValueError('References do not match the database')
    task_root = directory / 'runs_e2e' / task_id
    if phase in ('smoke', 'measure'):
        screen = json.loads((task_root / 'screen/s1_A/trial.json').read_text())
        review = json.loads((task_root / 'screen/s1_A/review.json').read_text())
        if review.get('trial_sha256') != sha256(task_root / 'screen/s1_A/trial.json'):
            raise ValueError('Screen review does not match its trial')
        screen_env = json.loads((task_root / 'screen/environment.json').read_text())
        if screen_env['input_hashes'] != frozen['input_hashes']:
            raise ValueError('Code/protocol changed after screen; declare a new development protocol')
        if not reviewed_success(screen, review, plan.get('review_sources', ['human'])):
            raise ValueError('Screen requires correct answer fields AND evidence/interpretation verification')
    if phase == 'measure':
        smoke = task_root / 'smoke'
        if not (smoke / 's1_B/trial.json').exists() or not (smoke / 's2_C/trial.json').exists():
            raise ValueError('Run and inspect smoke B/C before measurement')
        release = json.loads((smoke / 'release.json').read_text())
        if release.get('label_source') not in plan.get('review_sources', ['human']) or not release.get('reason'):
            raise ValueError('Smoke verification is required before measurement')
        for filename, digest in release['inputs'].items():
            if sha256(Path(filename)) != digest:
                raise ValueError('Smoke trial changed after human release')
        if json.loads((smoke / 'environment.json').read_text())['input_hashes'] != frozen['input_hashes']:
            raise ValueError('Code changed after smoke')
    out = task_root / phase
    out.mkdir(parents=True, exist_ok=False)
    env = environment(plan)
    if checks['environment']['model_digest'] != env['model_digest']:
        raise ValueError('Installed model differs from integration preflight')
    save_json(out / 'environment.json', {**frozen, **env})
    expected = references['answers'][task_id]
    if phase == 'screen':
        schedule = [('s1_A','A','screen')]
    elif phase == 'smoke':
        schedule = [('s1_B','B','smoke'),('s2_C','C','smoke')]
    else:
        selected = plan['schedules'][task_id]
        schedule = [(f'w{i+1}_{c}',c,'warmup') for i,c in enumerate(selected['warmups'])]
        schedule += [(f'b{i+1}_{c}',c,'measure') for i,block in enumerate(selected['blocks']) for c in block]
    client = Ollama(plan)
    for trial_id, condition, trial_phase in schedule:
        from .protocol import http_json
        current_digest = next(m['digest'] for m in http_json('/api/tags')['models'] if m['name']==plan['model']['model'])
        if current_digest != env['model_digest']:
            raise ValueError('Model digest changed during run')
        run_trial(plan, task_id, condition, trial_id, trial_phase, out, client, expected, {**frozen, 'model_digest': env['model_digest'], 'db_threads': plan['database']['threads'], 'memory_limit': plan['database']['memory_limit']})
    if sha256(data_dir(plan) / 'taxi.duckdb') != frozen['dataset_sha256']:
        raise ValueError('Database changed during the run')
