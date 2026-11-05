"""CLI for the isolated taxi SQL-agent experiment. See docs/analytics/README.md."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from pilot import PROJECT_ROOT
from pilot.analytics.agent import run_phase
from pilot.analytics.common import DEFAULT_PLAN, experiment_dir, load_plan, save_json, sha256
from pilot.analytics.data import make_reference, prepare
from pilot.analytics.preflight import preflight
from pilot.analytics.replay import run_replay
from pilot.analytics.report import report
from pilot.analytics.protocol import freeze_snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare','reference','freeze','preflight','screen','smoke','measure','review','release-smoke','replay','release-replay','report'])
    parser.add_argument('--plan', default=DEFAULT_PLAN)
    parser.add_argument('--task', default='taxi_q1_2024_t01')
    parser.add_argument('--model-probe', action='store_true')
    parser.add_argument('--trial', type=Path)
    parser.add_argument('--reviewer')
    parser.add_argument('--label-source',choices=['human','assistant_review'],default='human')
    parser.add_argument('--note')
    parser.add_argument('--evidence-ok', choices=['yes','no'])
    parser.add_argument('--interpretation-ok', choices=['yes','no'])
    parser.add_argument('--source', choices=['reference','captured'], default='captured')
    args = parser.parse_args(argv)
    plan = load_plan(args.plan)
    directory = experiment_dir(plan)
    if args.command=='prepare':
        print(json.dumps(prepare(plan),indent=2))
    elif args.command=='freeze':
        print(freeze_snapshot(args.plan,plan))
    elif args.command=='reference':
        print(json.dumps(make_reference(plan),indent=2))
    elif args.command=='preflight':
        preflight(plan, args.model_probe)
    elif args.command in ('screen','smoke','measure'):
        run_phase(args.plan, plan, args.task, args.command)
    elif args.command=='review':
        if not args.trial or not args.reviewer or not args.note or not args.evidence_ok or not args.interpretation_ok:
            parser.error('review requires --trial, --reviewer, --note, --evidence-ok yes/no, --interpretation-ok yes/no')
        trial = args.trial.resolve()
        if trial.name!='trial.json' or not trial.is_file():
            parser.error('--trial must identify an existing trial.json')
        output = trial.parent/'review.json'
        if output.exists():
            raise FileExistsError('Review already exists; preserve it and discuss amendments separately')
        save_json(output, {'label_source':args.label_source,'reviewer':args.reviewer,'note':args.note,
                           'reviewed_utc':datetime.now(timezone.utc).isoformat(), 'trial_sha256':sha256(trial),
                           'evidence_ok':args.evidence_ok=='yes','interpretation_ok':args.interpretation_ok=='yes'})
    elif args.command in ('release-smoke','release-replay'):
        if not args.reviewer or not args.note:
            parser.error('release requires --reviewer and --note after evidence review')
        if args.command=='release-smoke':
            output=directory/'runs_e2e'/args.task/'smoke/release.json'
            inputs=[output.parent/'s1_B/trial.json',output.parent/'s2_C/trial.json']
        else:
            output=directory/'replay_release.json'
            inputs=[]
        if output.exists():
            raise FileExistsError('Release exists; refusing overwrite')
        save_json(output, {'label_source':args.label_source,'reviewer':args.reviewer,'reason':args.note,
                           'inputs':{str(p):sha256(p) for p in inputs}})
    elif args.command=='replay':
        run_replay(args.plan, plan, args.task, args.source)
    elif args.command=='report':
        report(plan)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
