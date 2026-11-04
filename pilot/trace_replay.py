"""Trace-guided execution replay of audited opportunity pairs (no model calls).

  python -m pilot.trace_replay prepare --plan config/replay_plans/<pair>.json
  caffeinate -i python -m pilot.trace_replay run --plan config/replay_plans/<pair>.json
  python -m pilot.trace_replay report --plan config/replay_plans/<pair>.json [...]

prepare: clone the instance repo at its base commit into external/replay/<pair>/repo, re-apply every
  state-changing call that precedes A in the trace (verbatim arguments, only the /workspace path
  substituted), check each re-applied call fails/succeeds as it did in the trace, and commit the result
  locally as the pre-A state. Records external/replay/<pair>/prepare.json.
run: the committed plan's schedule, once (no reruns). Each trial resets the repo to the pre-A state and
  executes the trace's exact A and B calls through the natural-task executor (pilot.natural_task:
  sandboxed fresh process per bash call, same editor tool), either sequentially (concurrency 1, A then
  B) or concurrently (concurrency 2). Records timings, outputs and the outcome checks declared in the plan.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.exec_bench import plan_meta
from pilot.natural_task import Workspace, blocks, execute_response, run_editor, union_s

NORMALIZED = PROJECT_ROOT / "external/audit/coding/normalized"
REPLAY = PROJECT_ROOT / "external/replay"
WRITES = {"create", "str_replace", "insert", "undo_edit"}


def load_trace(trace_id: str) -> tuple[dict, dict, dict]:
    d = json.loads((NORMALIZED / f"{trace_id}.json").read_text())
    calls = {c["call_id"]: c for c in d["tool_calls"]}
    results = {e.get("call_id"): e["text"] for e in d["events"] if e["role"] == "tool"}
    return d, calls, results


def subst(args: dict, orig: str, repo: Path) -> dict:
    return {k: (v.replace(orig, str(repo)) if isinstance(v, str) else v) for k, v in args.items()}


def event_call(d: dict, calls: dict, idx: int) -> dict:
    (e,) = [e for e in d["events"] if e["idx"] == idx]
    (cid,) = e["call_ids"]
    return calls[cid]


def ws_for(plan: dict, base: str) -> Workspace:
    pd = REPLAY / plan["pair_id"]
    ws = Workspace({"workspace": {"repo": str((pd / "repo").relative_to(PROJECT_ROOT)), "venv": plan["venv"]},
                    "instance": {"base_commit": base}})
    # the shared, already-built venv lives outside the replay workspace: readable, never writable
    venv = ws.venv_bin.parent
    ws.sandbox = ws.sandbox.replace('(allow file-write*', f'(allow file-read* (subpath "{venv}"))\n(allow file-write*', 1)
    if plan.get("network") == "allowed":  # no agent here; the original containers had network access
        ws.sandbox = ws.sandbox.replace('(deny network-outbound (remote ip "*:*"))', '')
    return ws


def cmd_prepare(plan: dict) -> int:
    pd = REPLAY / plan["pair_id"]
    repo = pd / "repo"
    if repo.exists():
        raise SystemExit(f"{repo} exists; prepare runs once")
    pd.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--no-checkout", plan["clone_from"], str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", plan["base_commit"]], check=True)
    d, calls, results = load_trace(plan["trace_id"])
    ws = ws_for(plan, plan["base_commit"])
    log = []
    for idx in plan["pre_a_state_changes"]["events"]:
        c = event_call(d, calls, idx)
        assert c["tool_name"] == "str_replace_editor" and c["arguments"].get("command") in WRITES, (idx, c["tool_name"])
        out, info = run_editor(ws, subst(c["arguments"], plan["original_repo_path"], repo), {})
        orig_err = results[c["call_id"]].lstrip().startswith("ERROR")
        log.append({"event": idx, "command": c["arguments"]["command"], "path": c["arguments"].get("path"),
                    "replay_error": info["error"], "trace_error": orig_err, "match": info["error"] == orig_err,
                    "replay_output": out[:300]})
    if not all(x["match"] for x in log):
        (pd / "prepare.json").write_text(json.dumps({"ok": False, "log": log}, indent=2))
        raise SystemExit("a re-applied call did not behave as in the trace; see prepare.json")
    g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout  # noqa: E731
    if log:
        g("add", "-A")
        g("-c", "user.name=replay", "-c", "user.email=replay@local", "commit", "-qm",
          f"pre-A state of {plan['pair_id']}: trace events {plan['pre_a_state_changes']['events']} re-applied")
    pre_a = g("rev-parse", "HEAD").strip()
    rec = {"ok": True, "pre_a_commit": pre_a, "base_commit": plan["base_commit"], "log": log,
           "diff_stat": g("diff", "--stat", plan["base_commit"], pre_a)}
    (pd / "prepare.json").write_text(json.dumps(rec, indent=2))
    print(json.dumps({k: rec[k] for k in ("ok", "pre_a_commit", "diff_stat")}, indent=1))
    return 0


def checks(plan: dict, recs: list[dict]) -> dict:
    out = {}
    for k, r in zip(("A", "B"), recs):
        spec = plan["outcome_checks"][k]
        text = r["content"]
        res = {"exit_code": r.get("exit_code"), "error": r["error"]}
        if "pytest_summary_regex" in spec:
            m = re.findall(spec["pytest_summary_regex"], text)
            res["summary"] = m[-1] if m else None
        ok = all(s in text for s in spec.get("must_contain", []))
        if "exit_code" in spec:
            ok = ok and r.get("exit_code") == spec["exit_code"]
        if "summary_counts" in spec:
            ok = ok and res.get("summary") is not None and all(
                f"{n} {w}" in res["summary"] for w, n in spec["summary_counts"].items())
        if spec.get("no_error"):
            ok = ok and not r["error"]
        res["ok"] = ok
        out[k] = res
    return out


def cmd_run(plan: dict, path: Path) -> int:
    meta = plan_meta(path)
    if not meta["committed_unchanged"]:
        raise SystemExit("plan must be committed unchanged before measurement")
    pd = REPLAY / plan["pair_id"]
    prep = json.loads((pd / "prepare.json").read_text())
    if not prep["ok"]:
        raise SystemExit("prepare failed")
    out = pd / "runs"
    if (out / "trials.jsonl").exists():
        raise SystemExit("schedule already run (no reruns)")
    env = {"plan": meta, "pre_a_commit": prep["pre_a_commit"], "loadavg": os.getloadavg(),
           "sleep_prevented": f"(pid {os.getpid()})" in subprocess.run(["pmset", "-g", "assertions"],
                                                                       capture_output=True, text=True).stdout}
    if not env["sleep_prevented"]:
        raise SystemExit("run under `caffeinate -i`")
    out.mkdir(parents=True)
    (out / "environment.json").write_text(json.dumps(env, indent=2))
    ws = ws_for(plan, prep["pre_a_commit"])
    baseline = ws.state()
    d, calls, _ = load_trace(plan["trace_id"])
    fcalls = [{"function": {"name": event_call(d, calls, i)["tool_name"],
                            "arguments": subst(event_call(d, calls, i)["arguments"], plan["original_repo_path"], ws.repo)}}
              for i in (plan["A_event"], plan["B_event"])]
    s = plan["schedule"]
    sched = [("warmup", c) for c in s["warmup"]] + [
        (f"b{n + 1}", c) for n, b in enumerate(blocks(s["seed"], s["blocks"], ["sequential", "concurrent"])) for c in b]
    for n, (phase, cond) in enumerate(sched, 1):
        tid = f"{n:02d}_{phase}_{cond}"
        dirty = ws.reset(baseline)
        t0 = time.perf_counter()
        recs = execute_response(ws, fcalls, t0, 1 if cond == "sequential" else 2)
        total = time.perf_counter() - t0
        rec = {"trial_id": tid, "phase": phase, "measured": phase != "warmup", "condition": cond,
               "total_s": total, "span_s": max(r["end_s"] for r in recs) - min(r["start_s"] for r in recs),
               "busy_union_s": union_s(recs), "sum_durations_s": sum(r["duration_s"] for r in recs),
               "calls": [{k: r[k] for k in ("tool", "start_s", "end_s", "duration_s", "error", "waited_for")}
                         | {"exit_code": r.get("exit_code"), "content_head": r["content"][:400],
                            "content_tail": r["content"][-400:]} for r in recs],
               "checks": checks(plan, recs), "reset_before_dirty": dirty}
        rec["ok"] = all(v["ok"] for v in rec["checks"].values())
        with open(out / "trials.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"{tid}: total={total:.3f}s ok={rec['ok']}", flush=True)
    end_dirty = ws.reset(baseline)
    (out / "end_state.json").write_text(json.dumps({"reset_after_last_dirty": end_dirty}))
    return 0


def summarize(plan: dict) -> dict:
    rows = [json.loads(x) for x in (REPLAY / plan["pair_id"] / "runs" / "trials.jsonl").read_text().splitlines()]
    m = [r for r in rows if r["measured"]]
    by = {c: [r for r in m if r["condition"] == c] for c in ("sequential", "concurrent")}
    med = {c: statistics.median(r["total_s"] for r in v) for c, v in by.items()}
    diffs = []
    for b in sorted({r["phase"] for r in m}):
        t = {r["condition"]: r["total_s"] for r in m if r["phase"] == b}
        diffs.append((t["concurrent"] - t["sequential"], (t["concurrent"] - t["sequential"]) / t["sequential"]))
    durs = {k: statistics.median(r["calls"][i]["duration_s"] for r in by["sequential"]) for i, k in enumerate("AB")}
    return {"pair": plan["pair_id"], "n_trials": len(rows), "n_measured": len(m),
            "all_ok": all(r["ok"] for r in rows), "n_ok": sum(r["ok"] for r in rows),
            "median_A_s_seq": durs["A"], "median_B_s_seq": durs["B"],
            "median_total_seq_s": med["sequential"], "median_total_conc_s": med["concurrent"],
            "paired_median_diff_s": statistics.median(x for x, _ in diffs),
            "paired_median_diff_pct": 100 * statistics.median(y for _, y in diffs),
            "blocks_favoring_concurrent": sum(x < 0 for x, _ in diffs), "n_blocks": len(diffs),
            "diff_of_medians_s": med["concurrent"] - med["sequential"]}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["prepare", "run", "report"])
    ap.add_argument("--plan", required=True, nargs="+")
    a = ap.parse_args(argv)
    for p in a.plan:
        path = (PROJECT_ROOT / p).resolve()
        plan = json.loads(path.read_text())
        if a.cmd == "prepare":
            cmd_prepare(plan)
        elif a.cmd == "run":
            cmd_run(plan, path)
        else:
            print(json.dumps(summarize(plan), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
