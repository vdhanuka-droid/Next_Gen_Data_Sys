"""Sequential vs concurrent execution microbenchmark for one audited command pair.

  caffeinate -i python -m pilot.exec_bench --plan config/execution_plans/<name>.json

The plan must be committed unchanged before running (predeclaration). The schedule in the
plan (warm-ups, then alternating measured repetitions) is executed exactly once; each run is
an append-only attempt in <experiment>/runs/attempts.jsonl with a unique attempt id. Nothing is
retried. No model calls are made: this measures tool-execution overlap only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT


def plan_meta(path: Path) -> dict:
    rel = str(path.resolve().relative_to(PROJECT_ROOT))
    dirty = subprocess.run(["git", "status", "--porcelain", "--", rel], cwd=PROJECT_ROOT,
                           capture_output=True, text=True).stdout.strip()
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=PROJECT_ROOT,
                             capture_output=True).returncode == 0
    commit = subprocess.run(["git", "log", "-1", "--format=%H", "--", rel], cwd=PROJECT_ROOT,
                            capture_output=True, text=True).stdout.strip()
    return {"path": rel, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "committed_unchanged": tracked and not dirty, "plan_commit": commit}


def junit_summary(path: Path) -> dict:
    if not path.exists():
        return {"available": False}
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases = {}
    for tc in root.iter("testcase"):
        outcome = "passed"
        for tag in ("failure", "error", "skipped"):
            if tc.find(tag) is not None:
                outcome = tag
        cases[f"{tc.get('classname')}::{tc.get('name')}"] = outcome
    return {"available": True,
            "tests": sum(int(s.get("tests", 0)) for s in suites),
            "failures": sum(int(s.get("failures", 0)) for s in suites),
            "errors": sum(int(s.get("errors", 0)) for s in suites),
            "skipped": sum(int(s.get("skipped", 0)) for s in suites),
            "passed": sum(v == "passed" for v in cases.values()),
            "case_outcomes_sha256": hashlib.sha256(json.dumps(sorted(cases.items())).encode()).hexdigest(),
            "n_cases": len(cases)}


def run_proc(name: str, argv: list[str], cwd: Path, log_dir: Path, t0: float, timeout: float, out: dict) -> None:
    with open(log_dir / f"{name}.stdout", "wb") as so, open(log_dir / f"{name}.stderr", "wb") as se:
        start = time.perf_counter()
        p = subprocess.Popen(argv, cwd=cwd, stdout=so, stderr=se)
        timer = threading.Timer(timeout, p.kill)
        timer.start()
        _, status, ru = os.wait4(p.pid, 0)
        end = time.perf_counter()
        timer.cancel()
        p.returncode = os.waitstatus_to_exitcode(status)
    out[name] = {"argv": argv, "start_s": start - t0, "end_s": end - t0, "duration_s": end - start,
                 "exit_code": p.returncode, "timed_out": p.returncode == -9,
                 "user_cpu_s": ru.ru_utime, "sys_cpu_s": ru.ru_stime, "max_rss": ru.ru_maxrss}


def git_status(repo: Path) -> list[str]:
    return subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo,
                          capture_output=True, text=True).stdout.splitlines()


def run_condition(plan: dict, exp: Path, attempt_id: str, condition: str) -> dict:
    repo = PROJECT_ROOT / plan["repository"]["workspace"]
    py = str(exp / plan["commands"]["python"])
    log_dir = exp / "runs" / attempt_id
    log_dir.mkdir(parents=True, exist_ok=False)
    argv = {k: [py if x == "python" else x.replace("{junit}", str(log_dir / f"{k}.junit.xml"))
                for x in plan["commands"][k]] for k in ("A", "B")}
    before = git_status(repo)
    rec: dict = {"attempt_id": attempt_id, "condition": condition, "loadavg_before": os.getloadavg(),
                 "wall_clock_start": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    procs: dict = {}
    t_out = plan["timeouts_s"]["per_command"]
    t0 = time.perf_counter()
    if condition == "sequential":
        for k in ("A", "B"):
            run_proc(k, argv[k], repo, log_dir, t0, t_out, procs)
    else:
        th = [threading.Thread(target=run_proc, args=(k, argv[k], repo, log_dir, t0, t_out, procs)) for k in ("A", "B")]
        for t in th:
            t.start()
        for t in th:
            t.join(plan["timeouts_s"]["per_condition"])
    total = time.perf_counter() - t0
    durs = [procs[k]["duration_s"] for k in ("A", "B") if k in procs]
    rec.update(total_s=total, commands=procs,
               harness_overhead_s=total - (sum(durs) if condition == "sequential" else max(durs)),
               tests={k: junit_summary(log_dir / f"{k}.junit.xml") for k in ("A", "B")},
               git_status_changed=sorted(set(git_status(repo)) ^ set(before)),
               ok=all(procs.get(k, {}).get("exit_code") == 0 for k in ("A", "B")))
    return rec


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    args = ap.parse_args(argv)
    path = (PROJECT_ROOT / args.plan).resolve()
    plan, meta = json.loads(path.read_text()), plan_meta(path)
    if not meta["committed_unchanged"]:
        raise SystemExit("plan must be committed unchanged before measurement")
    exp = PROJECT_ROOT / "external/audit/execution_experiment" / plan["experiment_dir"]
    attempts = exp / "runs" / "attempts.jsonl"
    done = [json.loads(x) for x in attempts.read_text().splitlines()] if attempts.exists() else []
    if done:
        raise SystemExit(f"{attempts} already has {len(done)} attempt(s); the schedule runs once (no reruns)")
    env = {"platform": platform.platform(), "machine": platform.machine(), "cpu_count": os.cpu_count(),
           "python_runner": sys.version, "plan": meta,
           # macOS caffeinate asserts "on behalf of" the wrapped command's pid
           "sleep_prevented": f"(pid {os.getpid()})" in subprocess.run(["pmset", "-g", "assertions"],
                                                                       capture_output=True, text=True).stdout}
    if not env["sleep_prevented"]:
        raise SystemExit("run under `caffeinate -i` (no sleep-prevention assertion for this process)")
    (exp / "runs").mkdir(parents=True, exist_ok=True)
    (exp / "runs" / "environment.json").write_text(json.dumps(env, indent=2))
    for n, (phase, condition) in enumerate(plan["schedule"], 1):
        attempt_id = f"{n:02d}_{phase}_{condition}"
        try:
            rec = run_condition(plan, exp, attempt_id, condition)
        except Exception as e:  # recorded, not retried
            rec = {"attempt_id": attempt_id, "condition": condition, "ok": False, "exception": repr(e)}
        rec.update(phase=phase, measured=phase != "warmup")
        with open(attempts, "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"{attempt_id}: total={rec.get('total_s', float('nan')):.3f}s ok={rec['ok']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
