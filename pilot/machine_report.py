"""EXPLORATORY report from machine (LLM) labels only. Not a human-validated estimate.

  python -m pilot.machine_report --labels external/audit/machine_labels/main/<run>/labels_NOT_HUMAN.csv

This path exists so the machine-only audit can be summarized without touching the human
annotation path: it refuses any row whose label_source is not `llm:*`, never reads or writes
annotations/audit/stage/*, and writes to reports/machine_exploratory/ (gitignored; research
evidence text contains decrypted benchmark content and must not be published).
pilot.audit_stage estimate (human consensus only) is unchanged.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import _clip, load_norm, read_csv
from pilot.audit_stage import MANIFEST, weighted_rates

OUT = PROJECT_ROOT / "reports" / "machine_exploratory"
BANNER = ("EXPLORATORY — MACHINE LABELS ONLY (Claude Opus 5.5 judge, rubric audit-v0.3-machine). "
          "Unvalidated: no human reference labels. No timing in the source traces: no latency or savings.")
ENV_OK = {"SUPPORTED", "BATCH_ONLY"}


def load_machine_labels(path: Path) -> list[dict]:
    rows = read_csv(path)
    bad = [r["pair_id"] for r in rows if not r.get("label_source", "").startswith("llm:")]
    if bad:
        raise SystemExit(f"non-machine label_source in {len(bad)} row(s) (e.g. {bad[:3]}); "
                         "this exploratory path accepts machine labels only")
    if "annotations/audit/stage" in str(path.resolve()):
        raise SystemExit("machine labels must not live in the human annotation directory")
    return rows


def candidate_rank(r: dict) -> tuple:
    """Clearest first: A before B; environment batch-capable or supported; low uncertainty."""
    return ({"OPPORTUNITY_A": 0, "OPPORTUNITY_B": 1}[r["classification"]],
            0 if r["env_concurrency_support"] in ENV_OK else 1,
            {"LOW": 0, "MEDIUM": 1, "HIGH": 2}.get(r["uncertainty"], 3))


def build(labels: list[dict]) -> dict:
    m = json.loads(MANIFEST.read_text())
    calls = {}
    for w in ("coding", "research"):
        for n in load_norm(w):
            calls.update({c["call_id"]: c for c in n["tool_calls"]})
    sheet = {r["pair_id"]: r for r in read_csv(PROJECT_ROOT / "annotations/audit/stage/main/rater_A.csv")}
    rep = {"banner": BANNER, "workloads": {}}
    for w in ("coding", "research"):
        rows = [r for r in labels if r["workload"] == w]
        for r in rows:
            r["final_classification"] = r["classification"] if r["output_status"] == "valid" else "INVALID_OUTPUT"
        traces = [t for t in m["workloads"][w]["traces"] if t["stage"] == "main"]
        cand = [r for r in rows if r["final_classification"] in ("OPPORTUNITY_A", "OPPORTUNITY_B")]
        table = []
        for r in sorted(cand, key=candidate_rank):
            s = sheet[r["pair_id"]]
            a, b = calls[s["call_a_id"]], calls[s["call_b_id"]]
            table.append({
                "pair_id": r["pair_id"], "class": r["classification"], "uncertainty": r["uncertainty"],
                "env_concurrency_support": r["env_concurrency_support"], "env_permission": r["env_permission"],
                "launch_event": r["launch_event_assessed"],
                "A": f"[{s['call_a_event']}] {a['tool_name']} {_clip(json.dumps(a['arguments'], ensure_ascii=False), 160)}",
                "B": f"[{s['call_b_event']}] {b['tool_name']} {_clip(json.dumps(b['arguments'], ensure_ascii=False), 160)}",
                "availability_evidence": r.get("availability_evidence", ""),
                "dependency_evidence": r.get("dependency_evidence", ""),
                "state_interactions": r.get("state_interactions", ""),
                "justification_evidence": r.get("justification_evidence", ""),
                "conditional_necessity": r["conditional_necessity"],
            })
        valid = [r for r in rows if r["output_status"] == "valid"]
        rep["workloads"][w] = {
            "n_pairs": len(rows), "n_valid_outputs": len(valid),
            "counts": dict(Counter(r["final_classification"] for r in rows)),
            "machine_proportions": {
                c: {k: weighted_rates(rows, traces, c)[k] for k in
                    ("trace_weighted_rate", "pair_weighted_rate", "estimated_pairs_in_traces", "eligible_pairs_in_traces")}
                for c in ("OPPORTUNITY_A", "OPPORTUNITY_B")},
            "environment_all_pairs": dict(Counter(r["env_concurrency_support"] for r in valid)),
            "environment_A_B_candidates": {
                "supported_or_batch_only": sum(r["env_concurrency_support"] in ENV_OK for r in cand),
                "blocked": sum(r["env_concurrency_support"] == "BLOCKED" for r in cand),
                "unknown": sum(r["env_concurrency_support"] == "UNCERTAIN" for r in cand)},
            "uncertainty_all_pairs": dict(Counter(r["uncertainty"] for r in valid)),
            "duplicate_or_erroneous_flagged": sum(r["duplicate_or_erroneous"] not in ("NONE", "") for r in valid),
            "evidence_table": table,
        }
    rep["limitations"] = [
        "Labels come from one LLM judge, with no human reference labels, so accuracy, false-positive and false-negative rates are unknown.",
        "The judge prompt and rubric were developed on the 20 calibration pairs, then frozen (commit c023c08) before these 80 main pairs were labeled.",
        "Each workload has 8 traces x 5 sampled pairs. Proportions are weighted by the sampling design but carry large sampling error, and no CIs are given.",
        "One model and one scaffold per workload; research response boundaries are inferred.",
        "No timing in either source: nothing about latency or time saved can be inferred.",
        "BATCH_ONLY means calls can be requested together but run sequentially, so a batch would save model rounds, not tool time.",
    ]
    return rep


def to_md(rep: dict) -> str:
    L = ["# Machine-only exploratory opportunity audit (main pairs)", "", f"**{rep['banner']}**", ""]
    for w, v in rep["workloads"].items():
        L += [f"## {w}", "", f"Pairs: {v['n_pairs']} (valid judge outputs {v['n_valid_outputs']}). Counts: `{v['counts']}`", ""]
        L += ["| machine-assigned | trace-weighted | pair-weighted | est. pairs / eligible |", "|---|---|---|---|"]
        for c, x in v["machine_proportions"].items():
            L.append(f"| {c} | {x['trace_weighted_rate']:.3f} | {x['pair_weighted_rate']:.3f} | "
                     f"{x['estimated_pairs_in_traces']:.1f} / {x['eligible_pairs_in_traces']} |")
        L += ["", f"Environment (all valid pairs): `{v['environment_all_pairs']}`; A/B candidates: "
                  f"`{v['environment_A_B_candidates']}`. Duplicate/erroneous flagged: {v['duplicate_or_erroneous_flagged']}.", ""]
        if v["evidence_table"]:
            L += ["| pair | class | unc. | env | launch | A | B | availability | dependency | state |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
            for t in v["evidence_table"]:
                cell = lambda s: _clip(s, 220).replace("|", "/").replace("\n", " ")  # noqa: E731
                L.append(f"| {t['pair_id']} | {t['class']} | {t['uncertainty']} | {t['env_concurrency_support']} | "
                         f"{t['launch_event']} | {cell(t['A'])} | {cell(t['B'])} | {cell(t['availability_evidence'])} | "
                         f"{cell(t['dependency_evidence'])} | {cell(t['state_interactions'])} |")
            L.append("")
    L += ["## Limitations", ""] + [f"- {x}" for x in rep["limitations"]]
    return "\n".join(L) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--labels", required=True)
    args = ap.parse_args(argv)
    rep = build(load_machine_labels(Path(args.labels)))
    rep["labels_file"] = args.labels
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "main_machine_audit.json").write_text(json.dumps(rep, indent=2, ensure_ascii=False))
    (OUT / "main_machine_audit.md").write_text(to_md(rep))
    print(to_md(rep)[:6000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
