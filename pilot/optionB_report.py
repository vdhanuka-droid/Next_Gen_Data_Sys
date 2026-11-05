"""Option B report: agent model requests (and time) under batching_permitted vs batching_encouraged.

  python -m pilot.optionB_report [--plan optionB_model_rounds_main17]

Reads the plan's attempts from runs/local/attempts.jsonl and each run's normalized trace.
Primary outcome: agent model requests per task, paired by task. Writes runs/local/optionB_report.json.
"""

from __future__ import annotations

import argparse
import glob
import json
import statistics as st
import sys
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT

ATT = PROJECT_ROOT / "runs/local/attempts.jsonl"
ARMS = ("batching_permitted", "batching_encouraged")


def per_attempt(a: dict) -> dict:
    rec = {"task": a["task_id"], "arm": a["arm"], "status": a.get("status"), "reward": a.get("reward"),
           "termination": a.get("termination_reason"), "raw_model_responses": a.get("n_raw_model_responses")}
    files = glob.glob(str(Path(a["run_dir"]) / "normalized" / "*.json"))
    if not files:
        return rec
    n = json.loads(Path(files[0]).read_text())
    t = n["timing"]
    if not t.get("available"):  # e.g. infrastructure_error: no dialogue events were normalized
        rec["timing_missing"] = t.get("missing_reason")
        return rec
    sizes = [b["size"] for b in n["batches"] if b["requestor"] == "assistant"]
    rec.update(agent_requests=t["n_agent_model_calls"], user_requests=t["n_user_sim_model_calls"],
               task_wall_s=t["task_wall_s"], agent_model_s=t["agent_model_s"], user_model_s=t["user_sim_model_s"],
               tool_exec_s=t["tool_exec_s"], agent_tool_calls=sum(sizes), tool_responses=len(sizes),
               multi_call_responses=sum(s > 1 for s in sizes), max_batch=max(sizes, default=0),
               agent_text_turns=t["n_agent_model_calls"] - len(sizes),
               latency_eligible=t.get("latency_eligible"), system_suspended_s=t.get("system_suspended_s"))
    return rec


def paired(rows: list[dict], key: str) -> dict:
    by = {}
    for r in rows:
        by.setdefault(r["task"], {})[r["arm"]] = r
    pairs = [p for p in by.values() if all(a in p and p[a].get(key) is not None for a in ARMS)]
    d = [p["batching_encouraged"][key] - p["batching_permitted"][key] for p in pairs]
    if not d:
        return {"n_pairs": 0}
    return {"n_pairs": len(d), "median_diff_E_minus_P": st.median(d), "mean_diff": st.mean(d),
            "n_E_lower": sum(x < 0 for x in d), "n_equal": sum(x == 0 for x in d), "n_E_higher": sum(x > 0 for x in d),
            "total_P": sum(p["batching_permitted"][key] for p in pairs),
            "total_E": sum(p["batching_encouraged"][key] for p in pairs)}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", default="optionB_model_rounds_main17")
    a = ap.parse_args(argv)
    att = [json.loads(x) for x in ATT.read_text().splitlines()]
    att = [x for x in att if (x.get("plan") or {}).get("name") == a.plan]
    rows = [per_attempt(x) for x in att]
    keys = ("agent_requests", "agent_tool_calls", "multi_call_responses", "task_wall_s", "agent_model_s",
            "user_requests", "reward")
    out = {"plan": a.plan, "n_attempts": len(rows), "per_attempt": rows,
           "per_arm": {arm: {k: [r.get(k) for r in rows if r["arm"] == arm] for k in keys} for arm in ARMS},
           "paired": {k: paired(rows, k) for k in keys}}
    (PROJECT_ROOT / "runs/local/optionB_report.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({"n_attempts": len(rows), "paired": out["paired"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
