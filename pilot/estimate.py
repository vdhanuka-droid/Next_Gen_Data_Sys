"""Conservative scheduling-opportunity summary.

Usage (project root):
  python -m pilot.estimate --phase calibration [--structural-only]
  python -m pilot.estimate --phase main --limits 1,2,inf --synthetic-latency-ms 100,1000

Inputs:  annotations/<phase>/phase_manifest.json  (which traces)
         annotations/<phase>/consensus.csv        (adjudicated human labels)
         annotations/<phase>/groups.csv           (optional, human-validated groups)
Outputs: reports/<phase>_opportunity_summary.{json,md}

Only adjudicated human labels (consensus.csv final_* columns) are counted.
Without consensus.csv, use --structural-only (batching/concurrency/timing facts).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.annotate import ANNOT_DIR, agent_calls_in_order, pairs_for_trace, read_csv
from pilot.schedule import (
    CLASSIFICATIONS,
    INDEPENDENT,
    Group,
    greedy_pair_groups,
    group_saving,
    sanity_example,
    validate_groups,
)

REPORTS = PROJECT_ROOT / "reports"

ASSUMPTIONS = [
    "Retrospective estimate from one sequential execution; not a measured speedup.",
    "Call durations unchanged under overlap (no contention, no shared-resource slowdown).",
    "Model inference rounds are NOT removed; only tool execution time can be saved.",
    "Only non-overlapping, human-validated groups contribute; overlapping adjacent-pair savings are never summed.",
    "Greedy left-to-right grouping and greedy list scheduling under a concurrency limit are lower bounds on the optimal saving.",
    "Groups with any missing tool duration, or in a latency-ineligible trace (e.g. system sleep mid-run), are left unestimated.",
]


def load_traces(phase: str) -> list[dict]:
    man = json.loads((ANNOT_DIR / phase / "phase_manifest.json").read_text())
    traces = []
    for t in man["traces"]:
        p = Path(t["run_dir"]) / "normalized" / f"{t['trace_id']}.json"
        traces.append(json.loads(p.read_text()))
    return traces


def batch_concurrency(trace: dict) -> list[dict]:
    """Separate 'batched by the model' from 'executed concurrently' per batch."""
    calls = {c["call_id"]: c for c in trace["tool_calls"]}
    out = []
    for b in trace["batches"]:
        ivs = [calls[c]["timing"] for c in b["call_ids"]]
        timed = all(t.get("available") for t in ivs)
        overlap = None
        if timed and len(ivs) > 1:
            ivs = sorted(ivs, key=lambda t: t["start_ns"])
            overlap = any(ivs[i + 1]["start_ns"] < ivs[i]["end_ns"] for i in range(len(ivs) - 1))
        out.append({
            "batch_id": b["batch_id"],
            "requestor": b["requestor"],
            "size": b["size"],
            "executor_mode": b.get("executor_mode"),
            "timed": timed,
            "executed_with_overlap": overlap,
        })
    return out


def structural(traces: list[dict]) -> dict:
    per_trace, all_batches = [], []
    for t in traces:
        bc = batch_concurrency(t)
        all_batches += bc
        tm = t["timing"]
        agent_calls = agent_calls_in_order(t)
        per_trace.append({
            "trace_id": t["trace_id"],
            "task_id": t["task_id"],
            "reward": t["reward"],
            "termination_reason": t["termination_reason"],
            "n_agent_tool_calls": len(agent_calls),
            "n_agent_batches": sum(1 for b in bc if b["requestor"] == "assistant"),
            "n_multi_call_batches": sum(1 for b in bc if b["size"] > 1),
            "max_batch_size": max((b["size"] for b in bc), default=0),
            "n_tool_errors": sum(1 for c in agent_calls if c["error"]),
            "task_wall_s": tm.get("task_wall_s"),
            "agent_model_s": tm.get("agent_model_s"),
            "user_sim_model_s": tm.get("user_sim_model_s"),
            "tool_exec_s": tm.get("tool_exec_s"),
            "tool_exec_fraction_of_task": tm.get("tool_exec_fraction_of_task"),
            "n_tool_calls_untimed": tm.get("n_tool_calls_untimed"),
            "latency_eligible": bool(tm.get("latency_eligible")),
            "latency_ineligible_reasons": tm.get("latency_ineligible_reasons", ["not checked"]),
        })
    multi = [b for b in all_batches if b["size"] > 1]

    timing_keys = ("task_wall_s", "agent_model_s", "user_sim_model_s", "tool_exec_s")

    def tot(k):
        # Timing totals cover latency-eligible traces only (e.g. no system sleep mid-run).
        vals = [p[k] for p in per_trace if p[k] is not None
                and (k not in timing_keys or p["latency_eligible"])]
        return sum(vals) if vals else None

    return {
        "n_traces": len(traces),
        "per_trace": per_trace,
        "totals": {k: tot(k) for k in ("n_agent_tool_calls", "n_agent_batches", "n_multi_call_batches",
                                        *timing_keys)},
        "latency_ineligible_traces": {p["trace_id"]: p["latency_ineligible_reasons"]
                                      for p in per_trace if not p["latency_eligible"]},
        "multi_call_batches": {
            "count": len(multi),
            "executed_with_overlap": sum(1 for b in multi if b["executed_with_overlap"]),
            "executed_sequentially": sum(1 for b in multi if b["executed_with_overlap"] is False),
            "untimed": sum(1 for b in multi if b["executed_with_overlap"] is None),
        },
    }


def load_consensus(phase: str) -> list[dict]:
    path = ANNOT_DIR / phase / "consensus.csv"
    if not path.exists():
        raise SystemExit(f"{path} not found. Adjudicate first (python -m pilot.annotate consensus "
                         f"--phase {phase}), or pass --structural-only.")
    rows = read_csv(path)
    bad = [r["pair_id"] for r in rows
           if not r["eligibility"].startswith("excluded")
           and r.get("final_classification", "").strip() not in CLASSIFICATIONS]
    if bad:
        raise SystemExit(f"consensus.csv: missing/invalid final_classification for {bad}")
    return rows


def load_groups(phase: str, consensus_labels: dict) -> Optional[list[Group]]:
    path = ANNOT_DIR / phase / "groups.csv"
    if not path.exists():
        return None
    groups = []
    for r in read_csv(path):
        if r.get("all_pairs_confirmed", "").strip() != "Y":
            raise SystemExit(f"groups.csv {r['group_id']}: all_pairs_confirmed must be Y")
        ids = tuple(c.strip() for c in r["call_ids"].split(";") if c.strip())
        le = r.get("launch_event", "").strip()
        groups.append(Group(r["group_id"], r["trace_id"], ids, int(le) if le else None, "groups_file"))
        # Non-adjacent pairs are confirmed by the group row; adjacent ones must
        # already be INDEPENDENT_REQUIRED in consensus.csv (checked in validate).
        for i in range(len(ids)):
            for j in range(i + 2, len(ids)):
                consensus_labels.setdefault((ids[i], ids[j]), INDEPENDENT)
    return groups


def parse_limit(s: str) -> float:
    return math.inf if s.strip().lower() in ("inf", "unlimited") else float(int(s))


def lim_label(k: float) -> str:
    return "unlimited" if k == math.inf else str(int(k))


def opportunity(traces: list[dict], rows: list[dict], phase: str, limits: list[float],
                synthetic_ms: list[float]) -> dict:
    expected = {p["pair_id"]: p for t in traces for p in pairs_for_trace(t)}
    if set(expected) != {r["pair_id"] for r in rows}:
        raise SystemExit("consensus.csv pair_ids do not match the phase traces; regenerate")

    elig = [r for r in rows if r["eligibility"] == "eligible"]
    batched = [r for r in rows if r["eligibility"] == "already_batched"]
    excluded = [r for r in rows if r["eligibility"].startswith("excluded")]
    lab = Counter(r["final_classification"] for r in elig)
    n_ir = lab.get(INDEPENDENT, 0)

    labels = {(r["call_a_id"], r["call_b_id"]): r["final_classification"]
              for r in rows if not r["eligibility"].startswith("excluded")}
    launch = {(r["call_a_id"], r["call_b_id"]): (int(r["final_launch_event"])
              if r.get("final_launch_event", "").strip().isdigit() else None) for r in rows}
    call_order = {t["trace_id"]: [c["call_id"] for c in agent_calls_in_order(t)] for t in traces}
    issued = {c["call_id"]: c["issued_event_index"] for t in traces for c in t["tool_calls"]}
    calls = {c["call_id"]: c for t in traces for c in t["tool_calls"]}

    groups = load_groups(phase, labels)
    source = "groups.csv" if groups is not None else "greedy non-overlapping confirmed adjacent pairs"
    if groups is None:
        groups = greedy_pair_groups(call_order, labels, launch)
    validate_groups(groups, call_order, issued, labels)

    def dur(cid):
        tm = calls[cid]["timing"]
        return tm["exec_s"] if tm.get("available") else None

    eligible_trace = {t["trace_id"]: bool(t["timing"].get("latency_eligible")) for t in traces}
    group_rows, savings = [], {lim_label(k): 0.0 for k in limits}
    unestimated = 0
    for g in groups:
        ds = [dur(c) for c in g.call_ids] if eligible_trace.get(g.trace_id) else [None] * len(g.call_ids)
        same_batch = len({calls[c]["batch_id"] for c in g.call_ids}) == 1
        per = {lim_label(k): group_saving(ds, k) for k in limits}
        if per[lim_label(limits[0])] is None:
            unestimated += 1
        else:
            for k, v in per.items():
                savings[k] += v
        group_rows.append({"group_id": g.group_id, "trace_id": g.trace_id, "call_ids": list(g.call_ids),
                           "tools": [calls[c]["tool_name"] for c in g.call_ids],
                           "already_batched_by_model": same_batch, "durations_s": ds,
                           "launch_event": g.launch_event, "saving_s_by_limit": per})

    total_tool = sum(c["timing"]["exec_s"] for t in traces if eligible_trace[t["trace_id"]]
                     for c in t["tool_calls"] if c["timing"].get("available"))
    total_wall = sum(t["timing"]["task_wall_s"] for t in traces
                     if eligible_trace[t["trace_id"]] and t["timing"].get("available"))
    synthetic = {}
    for ms in synthetic_ms:
        synthetic[f"{ms:g}ms_per_call"] = {
            lim_label(k): sum(group_saving([ms / 1000] * len(g.call_ids), k) for g in groups)
            for k in limits
        }
    env = Counter(r.get("final_env_support", "").strip() or "unlabeled"
                  for r in rows if not r["eligibility"].startswith("excluded"))
    return {
        "pairs": {
            "total_adjacent_pairs": len(rows),
            "eligible": len(elig),
            "already_batched": len(batched),
            "already_batched_labels": dict(Counter(r["final_classification"] for r in batched)),
            "excluded": dict(Counter(r["eligibility"] for r in excluded)),
            "eligible_labels": {c: lab.get(c, 0) for c in CLASSIFICATIONS},
            "opportunity_A_rate": (n_ir / len(elig)) if elig else None,
            "opportunity_A_rate_def": "consensus INDEPENDENT_REQUIRED eligible pairs / all eligible pairs (UNCERTAIN counts in the denominator only)",
            "opportunity_B_conditional_pairs": lab.get("CONDITIONAL", 0),
            "uncertain_pairs": lab.get("UNCERTAIN", 0),
            "online_identifiable_among_IR": dict(Counter(
                r.get("final_online_identifiable", "").strip() or "unlabeled"
                for r in elig if r["final_classification"] == INDEPENDENT)),
            "env_support": dict(env),
        },
        "savings": {
            "group_source": source,
            "n_groups": len(groups),
            "n_groups_unestimated_missing_duration": unestimated,
            "idealized_tool_time_saving_s_by_concurrency_limit": savings,
            "upstream_executor_limit": 1,
            "note_limit_1": "tau2 v2.0.0 executes a batch in a for-loop (limit 1), so realizable saving under the unmodified executor is 0.",
            "total_tool_exec_s": total_tool,
            "total_task_wall_s": total_wall,
            "saving_fraction_of_task_wall_by_limit": {k: (v / total_wall if total_wall else None)
                                                     for k, v in savings.items()},
            "groups": group_rows,
        },
        "synthetic_sensitivity_NOT_MEASURED": {
            "description": "Same validated groups with every call's duration replaced by a fixed synthetic latency. Labelled synthetic; not production latency.",
            "saving_s_by_limit": synthetic,
        },
    }


def to_markdown(rep: dict) -> str:
    s = rep["structural"]
    L = [f"# Opportunity summary: {rep['phase']}", "",
         f"Generated by `python -m pilot.estimate`. Traces: {s['n_traces']}.", "",
         "## Observations (measured)", "",
         "| task | reward | agent calls | batches | multi-call | task wall s | agent model s | user sim s | tool exec ms | tool/task | latency-eligible |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for p in s["per_trace"]:
        def f(v, fmt):
            return "missing" if v is None else format(v, fmt)
        L.append(f"| {p['task_id']} | {p['reward']} | {p['n_agent_tool_calls']} | {p['n_agent_batches']} | "
                 f"{p['n_multi_call_batches']} | {f(p['task_wall_s'], '.1f')} | {f(p['agent_model_s'], '.1f')} | "
                 f"{f(p['user_sim_model_s'], '.1f')} | {f(p['tool_exec_s'] and p['tool_exec_s'] * 1000, '.2f')} | "
                 f"{f(p['tool_exec_fraction_of_task'], '.2e')} | "
                 f"{'yes' if p['latency_eligible'] else 'NO: ' + '; '.join(p['latency_ineligible_reasons'])} |")
    m = s["multi_call_batches"]
    L += ["", f"Multi-call model responses: {m['count']} (executed with overlap: {m['executed_with_overlap']}, "
          f"sequentially: {m['executed_sequentially']}, untimed: {m['untimed']}).", ""]
    if "opportunity" in rep:
        o = rep["opportunity"]
        pr, sv = o["pairs"], o["savings"]
        L += ["## Human-validated opportunity (consensus labels)", "",
              f"- Adjacent pairs: {pr['total_adjacent_pairs']}; eligible {pr['eligible']}; "
              f"already batched {pr['already_batched']}; excluded {pr['excluded']}",
              f"- Eligible labels: {pr['eligible_labels']}",
              f"- **Opportunity A rate**: {pr['opportunity_A_rate']} ({pr['opportunity_A_rate_def']})",
              f"- Opportunity B (CONDITIONAL, speculative) pairs: {pr['opportunity_B_conditional_pairs']}",
              f"- UNCERTAIN pairs: {pr['uncertain_pairs']}",
              f"- Environment support: {pr['env_support']}",
              f"- Online-identifiable among INDEPENDENT_REQUIRED: {pr['online_identifiable_among_IR']}",
              "", "## Estimates (retrospective, idealized)", "",
              f"- Groups ({sv['group_source']}): {sv['n_groups']}; unestimated (missing duration or latency-ineligible trace): "
              f"{sv['n_groups_unestimated_missing_duration']}",
              f"- Idealized tool-time saving by concurrency limit (s): {sv['idealized_tool_time_saving_s_by_concurrency_limit']}",
              f"- As fraction of total task wall time: {sv['saving_fraction_of_task_wall_by_limit']}",
              f"- Total tool exec {sv['total_tool_exec_s']:.4f} s vs total task wall {sv['total_task_wall_s']:.1f} s",
              f"- {sv['note_limit_1']}",
              "", "### Synthetic sensitivity (NOT measured latency)", "",
              f"{rep['opportunity']['synthetic_sensitivity_NOT_MEASURED']['saving_s_by_limit']}", ""]
    L += ["## Assumptions", ""] + [f"- {a}" for a in ASSUMPTIONS]
    L += ["", "## Sanity check (required example)", "", f"`{rep['sanity_example']}`", ""]
    return "\n".join(L) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    global ANNOT_DIR, REPORTS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=["openai", "local"], default="openai")
    ap.add_argument("--phase", choices=["calibration", "main"], required=True)
    ap.add_argument("--structural-only", action="store_true")
    ap.add_argument("--limits", default="1,2,inf")
    ap.add_argument("--synthetic-latency-ms", default="")
    args = ap.parse_args(argv)
    if args.profile == "local":
        ANNOT_DIR, REPORTS = PROJECT_ROOT / "annotations" / "local", PROJECT_ROOT / "reports" / "local"

    sanity = sanity_example()
    assert sanity["true_saving_s"] == 1.0 and sanity["conservative_estimator_s"] == 1.0, sanity
    traces = load_traces(args.phase)
    rep = {"phase": args.phase, "structural": structural(traces), "sanity_example": sanity,
           "assumptions": ASSUMPTIONS}
    if not args.structural_only:
        limits = [parse_limit(x) for x in args.limits.split(",")]
        synth = [float(x) for x in args.synthetic_latency_ms.split(",") if x.strip()]
        rep["opportunity"] = opportunity(traces, load_consensus(args.phase), args.phase, limits, synth)
    REPORTS.mkdir(parents=True, exist_ok=True)
    stem = REPORTS / f"{args.phase}_opportunity_summary"
    stem.with_suffix(".json").write_text(json.dumps(rep, indent=2, default=str))
    stem.with_suffix(".md").write_text(to_markdown(rep))
    print(to_markdown(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
