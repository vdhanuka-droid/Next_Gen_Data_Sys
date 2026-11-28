"""Controlled final-response replay: change only unordered SQL result row order."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import json
import hashlib
from pathlib import Path
import shutil
import statistics
import subprocess

from pilot import PROJECT_ROOT
from pilot.e2e_agent import FLUSH, Ollama
from .agent import TOOLS
from .common import append_json, load_plan, save_json, sha256, tasks
from .evaluation import evaluate
from .protocol import check_sleep_prevention, environment

DEFAULT_PLAN = 'config/diagnostic_plans/taxi_result_order_v1.json'


def row_multiset(rows):
    return Counter(json.dumps(row, sort_keys=True, allow_nan=False) for row in rows)


def borough_message(messages):
    matches = []
    for index, message in enumerate(messages):
        if message['role'] != 'tool':
            continue
        payload = json.loads(message['content'])
        if 'borough' in payload.get('columns', []):
            matches.append((index, payload))
    if len(matches) != 1:
        raise ValueError('Exactly one borough-result message is required')
    return matches[0]


def construct_inputs(base_messages, successful_messages):
    index, original = borough_message(base_messages)
    _, good = borough_message(successful_messages)
    if original['columns'] != good['columns'] or row_multiset(original['rows']) != row_multiset(good['rows']):
        raise ValueError('Historical B/C results differ in information, not just ordering')
    borough = original['columns'].index('borough')
    variants = {'original': deepcopy(base_messages)}
    orders = {'sorted': sorted(original['rows'], key=lambda row: row[borough]),
              'successful_order': good['rows']}
    for name, rows in orders.items():
        messages = deepcopy(base_messages)
        payload = deepcopy(original)
        payload['rows'] = rows
        messages[index]['content'] = json.dumps(payload)
        variants[name] = messages
    for name, messages in variants.items():
        if len(messages) != len(base_messages):
            raise ValueError('Message count changed')
        for i, (before, after) in enumerate(zip(base_messages, messages)):
            if i != index and before != after:
                raise ValueError('A non-treatment message changed')
        _, payload = borough_message(messages)
        normalized = dict(payload, rows=original['rows'])
        if normalized != original:
            raise ValueError('Columns, values or result metadata changed')
        original_message = dict(base_messages[index], content=messages[index]['content'])
        if original_message != messages[index]:
            raise ValueError('Tool name/role changed')
    return variants


def reference_from_evidence(trial, task):
    expected = {}
    for section, schema in task['output_schema'].items():
        matches = []
        for tool in trial['tools']:
            result = tool['result']
            if tool['status'] != 'ok' or result['truncated'] or not set(schema['fields']) <= set(result['columns']):
                continue
            matches.append([{field: row[result['columns'].index(field)] for field in schema['fields']}
                            for row in result['rows']])
        if len(matches) != 1:
            raise ValueError(f'Cannot establish reference for {section}')
        expected[section] = matches[0]
    return expected


def prepare(plan_path, plan):
    traces = json.loads((PROJECT_ROOT / plan['source_traces']).read_text())
    evidence = json.loads((PROJECT_ROOT / plan['source_evidence']).read_text())
    def trace(trial_id):
        return next(t for t in traces if t['phase']==plan['source_phase'] and t['trial_id']==trial_id)
    base, good = trace(plan['base_trial']), trace(plan['successful_trial'])
    if base['messages'][-1]['role']!='assistant' or good['messages'][-1]['role']!='assistant':
        raise ValueError('Source histories have no final assistant response')
    variants = construct_inputs(base['messages'][:-1],good['messages'][:-1])
    source_trial = next(t for t in evidence if t['phase']==plan['source_phase'] and t['trial_id']==plan['successful_trial'])
    if source_trial.get('verification',{}).get('evidence_ok') is not True:
        raise ValueError('Source successful trial lacks evidence verification')
    analytics = load_plan(plan['analytics_plan'])
    task = tasks(analytics)[plan['source_task']]
    expected = reference_from_evidence(source_trial,task)
    if not evaluate(source_trial['final_answer'],task,expected)['numeric_correct']:
        raise ValueError('Historical successful answer is not correct against SQL evidence')
    output = PROJECT_ROOT / plan['output_dir']
    output.mkdir(parents=True,exist_ok=False)
    paths = [plan_path,plan['source_traces'],plan['source_evidence'],plan['source_summary'],
             plan['analytics_plan'],analytics['tasks_file'], 'pilot/analytics/order_probe.py',
             'pilot/analytics/evaluation.py','pilot/analytics/agent.py','pilot/analytics/common.py','pilot/analytics/protocol.py',
             'pilot/e2e_agent.py','tests/test_sql_order_probe.py','requirements-analytics.txt']
    hashes = {}
    for relative in paths:
        source=PROJECT_ROOT/relative
        destination=output/'snapshot'/relative
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,destination)
        hashes[relative]=sha256(source)
    save_json(output/'manifest.json',{'input_hashes':hashes,
        'git_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=PROJECT_ROOT,text=True).strip(),
        'snapshot_includes_uncommitted_diagnostic':True})
    save_json(output/'inputs.json',variants)
    save_json(output/'expected.json',{'task':task,'answer':expected})
    print(output/'manifest.json')


def verify_snapshot(output):
    manifest=json.loads((output/'manifest.json').read_text())
    for path,digest in manifest['input_hashes'].items():
        if sha256(PROJECT_ROOT/path)!=digest or sha256(output/'snapshot'/path)!=digest:
            raise ValueError(f'Input changed after preparation: {path}')


def run(plan):
    output=PROJECT_ROOT/plan['output_dir']
    verify_snapshot(output)
    check_sleep_prevention()
    if (output/'trials.jsonl').exists():
        raise FileExistsError('Diagnostic already launched; no outcome-based reruns')
    env=environment(plan)
    if env['model_digest']!=plan['expected_model_digest']:
        raise ValueError('Model digest differs from the original experiment')
    save_json(output/'environment.json',env)
    inputs=json.loads((output/'inputs.json').read_text())
    expected=json.loads((output/'expected.json').read_text())
    schedule=[('warmup',c) for c in plan['schedule']['warmups']]
    schedule += [(f'b{i+1}',c) for i,block in enumerate(plan['schedule']['blocks']) for c in block]
    save_json(output/'schedule.json',schedule)
    client=Ollama(plan)
    for index,(block,condition) in enumerate(schedule):
        trial={'trial_id':f'{index+1:02d}_{block}_{condition}','block':block,'condition':condition,
               'measured':block!='warmup','scope':'FINAL_GENERATION_ONLY','status':'exception'}
        try:
            flush,a,b=client.chat(FLUSH)
            trial['flush']={'raw':flush,'wall_s':b-a}
            # Same fixed C history and tool-call IDs; only borough rows may differ.
            response,a,b=client.chat(inputs[condition],TOOLS)
            message=response.get('message',{})
            final=message.get('content')
            accuracy=evaluate(final,expected['task'],expected['answer'])
            no_calls=not message.get('tool_calls')
            complete=response.get('done_reason')!='length'
            trial.update(status='final_text' if no_calls else 'requested_more_tools',
                         final_answer=final,raw=response,latency_s=b-a,
                         input_sha256=hashlib.sha256(json.dumps(inputs[condition],sort_keys=True).encode()).hexdigest(),
                         accuracy_auto=accuracy,correct_fields=accuracy['numeric_correct'] and no_calls and complete,
                         evidence_review=None,interpretation_review=None,full_success=None)
        except Exception as error:
            trial['error']=repr(error)
        append_json(output/'trials.jsonl',trial)
        print(trial['trial_id'],trial['status'],'correct_fields='+str(trial.get('correct_fields')),flush=True)
    verify_snapshot(output)


def summarize(plan):
    output=PROJECT_ROOT/plan['output_dir']
    rows=[json.loads(line) for line in (output/'trials.jsonl').read_text().splitlines()]
    summary={}
    for condition in plan['conditions']:
        selected=[r for r in rows if r['measured'] and r['condition']==condition]
        times=[r['latency_s'] for r in selected if 'latency_s' in r]
        summary[condition]={'n':len(selected),'correct_fields':sum(r.get('correct_fields',False) for r in selected),
                            'median_final_generation_s':statistics.median(times) if times else None,
                            'failed_trials':[r['trial_id'] for r in selected if not r.get('correct_fields')]}
    save_json(output/'summary.json',summary)
    print(json.dumps(summary,indent=2))
    return summary


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=['prepare','run','report'])
    parser.add_argument('--plan',default=DEFAULT_PLAN)
    args=parser.parse_args(argv)
    plan=json.loads((PROJECT_ROOT/args.plan).read_text())
    if args.phase=='prepare':prepare(args.plan,plan)
    elif args.phase=='run':run(plan)
    else:summarize(plan)


if __name__=='__main__':
    main()
