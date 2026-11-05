"""Generate trace-replay plans for the expansion-1 OPPORTUNITY_A candidates (no model; machine labels).

  python -m pilot.replay_plans_expansion      # -> config/replay_plans/expansion1/<pair>.json (refuses to overwrite)

One plan per new OPPORTUNITY_A pair in reports/coding_expansion1/candidates.json. The method is that of
the original three replay plans (config/replay_plans/coding-o*.json): trace's exact A and B calls,
pre-A editor writes re-applied verbatim, natural-task executor at concurrency 1 vs 2, 2 warm-ups + 15
seeded blocks, network allowed, no reruns. Differences, all recorded per plan:
  - outcome checks are automatic comparisons with the trace's own recorded outputs (auto_trace_match);
  - `git diff` pairs keep the pre-A edits as uncommitted working-tree changes (as in the trace);
  - one pair whose A views `/workspace` maps it to the replay repo's parent (workspace_root_subst);
  - pre-A bash side effects (pytest/pip caches, egg-info, script outputs) are NOT reproduced; the
    setup check reports where that changes an output.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from pilot import PROJECT_ROOT

CANDS = PROJECT_ROOT / "reports/coding_expansion1/candidates.json"
NORM = "external/audit/expansion1/normalized"
OUT = PROJECT_ROOT / "config/replay_plans/expansion1"
INST = PROJECT_ROOT / "external/natural/instances"
DEFAULT_VENV = "external/natural/workspaces/URLExtract-134/venv"  # PATH only; A/B of these pairs run no Python
WRITES = {"create", "str_replace", "insert", "undo_edit"}
PY_PAIRS = {"coding-o29281-p045": "external/replay_envs/pyatv-924/venv"}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cands = [c for c in json.loads(CANDS.read_text()) if c["class"] == "OPPORTUNITY_A"]
    for c in cands:
        pid = c["pair_id"]
        p = OUT / f"{pid}.json"
        if p.exists():
            raise SystemExit(f"{p} exists; plans are fixed")
        tid = pid.rsplit("-p", 1)[0]
        n = json.loads((PROJECT_ROOT / NORM / f"{tid}.json").read_text())
        inst = json.loads((INST / f"{c['instance_id']}.json").read_text())
        a_ev, b_ev = c["A"]["event"], c["B"]["event"]
        orig = re.search(r"/workspace/[^/\s\"']+", json.dumps(c["A"]["arguments"]) + json.dumps(c["B"]["arguments"])).group(0)
        writes = [x["issued_event"] for x in n["tool_calls"] if x["issued_event"] < a_ev
                  and x["tool_name"] == "str_replace_editor" and x["arguments"].get("command") in WRITES]
        bash_pre = [x for x in n["tool_calls"] if x["issued_event"] < a_ev and x["tool_name"] == "execute_bash"]
        cmds = " ".join(x["arguments"].get("command", "") for x in (c["A"], c["B"]))
        plan = {
            "pair_id": pid, "created": "2026-11-04",
            "kind": ("Trace-guided execution replay (no model) of an expansion-1 OPPORTUNITY_A pair; method of "
                     "config/replay_plans/coding-o*.json. Measures tool-execution overlap only; the avoided model "
                     "round is NOT measured. Labels machine-generated (revised audit), NOT human-validated."),
            "trace_id": tid, "normalized_dir": NORM, "instance_id": c["instance_id"],
            "A_event": a_ev, "B_event": b_ev, "base_commit": inst["base_commit"],
            "clone_from": f"https://github.com/{inst['repo']}.git", "original_repo_path": orig,
            "venv": PY_PAIRS.get(pid, DEFAULT_VENV),
            "pre_a_state_changes": {
                "events": writes,
                "note": (f"all {len(writes)} editor writes before A, re-applied verbatim; each must fail/succeed as in "
                         f"the trace. {len(bash_pre)} bash calls before A are NOT re-run (their side effects, e.g. "
                         "pytest/pip caches, __pycache__, egg-info, installed packages, are not reproduced)")},
            "outcome_checks": "auto_trace_match",
            "outcome_checks_note": ("per call, compared with the trace's recorded output: bash = exit code + multiset of "
                                    "output lines (order-insensitive; `ls -la`: names only); editor view = set of "
                                    "numbered lines (file) or entries (directory); editor write = success in both"),
            "executor": ("pilot.natural_task.execute_response: concurrency 1 (sequential, issue order) vs 2 "
                         "(concurrent); its ordering rule (same-path editor writes; editor write vs any bash) is "
                         "kept, never overridden"),
            "adaptations": ("macOS arm64 instead of the SWE-rebench x86_64 container; /workspace/<dir> replaced by the "
                            "replay repo path; commands otherwise verbatim"),
            "schedule": {"warmup": ["sequential", "concurrent"], "blocks": 15, "seed": 2026110301},
            "retries": "none; schedule runs once; every trial kept",
            "analysis": ("per block: concurrent - sequential total; median over 15 blocks; difference of condition "
                         "medians separately; correctness = outcome checks in every trial"),
            "network": "allowed",
            "pre_plan_setup_check": "one unmeasured sequential + concurrent trial: external/replay/<pair>/setup/trials.jsonl",
        }
        if re.search(r"\bgit diff\b", cmds):
            plan["pre_a_state_as"] = "uncommitted_worktree_changes"
        if c["A"]["arguments"].get("path") == "/workspace" or c["B"]["arguments"].get("path") == "/workspace":
            plan["workspace_root_subst"] = True
            plan["repo_subdir"] = "ws/" + orig.rsplit("/", 1)[1]
        p.write_text(json.dumps(plan, indent=2) + "\n")
        print(pid, c["instance_id"], len(writes), plan.get("pre_a_state_as", ""), plan.get("repo_subdir", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
