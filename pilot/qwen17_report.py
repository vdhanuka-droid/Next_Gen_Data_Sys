#!/usr/bin/env python3
"""Report the qwen3:1.7b C/D run next to the qwen3:8b figures.

Reads only trial records. Nothing is excluded, nothing is re-run. The paired statistic is the
within-block D - C difference, median over blocks, exactly as the 8B runs reported it.
"""
import json
import statistics
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXP = PROJECT_ROOT / "external/audit/execution_experiment"

RUNS = {
    "checkov": {
        "qwen3:1.7b": EXP / "coding-o54347-p054/runs_e2e/spec_qwen17/checkov/blocks/trials.jsonl",
        "qwen3:8b": EXP / "coding-o54347-p054/runs_e2e/spec_D/checkov/blocks/trials.jsonl",
    },
    "aws-cli-long": {
        "qwen3:1.7b": EXP / "aws-cli-7413/runs_e2e/spec_qwen17/aws-cli-long/blocks/trials.jsonl",
        "qwen3:8b": EXP / "aws-cli-7413/runs_e2e/spec_D/aws-cli-long/blocks/trials.jsonl",
    },
}


def load(path: Path) -> list[dict]:
    """Full per-trial records. trials.jsonl is the slim log - it drops `requests`, which the
    first-turn duration needs - so the per-trial trial.json files are read instead."""
    blocks = path.parent
    if not blocks.exists():
        return []
    return [json.loads(f.read_text()) for f in sorted(blocks.glob("*/trial.json"))]


def measured(trials: list[dict]) -> list[dict]:
    return [t for t in trials if t.get("measured")]


def first_turn_s(t: dict):
    r = t.get("requests") or []
    return r[0]["wall_s"] if r else None


def tool_share(t: dict):
    """Union tool span over total latency: the share of task time with a tool running."""
    tot = t.get("total_latency_s")
    if not tot:
        return None
    spans = sorted((x["start_s"], x["end_s"]) for x in t.get("tools", []))
    union, cur_s, cur_e = 0.0, None, None
    for s, e in spans:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                union += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        union += cur_e - cur_s
    return union / tot


def stat(trials: list[dict], cond: str, key):
    vals = [key(t) for t in trials if t["condition"] == cond]
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def paired(trials: list[dict]) -> tuple[list[float], dict]:
    by_block: dict[str, dict[str, float]] = {}
    for t in trials:
        blk = t["trial_id"].split("_")[0]
        by_block.setdefault(blk, {})[t["condition"]] = t["total_latency_s"]
    diffs = {b: v["D"] - v["C"] for b, v in sorted(by_block.items()) if "C" in v and "D" in v}
    return list(diffs.values()), diffs


def report(task: str, model: str, path: Path) -> dict:
    trials = load(path)
    if not trials:
        return {"task": task, "model": model, "status": "no trials found", "path": str(path)}
    ms = measured(trials)
    d, diffs = paired(ms)
    hits = sum(t.get("hits", 0) for t in ms)
    looks = sum(t.get("hits", 0) + t.get("misses", 0) + t.get("state_mismatches", 0) for t in ms)
    return {
        "task": task, "model": model,
        "n_trials_all": len(trials), "n_measured": len(ms), "n_blocks": len(d),
        "all_ok": all(t.get("status") == "ok" for t in trials),
        "all_correct": all(t.get("success_auto") for t in trials),
        "paired_D_minus_C_median_s": statistics.median(d) if d else None,
        "paired_D_minus_C_per_block": {k: round(v, 3) for k, v in diffs.items()},
        "blocks_favouring_D": sum(1 for x in d if x < 0),
        "median_total_C_s": stat(ms, "C", lambda t: t["total_latency_s"]),
        "median_total_D_s": stat(ms, "D", lambda t: t["total_latency_s"]),
        "tokens_per_s_C": stat(ms, "C", lambda t: t.get("tokens_per_s_trial")),
        "tokens_per_s_D": stat(ms, "D", lambda t: t.get("tokens_per_s_trial")),
        "first_turn_s_C": stat(ms, "C", first_turn_s),
        "first_turn_s_D": stat(ms, "D", first_turn_s),
        "tool_share_C": stat(ms, "C", tool_share),
        "tool_share_D": stat(ms, "D", tool_share),
        "speculative_hits_total": hits, "speculative_lookups_total": looks,
        "hit_rate": hits / looks if looks else None,
    }


def main() -> int:
    out = []
    for task, models in RUNS.items():
        for model, path in models.items():
            out.append(report(task, model, path))
    (PROJECT_ROOT / "reports/multiturn_model").mkdir(parents=True, exist_ok=True)
    (PROJECT_ROOT / "reports/multiturn_model/qwen17_vs_qwen8b.json").write_text(
        json.dumps(out, indent=1))

    for task in RUNS:
        rows = [r for r in out if r["task"] == task]
        print(f"\n=== {task} ===")
        if any(r.get("status") for r in rows):
            for r in rows:
                if r.get("status"):
                    print(f"  {r['model']}: {r['status']}")
            continue
        hdr = (f"{'model':11s} {'blk':>3s} {'D-C med':>9s} {'D<C':>4s} {'med C':>8s} {'med D':>8s} "
               f"{'tok/s C':>8s} {'tok/s D':>8s} {'turn1 C':>8s} {'turn1 D':>8s} "
               f"{'tool% C':>8s} {'tool% D':>8s} {'hits':>6s}")
        print(hdr)
        for r in rows:
            print(f"{r['model']:11s} {r['n_blocks']:3d} {r['paired_D_minus_C_median_s']:+9.2f} "
                  f"{r['blocks_favouring_D']:>2d}/{r['n_blocks']:<1d} "
                  f"{r['median_total_C_s']:8.2f} {r['median_total_D_s']:8.2f} "
                  f"{r['tokens_per_s_C']:8.2f} {r['tokens_per_s_D']:8.2f} "
                  f"{r['first_turn_s_C']:8.2f} {r['first_turn_s_D']:8.2f} "
                  f"{100 * r['tool_share_C']:7.1f}% {100 * r['tool_share_D']:7.1f}% "
                  f"{r['speculative_hits_total']:3d}/{r['speculative_lookups_total']:<2d}")
    print("\nMEASURED on one machine. tool% is the union tool span over total latency.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
