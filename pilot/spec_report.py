"""Analysis for the speculation phase (config/execution_plans/speculation_D.json).

  python -m pilot.spec_report

Reads the committed block runs of both tasks, writes reports/speculation_D/<task>.json (reports/ is
gitignored) and prints the paired statistics. Primary statistic: within-block paired differences
D - C and D-miss - C of total_latency_s, median over the 10 blocks. No tail claims.
"""

from __future__ import annotations

import json
import statistics as st
import sys
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT

PLAN = PROJECT_ROOT / "config/execution_plans/speculation_D.json"
OUT = PROJECT_ROOT / "reports/speculation_D"
CONDS = ("C", "D", "D-miss")


def med(xs: list) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else None


def load(task: dict) -> list[dict]:
    p = (PROJECT_ROOT / "external/audit/execution_experiment" / task["experiment_dir"] / "runs_e2e"
         / task["runs_subdir"] / "blocks" / "trials.jsonl")
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def tool_durations(t: dict) -> dict:
    """Per-suite wall duration of the run the model's answer was based on (speculative or executed)."""
    return {r["result"].get("suite"): r["result"].get("duration_s") for r in t["tools"]}


def summarize(name: str, task: dict) -> dict:
    trials = load(task)
    measured = [t for t in trials if t.get("measured")]
    by_block: dict[int, dict] = {}
    for t in measured:
        b = int(t["trial_id"].split("_")[0][1:])
        by_block.setdefault(b, {})[t["condition"]] = t
    blocks = sorted(by_block)
    paired = {}
    for c in ("D", "D-miss"):
        rows = []
        for b in blocks:
            x, y = by_block[b].get(c), by_block[b].get("C")
            if x and y and x.get("total_latency_s") and y.get("total_latency_s"):
                rows.append({"block": b, "treatment_s": x["total_latency_s"], "C_s": y["total_latency_s"],
                             "diff_s": x["total_latency_s"] - y["total_latency_s"],
                             "pct_change": 100 * (x["total_latency_s"] - y["total_latency_s"]) / y["total_latency_s"]})
        paired[c] = {"n_blocks": len(rows), "per_block": rows,
                     "median_diff_s": med([r["diff_s"] for r in rows]),
                     "median_pct_change": med([r["pct_change"] for r in rows]),
                     "blocks_favouring_treatment": sum(r["diff_s"] < 0 for r in rows),
                     "blocks_favouring_C": sum(r["diff_s"] > 0 for r in rows)}
    per_cond = {}
    for c in CONDS:
        ts = [t for t in measured if t["condition"] == c]
        suites = sorted({s for t in ts for s in tool_durations(t) if s})
        per_cond[c] = {
            "n": len(ts), "median_total_latency_s": med([t["total_latency_s"] for t in ts]),
            "totals_s": [t["total_latency_s"] for t in ts],
            "median_tokens_per_s": med([t["tokens_per_s_trial"] for t in ts]),
            "tokens_per_s": [t["tokens_per_s_trial"] for t in ts],
            "median_gen_tokens": med([t["gen_tokens"] for t in ts]),
            "median_model_wall_s": med([t["model_wall_s"] for t in ts]),
            "hits": sum(t["hits"] for t in ts), "hits_finished": sum(t["hits_finished"] for t in ts),
            "hits_running": sum(t["hits_running"] for t in ts), "misses": sum(t["misses"] for t in ts),
            "state_mismatches": sum(t["state_mismatches"] for t in ts),
            "median_hit_wait_s": med([w for t in ts for w in t["hit_wait_s"]]),
            "tool_processes_per_trial": sorted({t["n_tool_processes"] for t in ts}),
            "median_tool_duration_s": {s: med([tool_durations(t).get(s) for t in ts]) for s in suites},
            "n_success": sum(bool(t["success_auto"]) for t in ts),
            "batched_both_in_one_response": sum(bool(t["batched_both_in_one_response"]) for t in ts),
            "duplicate_tool_calls": sum(t["duplicate_tool_calls"] for t in ts),
        }
    killed = [{"trial_id": t["trial_id"], "condition": t["condition"], "measured": t["measured"], **k}
              for t in trials for k in (t.get("killed_processes") or [])]
    failures = [{"trial_id": t["trial_id"], "condition": t.get("condition"), "status": t.get("status"),
                 "success_auto": t.get("success_auto"), "accuracy_auto": t.get("accuracy_auto"),
                 "exception": t.get("exception")}
                for t in trials if not t.get("success_auto")]
    return {
        "task": name, "n_trials": len(trials), "n_measured": len(measured), "n_warmups": len(trials) - len(measured),
        "paired": paired, "per_condition": per_cond,
        "killed_processes": killed, "n_killed": len(killed),
        "median_killed_ran_s": med([k["ran_s"] for k in killed]),
        "leftover_processes": [{"trial_id": t["trial_id"], "left": t.get("leftover_processes_after_cleanup"),
                                "pre_trial": t.get("pre_trial_strays")}
                               for t in trials if t.get("leftover_processes_after_cleanup") or t.get("pre_trial_strays")],
        "correctness": {"n_success": sum(bool(t.get("success_auto")) for t in trials),
                        "n_trials": len(trials), "not_successful": failures},
        "integrity": {"git_fingerprint_unchanged_all": all(t.get("git_fingerprint_unchanged") for t in trials),
                      "latency_eligible_all": all(t.get("latency_eligible") for t in trials),
                      "max_system_suspended_s": max((t.get("system_suspended_s") or 0) for t in trials),
                      "state_mismatches_total": sum(t.get("state_mismatches", 0) for t in trials)},
    }


def main() -> int:
    plan = json.loads(PLAN.read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    for name, task in plan["tasks"].items():
        rep = summarize(name, task)
        (OUT / f"{name}.json").write_text(json.dumps(rep, indent=1))
        print(f"\n===== {name}  ({rep['n_measured']} measured, {rep['n_warmups']} warm-ups)")
        for c in CONDS:
            p = rep["per_condition"][c]
            print(f"  {c:7s} median {p['median_total_latency_s']:.2f}s  tok/s {p['median_tokens_per_s']:.2f}  "
                  f"hits {p['hits']} (fin {p['hits_finished']}/run {p['hits_running']})  miss {p['misses']}  "
                  f"procs {p['tool_processes_per_trial']}  success {p['n_success']}/{p['n']}")
            print(f"          tool medians: {({k: round(v, 2) for k, v in p['median_tool_duration_s'].items() if v})}")
        for c in ("D", "D-miss"):
            q = rep["paired"][c]
            print(f"  paired {c:7s} median {q['median_diff_s']:+.2f}s ({q['median_pct_change']:+.1f}%)  "
                  f"favouring {c}: {q['blocks_favouring_treatment']}/{q['n_blocks']}  favouring C: {q['blocks_favouring_C']}")
            print(f"          per block: {[round(r['diff_s'], 2) for r in q['per_block']]}")
        print(f"  killed {rep['n_killed']} (median ran {rep['median_killed_ran_s']}s)  leftover {rep['leftover_processes']}")
        print(f"  correctness {rep['correctness']['n_success']}/{rep['correctness']['n_trials']}  integrity {rep['integrity']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
