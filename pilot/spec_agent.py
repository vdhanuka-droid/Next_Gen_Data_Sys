"""Speculation phase: conditions D (speculative tool execution) and D-miss (wrong guess) against C.

  caffeinate -i python -m pilot.spec_agent --plan config/execution_plans/speculation_D.json --task checkov [--smoke]

Protocol: config/execution_plans/speculation_D.json (must be committed unchanged before any run).
Reuses pilot.e2e_agent for the model client, the tool runner, the answer check and the trial record;
condition C runs the same code path as the A/B/C experiment. The only additions are the speculative
cache and its hit/miss accounting. Nothing is forced, split or retried; every trial is preserved.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from pilot import PROJECT_ROOT, e2e_agent
from pilot.exec_bench import junit_summary, plan_meta
from pilot.normalize import SUSPEND_THRESHOLD_S, _suspended_s

CONDITIONS = ("C", "D", "D-miss")


def norm_args(args) -> str:
    """Frozen argument-normalization rule (speculation_D.json -> speculation_rules.argument_normalization)."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return json.dumps({"_unparsed": args}, sort_keys=True, separators=(",", ":"))
    if not isinstance(args, dict):
        return json.dumps(args, sort_keys=True, separators=(",", ":"))
    clean = {k: v for k, v in args.items() if v is not None and v != ""}
    return json.dumps(clean, sort_keys=True, separators=(",", ":"))


def fingerprint(repo: Path) -> dict:
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    st = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo,
                        capture_output=True, text=True).stdout.splitlines()
    return {"head": head, "status": sorted(st)}


def make_miss_runner(bench: dict, exp: Path, trial_dir: Path, t0: float, argv_tmpl: list[str], key: str) -> Callable[[], dict]:
    """Runs the wrong-but-plausible call. Same environment, flags and accounting as a real tool call."""
    repo = PROJECT_ROOT / bench["repository"]["workspace"]
    py = str(exp / bench["commands"]["python"])
    env = dict(os.environ)
    if bench.get("path_prepend"):
        env["PATH"] = str(exp / bench["path_prepend"]) + os.pathsep + env["PATH"]

    def run() -> dict:
        junit = trial_dir / "miss.junit.xml"
        argv = [py if x == "python" else x.replace("{junit}", str(junit)) for x in argv_tmpl]
        start = time.perf_counter()
        with open(trial_dir / "miss.log", "wb") as log:
            try:
                rc = subprocess.run(argv, cwd=repo, stdout=log, stderr=subprocess.STDOUT, timeout=300, env=env).returncode
            except subprocess.TimeoutExpired:
                rc = "timeout"
        end = time.perf_counter()
        js = junit_summary(junit)
        return {"tool": key, "call_tag": "miss", "start_s": start - t0, "end_s": end - t0,
                "result": {"suite": key, "exit_code": rc, "tests_collected": js.get("tests"), "passed": js.get("passed"),
                           "failed": js.get("failures"), "errors": js.get("errors"), "skipped": js.get("skipped"),
                           "duration_s": round(end - start, 3)},
                "case_outcomes_sha256": js.get("case_outcomes_sha256")}
    return run


def run_trial(spec: dict, task: dict, base: dict, bench: dict, exp: Path, runs_root: Path,
              trial_id: str, cond: str, measured: bool, client: e2e_agent.Ollama) -> dict:
    trial_dir = runs_root / trial_id
    trial_dir.mkdir(parents=True, exist_ok=False)
    sp = base["system_prompts"]
    system = sp["base"] + " " + sp["batching_instruction"]          # identical in C, D and D-miss
    repo = PROJECT_ROOT / bench["repository"]["workspace"]
    fp_before = fingerprint(repo)
    mono0, wall0 = time.monotonic_ns(), time.time_ns()

    flush, f0, f1 = client.chat(e2e_agent.FLUSH)                    # cache flush, not counted

    t0 = time.perf_counter()
    run_tool = e2e_agent.make_tool_runner(bench, exp, trial_dir, t0)
    # --- speculative launch (at t0, before the first model request) ---
    cache: dict[tuple[str, str], dict] = {}
    pool: Optional[ThreadPoolExecutor] = None
    fp_launch = fingerprint(repo)            # state the speculative calls run on
    if cond == "D":
        calls = task["speculative_calls"]
        pool = ThreadPoolExecutor(max_workers=len(calls))
        for i, c in enumerate(calls):
            tag = f"spec{i}"
            fut: Future = pool.submit(run_tool, c["tool"], tag)
            cache[(c["tool"], norm_args(c["arguments"]))] = {
                "call_tag": tag, "future": fut, "launch_s": time.perf_counter() - t0,
                "fingerprint": fp_launch, "requested_by_model": False, "kind": "correct"}
    elif cond == "D-miss":
        m = task["miss_call"]
        key = m["key"].split(" ")[0]
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(make_miss_runner(bench, exp, trial_dir, t0, m["argv"], key))
        cache[(key, "{}")] = {"call_tag": "miss", "future": fut, "launch_s": time.perf_counter() - t0,
                              "fingerprint": fp_launch, "requested_by_model": False, "kind": "wrong_guess"}
    spec_launch = [{"key": f"{k[0]}|{k[1]}", "call_tag": v["call_tag"], "launch_s": v["launch_s"], "kind": v["kind"]}
                   for k, v in cache.items()]

    messages = [{"role": "system", "content": system}, {"role": "user", "content": base["task"]["user_request"]}]
    requests, tool_recs, lookups, final, status = [], [], [], None, "ok"
    n_exec = len(cache)                                             # pytest processes started in this trial

    for n in range(spec["limits"]["max_model_requests_per_trial"]):
        resp, s, e = client.chat(messages, e2e_agent.TOOLS)
        msg = resp.get("message", {})
        calls = msg.get("tool_calls") or []
        eval_s = (resp.get("eval_duration") or 0) / 1e9
        requests.append({"n": n, "start_s": s - t0, "end_s": e - t0, "wall_s": e - s,
                         "total_s": (resp.get("total_duration") or 0) / 1e9, "load_s": (resp.get("load_duration") or 0) / 1e9,
                         "prompt_tokens": resp.get("prompt_eval_count"), "prompt_eval_s": (resp.get("prompt_eval_duration") or 0) / 1e9,
                         "gen_tokens": resp.get("eval_count"), "eval_s": eval_s,
                         "tokens_per_s": (resp.get("eval_count") or 0) / eval_s if eval_s else None,
                         "done_reason": resp.get("done_reason"), "n_tool_calls": len(calls),
                         "tool_names": [c["function"]["name"] for c in calls], "content": msg.get("content"), "raw": resp})
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls} if calls
                        else {"role": "assistant", "content": msg.get("content") or ""})
        if not calls:
            final = msg.get("content")
            break

        tags = [f"r{n}c{i}" for i in range(len(calls))]
        names = [c["function"]["name"] for c in calls]
        argv = [norm_args(c["function"].get("arguments", {})) for c in calls]
        plan_run, hits = [], []
        for i, (nm, tg, na) in enumerate(zip(names, tags, argv)):
            ent = cache.get((nm, na))
            dec, t_look = None, time.perf_counter()
            if ent is not None:
                if fingerprint(repo) == ent["fingerprint"]:
                    dec = "hit_finished" if ent["future"].done() else "hit_running"
                    ent["requested_by_model"] = True
                    hits.append((i, nm, tg, na, ent, dec, t_look, time.perf_counter()))
                else:
                    dec = "state_mismatch"
            if dec in (None, "state_mismatch"):
                plan_run.append((i, nm, tg, na, dec or "miss", t_look))
        results: dict[int, dict] = {}
        with ThreadPoolExecutor(max_workers=2) as ex:              # executor limit 2, unchanged from C
            futs = {ex.submit(run_tool, nm, tg): (i, nm, tg, na, dec, t_look) for i, nm, tg, na, dec, t_look in plan_run}
            for i, nm, tg, na, ent, dec, t_look, t_ready in hits:
                rec = dict(ent["future"].result())
                done = time.perf_counter()
                rec.update(call_tag=ent["call_tag"], served_from_speculation=True, request_tag=tg)
                results[i] = rec
                lookups.append({"response_index": n, "position": i, "tool": nm, "normalized_arguments": na,
                                "decision": dec, "wait_s": done - t_ready, "state_check_s": t_ready - t_look,
                                "resolution_s": done - t_look, "served_by": ent["call_tag"]})
            for fut, (i, nm, tg, na, dec, t_look) in futs.items():
                rec = fut.result()
                rec.update(served_from_speculation=False, request_tag=tg)
                results[i] = rec
                lookups.append({"response_index": n, "position": i, "tool": nm, "normalized_arguments": na,
                                "decision": dec, "wait_s": None, "resolution_s": time.perf_counter() - t_look,
                                "served_by": tg})
        n_exec += len(plan_run)
        for i, nm in enumerate(names):
            r = results[i]
            r["response_index"] = n
            tool_recs.append(r)
            messages.append({"role": "tool", "tool_name": nm, "content": json.dumps(r["result"])})
    else:
        status = "max_model_requests_reached"

    total = time.perf_counter() - t0
    # drain: speculative calls the model never asked for are awaited after the answer, outside total_latency_s
    d0 = time.perf_counter()
    spec_done = []
    for (nm, na), v in cache.items():
        rec = v["future"].result()
        spec_done.append({"key": f"{nm}|{na}", "call_tag": v["call_tag"], "kind": v["kind"],
                          "launch_s": v["launch_s"], "start_s": rec["start_s"], "end_s": rec["end_s"],
                          "duration_s": rec["end_s"] - rec["start_s"], "requested_by_model": v["requested_by_model"],
                          "finished_before_answer": rec["end_s"] <= total, "result": rec["result"]})
    if pool:
        pool.shutdown(wait=True)
    drain = time.perf_counter() - d0

    acc = e2e_agent.check_answer(final, tool_recs, base.get("answer_keywords"))
    executed = {t["tool"] for t in tool_recs if t["result"].get("exit_code") == 0 and t["result"].get("tests_collected")}
    both = set(e2e_agent.SUITE) <= executed
    gen = sum(r["gen_tokens"] or 0 for r in requests)
    ev = sum(r["eval_s"] for r in requests)
    mono1, wall1 = time.monotonic_ns(), time.time_ns()
    susp = _suspended_s(mono0, mono1, wall0, wall1)
    fp_after = fingerprint(repo)
    rec = {
        "trial_id": trial_id, "condition": cond, "executor": "concurrent", "measured": measured, "status": status,
        "total_latency_s": total, "cache_flush": {"wall_s": f1 - f0, "content": flush.get("message", {}).get("content")},
        "n_model_requests": len(requests), "gen_tokens": gen,
        "prompt_tokens": sum(r["prompt_tokens"] or 0 for r in requests),
        "model_wall_s": sum(r["wall_s"] for r in requests),
        "model_breakdown_s": {k: sum(r[k] for r in requests) for k in ("load_s", "prompt_eval_s", "eval_s", "total_s")},
        "tokens_per_s_trial": gen / ev if ev else None,
        "tokens_per_s_per_request": [r["tokens_per_s"] for r in requests],
        "tool_calls_per_response": [r["n_tool_calls"] for r in requests],
        "batched_both_in_one_response": any(set(r["tool_names"]) >= set(e2e_agent.SUITE) for r in requests),
        "speculative_launch": spec_launch, "speculative_calls": spec_done,
        "lookups": lookups,
        "hits": sum(l["decision"].startswith("hit") for l in lookups),
        "hits_finished": sum(l["decision"] == "hit_finished" for l in lookups),
        "hits_running": sum(l["decision"] == "hit_running" for l in lookups),
        "misses": sum(l["decision"] == "miss" for l in lookups),
        "state_mismatches": sum(l["decision"] == "state_mismatch" for l in lookups),
        "hit_wait_s": [l["wait_s"] for l in lookups if l["decision"].startswith("hit")],
        "n_tool_processes": n_exec, "spec_drain_s": drain,
        "tools": tool_recs, "tool_wall_s_sum": sum(t["end_s"] - t["start_s"] for t in tool_recs),
        "tool_overlap_s": e2e_agent.overlap_s(tool_recs),
        "both_suites_ran": both, "duplicate_tool_calls": len(tool_recs) - len({t["tool"] for t in tool_recs}),
        "final_answer": final, "accuracy_auto": acc,
        "success_auto": bool(both and acc["accurate_auto"] and status == "ok" and final),
        "git_fingerprint_unchanged": fp_after == fp_before, "git_fingerprint_before": fp_before,
        "system_suspended_s": susp, "latency_eligible": bool(susp is not None and susp < SUSPEND_THRESHOLD_S),
        "wall_clock_start": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(wall0 / 1e9)),
        "requests": requests, "messages": messages, "system_prompt": system,
    }
    (trial_dir / "trial.json").write_text(json.dumps(rec, indent=1, default=str))
    return rec


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--smoke", action="store_true", help="one trial per condition into <runs>/smoke/; excluded from statistics")
    a = ap.parse_args(argv)
    path = (PROJECT_ROOT / a.plan).resolve()
    spec, meta = json.loads(path.read_text()), plan_meta(path)
    if not meta["committed_unchanged"]:
        raise SystemExit("protocol must be committed unchanged before measurement")
    if f"(pid {os.getpid()})" not in subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True).stdout:
        raise SystemExit("run under `caffeinate -i`")
    task = spec["tasks"][a.task]
    base = json.loads((PROJECT_ROOT / task["base_plan"].split(" ")[0]).read_text())
    bench = json.loads((PROJECT_ROOT / task["bench_plan"]).read_text())
    e2e_agent.configure(base)
    exp = PROJECT_ROOT / "external/audit/execution_experiment" / task["experiment_dir"]
    runs_root = exp / "runs_e2e" / task["runs_subdir"] / ("smoke" if a.smoke else "blocks")
    out = runs_root / "trials.jsonl"
    if out.exists():
        raise SystemExit(f"{out} exists; the protocol runs once (no reruns)")
    runs_root.mkdir(parents=True, exist_ok=True)
    repo = PROJECT_ROOT / bench["repository"]["workspace"]
    baseline = fingerprint(repo)
    (runs_root / "environment.json").write_text(json.dumps(
        {"plan": meta, "task": a.task, "smoke": a.smoke, "pid": os.getpid(),
         "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "repo_baseline": baseline,
         "ollama_version": subprocess.run(["curl", "-s", "http://127.0.0.1:11434/api/version"],
                                          capture_output=True, text=True).stdout.strip()}, indent=2))
    client = e2e_agent.Ollama(base)
    if a.smoke:
        sched = [(f"smoke_{c}", c, False) for c in CONDITIONS]
    else:
        sched = [(f"w{i + 1}_{c}", c, False) for i, c in enumerate(task["schedule"]["warmups"])]
        sched += [(f"b{b + 1}_{c}", c, True) for b, blk in enumerate(task["schedule"]["blocks"]) for c in blk]
    for tid, cond, measured in sched:
        if fingerprint(repo) != baseline:                 # reset check; no destructive clean (untracked pre-call edits)
            raise SystemExit(f"repository drifted from baseline before {tid}; stopping (nothing is cleaned automatically)")
        try:
            rec = run_trial(spec, task, base, bench, exp, runs_root, tid, cond, measured, client)
            slim = {k: v for k, v in rec.items() if k not in ("requests", "messages")}
        except Exception as e:                            # preserved, not retried
            slim = {"trial_id": tid, "condition": cond, "measured": measured, "status": "exception", "exception": repr(e)}
        with open(out, "a") as f:
            f.write(json.dumps(slim, default=str) + "\n")
        print(f"{tid}: {slim.get('status')} total={slim.get('total_latency_s', float('nan')):.2f}s "
              f"req={slim.get('n_model_requests')} calls/resp={slim.get('tool_calls_per_response')} "
              f"hits={slim.get('hits')} miss={slim.get('misses')} procs={slim.get('n_tool_processes')} "
              f"tok/s={slim.get('tokens_per_s_trial')} ok={slim.get('success_auto')}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
