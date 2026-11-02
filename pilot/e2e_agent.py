"""Small end-to-end agent experiment: does encouraging batching (and a concurrent executor)
change latency on a two-suite test task?  Protocol: config/execution_plans/e2e_o54347_p054.json.

  caffeinate -i python -m pilot.e2e_agent --plan config/execution_plans/e2e_o54347_p054.json

Calls the local Ollama model directly (/api/chat). Every tool call the model requests is executed
exactly as requested; nothing is forced, split or retried. Every trial is appended to
external/audit/execution_experiment/<dir>/runs_e2e/trials.jsonl.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from pilot import PROJECT_ROOT
from pilot.exec_bench import git_status, junit_summary, plan_meta

TOOLS = [
    {"type": "function", "function": {
        "name": "run_cloudformation_tests",
        "description": "Run the checkov CloudFormation AWS check test suite (tests/cloudformation/checks/resource/aws/) "
                       "with pytest and return the structured result.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "run_terraform_tests",
        "description": "Run the checkov Terraform AWS check test suite (tests/terraform/checks/resource/aws/) "
                       "with pytest and return the structured result.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
]
SUITE = {"run_cloudformation_tests": ("cloudformation", "A"), "run_terraform_tests": ("terraform", "B")}
DEFAULT_BENCH = "config/execution_plans/coding-o54347-p054.json"


def configure(plan: dict) -> None:
    """Per-protocol tools; protocols without a `tools` section keep the checkov defaults above."""
    global TOOLS, SUITE
    if "tools_spec" in plan:
        TOOLS = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                   "parameters": {"type": "object", "properties": {}, "required": []}}}
                 for t in plan["tools_spec"]]
        SUITE = {t["name"]: (t["suite"], t["command_key"]) for t in plan["tools_spec"]}
FLUSH = [{"role": "user", "content": "Reply with the single word: ready"}]


class Ollama:
    def __init__(self, plan: dict):
        m = plan["model"]
        self.base, self.model, self.settings = "http://127.0.0.1:11434", m["model"], m["settings"]

    def chat(self, messages: list[dict], tools: Optional[list] = None) -> tuple[dict, float, float]:
        body = {"model": self.model, "messages": messages, "stream": False, "think": self.settings["think"],
                "keep_alive": self.settings["keep_alive"], "options": self.settings["options"]}
        if tools:
            body["tools"] = tools
        req = urllib.request.Request(f"{self.base}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=600) as r:
            raw = r.read().decode()
        return json.loads(raw), t0, time.perf_counter()


def make_tool_runner(plan_bench: dict, exp: Path, trial_dir: Path, t_origin: float) -> Callable[[str, str], dict]:
    repo = PROJECT_ROOT / plan_bench["repository"]["workspace"]
    py = str(exp / plan_bench["commands"]["python"])
    env = dict(os.environ)
    if plan_bench.get("path_prepend"):  # e.g. venv/bin first, as `python` was on PATH in the original container
        env["PATH"] = str(exp / plan_bench["path_prepend"]) + os.pathsep + env["PATH"]

    def run(name: str, call_tag: str) -> dict:
        rec: dict = {"tool": name, "call_tag": call_tag}
        if name not in SUITE:
            rec.update(start_s=time.perf_counter() - t_origin, end_s=time.perf_counter() - t_origin,
                       result={"error": f"unknown tool {name}"})
            return rec
        suite, key = SUITE[name]
        junit = trial_dir / f"{call_tag}_{suite}.junit.xml"
        argv = [py if x == "python" else x.replace("{junit}", str(junit)) for x in plan_bench["commands"][key]]
        start = time.perf_counter()
        with open(trial_dir / f"{call_tag}_{suite}.log", "wb") as log:
            try:
                rc = subprocess.run(argv, cwd=repo, stdout=log, stderr=subprocess.STDOUT, timeout=300,
                                    env=env).returncode
            except subprocess.TimeoutExpired:
                rc = "timeout"
        end = time.perf_counter()
        js = junit_summary(junit)
        result = {"suite": suite, "exit_code": rc, "tests_collected": js.get("tests"), "passed": js.get("passed"),
                  "failed": js.get("failures"), "errors": js.get("errors"), "skipped": js.get("skipped"),
                  "duration_s": round(end - start, 3)}
        rec.update(start_s=start - t_origin, end_s=end - t_origin, result=result,
                   case_outcomes_sha256=js.get("case_outcomes_sha256"))
        return rec
    return run


def overlap_s(tools: list[dict]) -> float:
    total = 0.0
    for i in range(len(tools)):
        for j in range(i + 1, len(tools)):
            a, b = tools[i], tools[j]
            total += max(0.0, min(a["end_s"], b["end_s"]) - max(a["start_s"], b["start_s"]))
    return total


def check_answer(final: str, tool_recs: list[dict], suites: Optional[dict] = None) -> dict:
    """Automatic accuracy check (manual review of every final answer is also required).
    `suites` maps suite label -> keyword that must appear in the answer."""
    suites = suites or {"cloudformation": "cloudformation", "terraform": "terraform"}
    text = (final or "").lower()
    out = {f"mentions_{s}": kw in text for s, kw in suites.items()}
    for suite in suites:
        rs = [t["result"] for t in tool_recs if t["result"].get("suite") == suite]
        if not rs:
            out[f"{suite}_passed_reported"] = False
            continue
        r = rs[-1]
        out[f"{suite}_passed_reported"] = re.search(rf"\b{r['passed']}\b", text) is not None
        out[f"{suite}_tool_failed"] = r["failed"]
    no_fail = all(t["result"].get("failed") == 0 and t["result"].get("errors") == 0 for t in tool_recs if "suite" in t["result"])
    out["claims_failures_falsely"] = bool(no_fail and re.search(r"\b[1-9]\d*\s+(tests?\s+)?(failed|failures|errors?)\b", text))
    out["accurate_auto"] = (all(out[f"mentions_{s}"] and out.get(f"{s}_passed_reported", False) for s in suites)
                            and not out["claims_failures_falsely"])
    return out


def run_trial(plan: dict, bench: dict, exp: Path, trial_id: str, cond: str, measured: bool, client: Ollama) -> dict:
    trial_dir = exp / "runs_e2e" / plan.get("runs_subdir", "") / trial_id
    trial_dir.mkdir(parents=True, exist_ok=False)
    sp = plan["system_prompts"]
    system = sp["base"] + " " + (sp["single_call_instruction"] if cond == "A" else sp["batching_instruction"])
    executor = "sequential" if cond in ("A", "B") else "concurrent"
    repo = PROJECT_ROOT / bench["repository"]["workspace"]
    git_before = git_status(repo)
    flush, f0, f1 = client.chat(FLUSH)                      # cache flush, not counted
    messages = [{"role": "system", "content": system}, {"role": "user", "content": plan["task"]["user_request"]}]
    t0 = time.perf_counter()
    run_tool = make_tool_runner(bench, exp, trial_dir, t0)
    requests, tool_recs, final, status = [], [], None, "ok"
    for n in range(plan["limits"]["max_model_requests_per_trial"]):
        resp, s, e = client.chat(messages, TOOLS)
        msg = resp.get("message", {})
        calls = msg.get("tool_calls") or []
        requests.append({"n": n, "start_s": s - t0, "end_s": e - t0, "wall_s": e - s,
                         "total_s": (resp.get("total_duration") or 0) / 1e9, "load_s": (resp.get("load_duration") or 0) / 1e9,
                         "prompt_tokens": resp.get("prompt_eval_count"), "prompt_eval_s": (resp.get("prompt_eval_duration") or 0) / 1e9,
                         "gen_tokens": resp.get("eval_count"), "eval_s": (resp.get("eval_duration") or 0) / 1e9,
                         "done_reason": resp.get("done_reason"), "n_tool_calls": len(calls),
                         "tool_names": [c["function"]["name"] for c in calls], "content": msg.get("content"),
                         "raw": resp})
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls} if calls
                        else {"role": "assistant", "content": msg.get("content") or ""})
        if not calls:
            final = msg.get("content")
            break
        tags = [f"r{n}c{i}" for i in range(len(calls))]
        names = [c["function"]["name"] for c in calls]
        if executor == "sequential":
            recs = [run_tool(nm, tg) for nm, tg in zip(names, tags)]
        else:
            with ThreadPoolExecutor(max_workers=2) as ex:
                recs = list(ex.map(run_tool, names, tags))
        for r, nm in zip(recs, names):
            r["response_index"] = n
            tool_recs.append(r)
            messages.append({"role": "tool", "tool_name": nm, "content": json.dumps(r["result"])})
    else:
        status = "max_model_requests_reached"
    total = time.perf_counter() - t0
    executed = {t["tool"] for t in tool_recs if t["result"].get("exit_code") == 0 and t["result"].get("tests_collected")}
    acc = check_answer(final, tool_recs, plan.get("answer_keywords"))
    both = set(SUITE) <= executed
    rec = {
        "trial_id": trial_id, "condition": cond, "executor": executor, "measured": measured, "status": status,
        "total_latency_s": total, "cache_flush": {"wall_s": f1 - f0, "content": flush.get("message", {}).get("content")},
        "n_model_requests": len(requests),
        "gen_tokens": sum(r["gen_tokens"] or 0 for r in requests),
        "prompt_tokens": sum(r["prompt_tokens"] or 0 for r in requests),
        "model_wall_s": sum(r["wall_s"] for r in requests),
        "model_breakdown_s": {k: sum(r[k] for r in requests) for k in ("load_s", "prompt_eval_s", "eval_s", "total_s")},
        "tool_calls_per_response": [r["n_tool_calls"] for r in requests],
        "batched_both_in_one_response": any(set(r["tool_names"]) >= set(SUITE) for r in requests),
        "tools": tool_recs,
        "tool_wall_s_sum": sum(t["end_s"] - t["start_s"] for t in tool_recs),
        "tool_overlap_s": overlap_s(tool_recs),
        "both_suites_ran": both,
        "duplicate_tool_calls": len(tool_recs) - len({t["tool"] for t in tool_recs}),
        "final_answer": final, "accuracy_auto": acc,
        "success_auto": bool(both and acc["accurate_auto"] and status == "ok" and final),
        "git_status_unchanged": git_status(repo) == git_before,
        "requests": requests, "messages": messages, "system_prompt": system,
    }
    (trial_dir / "trial.json").write_text(json.dumps(rec, indent=1, default=str))
    return rec


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    args = ap.parse_args(argv)
    path = (PROJECT_ROOT / args.plan).resolve()
    plan, meta = json.loads(path.read_text()), plan_meta(path)
    if not meta["committed_unchanged"]:
        raise SystemExit("protocol must be committed unchanged before measurement")
    if f"(pid {os.getpid()})" not in subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True).stdout:
        raise SystemExit("run under `caffeinate -i`")
    configure(plan)
    bench = json.loads((PROJECT_ROOT / plan.get("bench_plan", DEFAULT_BENCH)).read_text())
    exp = PROJECT_ROOT / "external/audit/execution_experiment" / plan["experiment_dir"]
    out = exp / "runs_e2e" / plan.get("runs_subdir", "") / "trials.jsonl"
    if out.exists():
        raise SystemExit(f"{out} exists; the protocol runs once (no reruns)")
    out.parent.mkdir(parents=True, exist_ok=True)
    (out.parent / "environment.json").write_text(json.dumps({"plan": meta, "pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, indent=2))
    client = Ollama(plan)
    sched = [(f"w{i + 1}_{c}", c, False) for i, c in enumerate(plan["schedule"]["warmups"])]
    sched += [(f"b{b + 1}_{c}", c, True) for b, blk in enumerate(plan["schedule"]["blocks"]) for c in blk]
    for tid, cond, measured in sched:
        try:
            rec = run_trial(plan, bench, exp, tid, cond, measured, client)
            slim = {k: v for k, v in rec.items() if k not in ("requests", "messages")}
        except Exception as e:  # preserved, not retried
            slim = {"trial_id": tid, "condition": cond, "measured": measured, "status": "exception", "exception": repr(e)}
        with open(out, "a") as f:
            f.write(json.dumps(slim, default=str) + "\n")
        print(f"{tid}: {slim.get('status')} total={slim.get('total_latency_s', float('nan')):.2f}s "
              f"requests={slim.get('n_model_requests')} calls/resp={slim.get('tool_calls_per_response')} "
              f"overlap={slim.get('tool_overlap_s', 0):.3f}s success={slim.get('success_auto')}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
