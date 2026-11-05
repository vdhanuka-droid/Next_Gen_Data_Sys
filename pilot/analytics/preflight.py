from __future__ import annotations

import json
from pathlib import Path
import time

from pilot.e2e_agent import Ollama
from .agent import TOOLS, new_database
from .common import data_dir, experiment_dir, reference_queries, save_json
from .database import Database
from .protocol import environment
from .replay import equivalent_result


def call(sql):
    return {'function': {'name': 'run_sql', 'arguments': {'sql': sql}}}


def preflight(plan, model_probe=False):
    directory = experiment_dir(plan)
    name = 'preflight_model' if model_probe else 'preflight_database'
    out = directory / name
    out.mkdir(exist_ok=False)
    results = {'model_probe': None, 'database': []}
    db = new_database(plan)
    try:
        db.warm(plan)
        queries = [sql for task, _, sql in reference_queries(plan) if task=='taxi_q1_2024_t01']
        outcomes = {}
        for condition in ('B','C'):
            origin = time.perf_counter()
            records = db.execute_response([call(q) for q in queries], 0, origin, condition=='C')
            outcomes[condition] = records
            if not all(r['status']=='ok' for r in records):
                raise ValueError('Preflight reference query rejected')
        if outcomes['B'][1]['start_s'] < outcomes['B'][0]['end_s']:
            raise ValueError('Sequential executor overlapped calls')
        overlap = min(r['end_s'] for r in outcomes['C'])-max(r['start_s'] for r in outcomes['C'])
        if overlap <= 0:
            raise ValueError('Concurrent executor did not overlap real reference calls')
        if not all(equivalent_result(a['result'],b['result']) for a,b in zip(outcomes['B'],outcomes['C'])):
            raise ValueError('Concurrent query results changed')
        for sql in ["CREATE TABLE bad(x INTEGER)", "SELECT 1; SELECT 2", "SELECT * FROM read_csv_auto('/etc/passwd')", "SELECT * FROM information_schema.tables", "SELECT current_setting('memory_limit')"]:
            record = db.execute(call(sql), 'guard', time.perf_counter(), time.perf_counter())
            if record['status']!='rejected_sql':
                raise ValueError(f'Guard failed: {sql}')
        results['database'] = outcomes
        results['actual_concurrent_overlap_s'] = overlap
    finally:
        db.close()
    timeout = Database(data_dir(plan)/'taxi.duckdb', timeout_s=0.01)
    try:
        record = timeout.execute(call('SELECT sum(a.fare_amount * b.fare_amount) FROM trips a CROSS JOIN trips b'), 'timeout', time.perf_counter(), time.perf_counter())
        if record['status'] != 'timeout':
            raise ValueError('Deadline did not interrupt the large query')
        recovered = timeout.execute(call('SELECT count(*) AS n FROM trips'), 'recovery', time.perf_counter(), time.perf_counter())
        if recovered['status'] != 'ok':
            raise ValueError('Database failed after interrupted cursor was drained')
        results['timeout'] = record
    finally:
        timeout.close()
    if model_probe:
        results['environment'] = environment(plan)
        client = Ollama(plan)
        messages = [{'role':'system','content':'Use run_sql for SQL. Do not invent tool results. After a tool result, answer briefly.'},
                    {'role':'user','content':'Use run_sql to execute SELECT 1 AS value. Wait for the tool result before answering.'}]
        response, _, _ = client.chat(messages, TOOLS)
        save_json(out/'probe_request_1.json', response)
        message = response.get('message', {})
        calls = message.get('tool_calls') or []
        if len(calls)!=1 or calls[0]['function']['name']!='run_sql':
            raise ValueError('Single-call integration probe failed; preserved, no retry')
        db = new_database(plan)
        try:
            origin = time.perf_counter()
            records = db.execute_response(calls, 0, origin, False)
        finally:
            db.close()
        if records[0]['status']!='ok' or records[0]['result']['rows']!=[[1]]:
            raise ValueError('Probe model generated an invalid query; preserved, no retry')
        messages += [dict(message, role='assistant'), {'role':'tool','tool_name':'run_sql','content':records[0]['content']}]
        response, _, _ = client.chat(messages, TOOLS)
        save_json(out/'probe_request_2.json', response)
        if response.get('message',{}).get('tool_calls') or '1' not in response.get('message',{}).get('content',''):
            raise ValueError('Tool-result continuation probe failed; preserved, no retry')
        results['model_probe'] = 'passed'
    save_json(out/'checks.json', results)
    print(out/'checks.json')
    return results
