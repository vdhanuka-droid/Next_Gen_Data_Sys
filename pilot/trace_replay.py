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
from pilot.natural_task import Workspace, blocks, execute_response, ordering_deps, run_editor, union_s

NORMALIZED = PROJECT_ROOT / "external/audit/coding/normalized"
REPLAY = PROJECT_ROOT / "external/replay"
WRITES = {"create", "str_replace", "insert", "undo_edit"}


def load_trace(trace_id: str, plan: Optional[dict] = None) -> tuple[dict, dict, dict]:
    nd = PROJECT_ROOT / plan["normalized_dir"] if plan and plan.get("normalized_dir") else NORMALIZED
    d = json.loads((nd / f"{trace_id}.json").read_text())
    calls = {c["call_id"]: c for c in d["tool_calls"]}
    results = {e.get("call_id"): e["text"] for e in d["events"] if e["role"] == "tool"}
    return d, calls, results


def subst(args: dict, orig: str, repo: Path, ws_root: Optional[Path] = None) -> dict:
    """Original repo path -> replay repo. With ws_root (plan `workspace_root_subst`), a remaining bare
    `/workspace` (the parent of the original repo) -> the replay repo's parent."""
    def f(v):
        v = v.replace(orig, str(repo))
        if ws_root is not None and (v == "/workspace" or v.startswith("/workspace/")):
            v = str(ws_root) + v[len("/workspace"):]
        return v
    return {k: (f(v) if isinstance(v, str) else v) for k, v in args.items()}


def repo_dir(plan: dict) -> Path:
    return REPLAY / plan["pair_id"] / plan.get("repo_subdir", "repo")


def _subst(plan: dict, args: dict, repo: Path) -> dict:
    return subst(args, plan["original_repo_path"], repo, repo.parent if plan.get("workspace_root_subst") else None)


def event_call(d: dict, calls: dict, idx: int) -> dict:
    (e,) = [e for e in d["events"] if e["idx"] == idx]
    (cid,) = e["call_ids"]
    return calls[cid]


def ws_for(plan: dict, base: str) -> Workspace:
    ws = Workspace({"workspace": {"repo": str(repo_dir(plan).relative_to(PROJECT_ROOT)), "venv": plan["venv"]},
                    "instance": {"base_commit": base}})
    # the shared, already-built venv lives outside the replay workspace: readable, never writable
    venv = ws.venv_bin.parent
    ws.sandbox = ws.sandbox.replace('(allow file-write*', f'(allow file-read* (subpath "{venv}"))\n(allow file-write*', 1)
    if plan.get("network") == "allowed":  # no agent here; the original containers had network access
        ws.sandbox = ws.sandbox.replace('(deny network-outbound (remote ip "*:*"))', '')
    return ws


def cmd_prepare(plan: dict) -> int:
    pd = REPLAY / plan["pair_id"]
    repo = repo_dir(plan)
    if repo.exists():
        raise SystemExit(f"{repo} exists; prepare runs once")
    repo.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--no-checkout", plan["clone_from"], str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", plan["base_commit"]], check=True)
    d, calls, results = load_trace(plan["trace_id"], plan)
    ws = ws_for(plan, plan["base_commit"])
    log = []
    for idx in plan["pre_a_state_changes"]["events"]:
        c = event_call(d, calls, idx)
        assert c["tool_name"] == "str_replace_editor" and c["arguments"].get("command") in WRITES, (idx, c["tool_name"])
        out, info = run_editor(ws, _subst(plan, c["arguments"], repo), {})
        orig_err = results[c["call_id"]].lstrip().startswith("ERROR")
        match, note = info["error"] == orig_err, None
        args = c["arguments"]
        if (not match and orig_err and "`new_str` and `old_str` must be different" in results[c["call_id"]]
                and args.get("old_str") == args.get("new_str")):
            # OpenHands rejects an identical replacement; our editor applies it as a no-op: same file state
            match, note = True, "state-equivalent: trace rejected old_str == new_str; replay applied a no-op replacement"
        log.append({"event": idx, "command": args["command"], "path": args.get("path"),
                    "replay_error": info["error"], "trace_error": orig_err, "match": match, "note": note,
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


META = ("[The command completed", "[Current working directory", "[Python interpreter", "[Command finished with exit code")


def _trace_exit(t: str) -> Optional[int]:
    m = re.search(r"\[(?:Command finished with exit code|The command completed with exit code) (-?\d+)", t)
    return int(m.group(1)) if m else None


def trace_match(call: dict, trace_out: str, replay_out: str, repo: Path, orig: str) -> dict:
    """Compare a replayed output with the trace's recorded output (auto_trace_match).
    bash: exit code and the multiset of output lines (order-insensitive: filesystem order differs);
    `ls -la`: the set of listed names. editor view of a file: the set of numbered lines; of a directory:
    the set of entries. editor writes: success in both."""
    name, a = call["tool_name"], call["arguments"]
    rep_txt = replay_out.replace(str(repo.parent) + "/" + repo.name, orig).replace(str(repo), orig)
    if name == "execute_bash":
        cmd = a.get("command", "")
        t_lines = [x for x in trace_out.splitlines() if not x.startswith(META)]
        if t_lines and t_lines[0].strip() == cmd.strip():  # the shell echoed the command
            t_lines = t_lines[1:]
        r_lines = rep_txt.splitlines()
        code = int(re.match(r"\[exit code (-?\d+)\]", r_lines[0]).group(1))
        r_lines = r_lines[1:]
        # display normalization: the trace's terminal expanded tabs (8 columns)
        norm = lambda xs: [x.expandtabs(8).rstrip() for x in xs if x.strip()]  # noqa: E731
        t_lines, r_lines = norm(t_lines), norm(r_lines)
        if re.search(r"\bls -la\b", cmd):
            names = lambda xs: sorted(x.split()[-1] for x in xs if not x.startswith("total"))  # noqa: E731
            t_lines, r_lines = names(t_lines), names(r_lines)
        from collections import Counter
        tc, rc = Counter(t_lines), Counter(r_lines)
        miss, extra = list((tc - rc).elements()), list((rc - tc).elements())
        ok = code == _trace_exit(trace_out) and not miss and not extra
        return {"ok": ok, "exit_code": code, "trace_exit_code": _trace_exit(trace_out), "n_trace_lines": len(t_lines),
                "missing_vs_trace": miss[:5], "extra_vs_trace": extra[:5], "n_missing": len(miss), "n_extra": len(extra)}
    cmd = a.get("command")
    if cmd == "view":
        if trace_out.startswith("Here's the files and directories"):
            root = a["path"].rstrip("/")
            ents = lambda xs: {x.rstrip("/")[len(root) + 1:] for x in xs if x.startswith(root + "/") and x.rstrip("/") != root}  # noqa: E731
            t_set = ents(trace_out.splitlines()[1:])
            r_set = {x for x in replay_out.splitlines() if x.strip()}
        else:
            num = lambda xs: {x.rstrip() for x in xs if re.match(r"^\s*\d+\t", x)}  # noqa: E731
            t_set, r_set = num(trace_out.splitlines()), num(replay_out.splitlines())
            # display normalization: OpenHands' `cat -n` view prints one extra, empty numbered line after a
            # file's final newline; our editor does not (file content identical)
            nums = [int(x.split()[0]) for x in t_set]
            last = f"{max(nums):6}" if nums else None
            if last in t_set and not any(int(x.split()[0]) == max(nums) for x in r_set):
                t_set = t_set - {last}
        return {"ok": t_set == r_set, "n_trace": len(t_set), "missing_vs_trace": sorted(t_set - r_set)[:5],
                "extra_vs_trace": sorted(r_set - t_set)[:5], "n_missing": len(t_set - r_set), "n_extra": len(r_set - t_set)}
    trace_err = trace_out.lstrip().startswith("ERROR") or "Error" in trace_out[:40]
    replay_err = replay_out.startswith("Error")
    return {"ok": trace_err == replay_err, "trace_error": trace_err, "replay_error": replay_err}


def checks(plan: dict, recs: list[dict], auto: Optional[dict] = None) -> dict:
    if plan["outcome_checks"] == "auto_trace_match":
        return {k: {**trace_match(auto["calls"][k], auto["outputs"][k], r["content"], auto["repo"], plan["original_repo_path"]),
                    "error": r["error"]} for k, r in zip(("A", "B"), recs)}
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


def cmd_run(plan: dict, path: Path, setup: bool = False) -> int:
    """setup=True: one unmeasured sequential and one concurrent trial before the plan is committed
    (faithfulness check against the trace); writes setup_check.jsonl, never runs/trials.jsonl."""
    meta = plan_meta(path)
    if not meta["committed_unchanged"] and not setup:
        raise SystemExit("plan must be committed unchanged before measurement")
    pd = REPLAY / plan["pair_id"]
    prep = json.loads((pd / "prepare.json").read_text())
    if not prep["ok"]:
        raise SystemExit("prepare failed")
    out = pd / ("setup" if setup else "runs")
    if (out / "trials.jsonl").exists():
        raise SystemExit("schedule already run (no reruns)")
    env = {"plan": meta, "pre_a_commit": prep["pre_a_commit"], "loadavg": os.getloadavg(),
           "sleep_prevented": f"(pid {os.getpid()})" in subprocess.run(["pmset", "-g", "assertions"],
                                                                       capture_output=True, text=True).stdout}
    if not env["sleep_prevented"]:
        raise SystemExit("run under `caffeinate -i`")
    out.mkdir(parents=True)
    (out / "environment.json").write_text(json.dumps(env, indent=2))
    worktree = plan.get("pre_a_state_as") == "uncommitted_worktree_changes"
    ws = ws_for(plan, plan["base_commit"] if worktree else prep["pre_a_commit"])

    def reset(baseline):
        dirty = ws.reset(baseline) if baseline is not None else []
        if worktree:  # pre-A edits as uncommitted changes vs base (as in the trace): `git diff` sees them
            ws.git("checkout", prep["pre_a_commit"], "--", ".")
            ws.git("reset", "-q", plan["base_commit"])
            dirty = sorted(set(ws.state()) ^ set(baseline)) if baseline is not None else []
        return dirty

    if worktree:
        ws.reset([]); reset(None)  # noqa: E702
    baseline = ws.state()
    d, calls, results = load_trace(plan["trace_id"], plan)
    pair_calls = {k: event_call(d, calls, plan[f"{k}_event"]) for k in "AB"}
    auto = {"calls": pair_calls, "outputs": {k: results[c["call_id"]] for k, c in pair_calls.items()}, "repo": ws.repo}
    fcalls = [{"function": {"name": pair_calls[k]["tool_name"], "arguments": _subst(plan, pair_calls[k]["arguments"], ws.repo)}}
              for k in "AB"]
    s = plan["schedule"]
    sched = [("setup", "sequential"), ("setup", "concurrent")] if setup else [("warmup", c) for c in s["warmup"]] + [
        (f"b{n + 1}", c) for n, b in enumerate(blocks(s["seed"], s["blocks"], ["sequential", "concurrent"])) for c in b]
    for n, (phase, cond) in enumerate(sched, 1):
        tid = f"{n:02d}_{phase}_{cond}"
        dirty = reset(baseline)
        t0 = time.perf_counter()
        recs = execute_response(ws, fcalls, t0, 1 if cond == "sequential" else 2)
        total = time.perf_counter() - t0
        rec = {"trial_id": tid, "phase": phase, "measured": phase not in ("warmup", "setup"), "condition": cond,
               "total_s": total, "span_s": max(r["end_s"] for r in recs) - min(r["start_s"] for r in recs),
               "busy_union_s": union_s(recs), "sum_durations_s": sum(r["duration_s"] for r in recs),
               "calls": [{k: r[k] for k in ("tool", "start_s", "end_s", "duration_s", "error", "waited_for")}
                         | {"exit_code": r.get("exit_code"), "content_head": r["content"][:400],
                            "content_tail": r["content"][-400:]} for r in recs],
               "checks": checks(plan, recs, auto), "reset_before_dirty": dirty,
               "executor_ordering_deps": ordering_deps(ws, fcalls)}
        rec["ok"] = all(v["ok"] for v in rec["checks"].values())
        with open(out / "trials.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"{tid}: total={total:.3f}s ok={rec['ok']}", flush=True)
    end_dirty = reset(baseline)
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
    ap.add_argument("cmd", choices=["prepare", "setup-check", "run", "report"])
    ap.add_argument("--plan", required=True, nargs="+")
    a = ap.parse_args(argv)
    for p in a.plan:
        path = (PROJECT_ROOT / p).resolve()
        plan = json.loads(path.read_text())
        if a.cmd == "prepare":
            cmd_prepare(plan)
        elif a.cmd == "run":
            cmd_run(plan, path)
        elif a.cmd == "setup-check":
            cmd_run(plan, path, setup=True)
        else:
            print(json.dumps(summarize(plan), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
