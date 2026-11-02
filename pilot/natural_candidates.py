"""Revised exploratory audit summary and natural-opportunity candidate table (machine labels only).

  python -m pilot.natural_candidates --labels external/audit/machine_labels/main_revised/<run>/labels_NOT_HUMAN.csv

Writes reports/natural_opportunity/{revised_summary.json, candidate_table.csv, candidate_table.md}
(gitignored: research evidence quotes decrypted benchmark text). Coding and research are reported
separately. Nothing here infers latency: the source traces carry no timing.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit_stage import MANIFEST, weighted_rates
from pilot.machine_report import load_machine_labels

OUT = PROJECT_ROOT / "reports" / "natural_opportunity"
ORIGINAL = PROJECT_ROOT / "external/audit/machine_labels/main/20261102-011515_claude-opus-5-5/labels_NOT_HUMAN.csv"
BANNER = ("REVISED EXPLORATORY MACHINE AUDIT (same 80-pair sample; not independent validation). "
          "Claude Opus 5.5 judge, rubric audit-v0.4-machine-revised; machine-generated and unvalidated.")
INSTANCES = PROJECT_ROOT / "external" / "natural" / "instances"

# Per coding trace: SWE-rebench instance, what replaying the task needs, and its local status.
CODING = {
    "coding-o20894": ("aws__aws-cli-7413", "ADAPTED env built (macOS arm64, Python 3.9.21, Cython<3 for PyYAML 5.4.1); "
                      "official tests validated with the gold patch (FAIL_TO_PASS 2/2 fail without, 22/22 pass with)"),
    "coding-o5858": ("lipoja__URLExtract-134", "not built; small pure-Python package (needs TLD data file; network-free install to be checked)"),
    "coding-o61194": ("dask__dask-4304", "not built; 2019-era dask with numpy/pandas pins that may lack macOS arm64 wheels"),
    "coding-o54347": ("bridgecrewio__checkov-211", "ADAPTED env built for the earlier experiments (Python 3.8.20; original 3.7.16)"),
    "coding-o8695": ("TheFriendlyCoder__friendlypins-63", "not built; small pure-Python package"),
    "coding-o15941": ("conan-io__conan-12397", "not built; large package with many pinned dependencies"),
    "coding-o25267": ("python-pillow__Pillow-6973", "not built; compiled C extensions"),
    "coding-o53118": ("praw-dev__praw-1398", "not built; tests use recorded network cassettes (betamax)"),
}
RESEARCH_RECON = ("BrowseComp-Plus corpus (~100K docs) plus a retriever (original: Qwen3-Embedding-8B dense index); "
                  "the original agent was o3 via the OpenAI Responses API, so a local model replaces it")
RESEARCH_CHECK = "gold answer (decrypted locally, never published) + BrowseComp-Plus answer grading"
RESEARCH_EXEC = "client executes calls sequentially (batch-only); parallel_tool_calls not disabled"
CODING_EXEC = "OpenHands execute_bash: one persistent shell, 'one command at a time'; editor calls are separate tools"


def instance_checks(instance_id: str) -> str:
    p = INSTANCES / f"{instance_id}.json"
    if not p.exists():
        return "SWE-rebench metadata not fetched"
    from pilot.natural_task import load_instance
    r = load_instance(instance_id)
    return f"SWE-rebench FAIL_TO_PASS {len(r['FAIL_TO_PASS'])} + PASS_TO_PASS {len(r['PASS_TO_PASS'])} (test_patch hidden from agent)"


def build(labels: list[dict]) -> dict:
    old = {r["pair_id"]: r for r in csv.DictReader(open(ORIGINAL))}
    m = json.loads(MANIFEST.read_text())
    summ = {"banner": BANNER, "workloads": {}}
    for w in ("coding", "research"):
        rows = [r for r in labels if r["workload"] == w]
        for r in rows:
            r["final_classification"] = r["classification"] if r["output_status"] == "valid" else "INVALID_OUTPUT"
        valid = [r for r in rows if r["output_status"] == "valid"]
        tr = [t for t in m["workloads"][w]["traces"] if t["stage"] == "main"]
        summ["workloads"][w] = {
            "n": len(rows), "invalid": len(rows) - len(valid),
            "counts": dict(Counter(r["final_classification"] for r in rows)),
            "rates": {c: {k: weighted_rates(rows, tr, c)[k] for k in ("trace_weighted_rate", "pair_weighted_rate")}
                      for c in ("OPPORTUNITY_A", "OPPORTUNITY_B", "UNCERTAIN")},
            "transitions_original_to_revised": dict(Counter(
                f"{old[r['pair_id']]['classification'] if old[r['pair_id']]['output_status'] == 'valid' else 'INVALID'}"
                f" -> {r['final_classification']}" for r in rows)),
            **{f: dict(Counter(r[f] for r in valid)) for f in (
                "structural_independence", "information_dependency", "args_prereqs_available_at_launch",
                "state_dependency", "conditional_necessity", "task_creates_opportunity", "env_concurrency_support",
                "uncertainty")},
        }
    return summ


def table(labels: list[dict]) -> list[dict]:
    out = []
    for r in labels:
        if r["output_status"] != "valid" and r["classification"] not in ("OPPORTUNITY_A", "OPPORTUNITY_B"):
            continue
        if r["classification"] not in ("OPPORTUNITY_A", "OPPORTUNITY_B", "UNCERTAIN"):
            continue
        coding = r["workload"] == "coding"
        inst, recon = CODING.get(r["trace_id"], ("", "")) if coding else ("", RESEARCH_RECON)
        out.append({
            "workload": r["workload"], "trace_id": r["trace_id"], "pair_id": r["pair_id"],
            "label": ("INVALID_OUTPUT (" + r["classification"] + ")") if r["output_status"] != "valid" else r["classification"],
            "uncertainty": r["uncertainty"], "launch_event": r["launch_event_assessed"],
            "structural_independence": r["structural_independence"],
            "launchability_evidence": r["availability_evidence"],
            "dependency_evidence": r["information_dependency_evidence"],
            "shared_state": r["state_interactions"],
            "original_executor": (CODING_EXEC if coding else RESEARCH_EXEC) + f" [judge: {r['env_concurrency_support']}]",
            "reconstruction": (f"{inst}: " if inst else "") + recon,
            "correctness_checks": instance_checks(inst) if coding else RESEARCH_CHECK,
            "task_creates_opportunity": r["task_creates_opportunity"],
            "task_naturalness_evidence": r["task_naturalness_evidence"],
            "missing_context": r["missing_context"],
        })
    order = {"OPPORTUNITY_A": 0, "OPPORTUNITY_B": 1, "UNCERTAIN": 2}
    return sorted(out, key=lambda x: (x["workload"], order.get(x["label"], 3), x["pair_id"]))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--labels", required=True)
    args = ap.parse_args(argv)
    labels = load_machine_labels(PROJECT_ROOT / args.labels)
    OUT.mkdir(parents=True, exist_ok=True)
    summ = build(labels)
    (OUT / "revised_summary.json").write_text(json.dumps(summ, indent=2))
    rows = table(labels)
    with open(OUT / "candidate_table.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    md = [f"> {BANNER}", ""]
    for w in ("coding", "research"):
        md += [f"## {w}", "", "| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0])]
        md += ["| " + " | ".join(str(x[k]).replace("|", "/").replace("\n", " ") for k in rows[0]) + " |"
               for x in rows if x["workload"] == w]
        md.append("")
    (OUT / "candidate_table.md").write_text("\n".join(md))
    print(json.dumps({w: {k: v for k, v in s.items() if k in ("counts", "rates", "invalid")} for w, s in summ["workloads"].items()}, indent=1))
    print(OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
