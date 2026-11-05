"""Original vs expansion-1 vs combined coding audit (revised machine labels; unvalidated).

  python -m pilot.audit_expansion_report --new external/audit/machine_labels/expansion1_revised/<run>/labels_NOT_HUMAN.csv

Reads (never writes) the original revised labels and manifest. Writes reports/coding_expansion1/report.json and
candidates.json (reports/ is gitignored). Classes: OPPORTUNITY_A, OPPORTUNITY_B, NOT_OPPORTUNITY, UNCERTAIN, and
INVALID_OUTPUT (judge output failed the frozen validator). UNCERTAIN and INVALID stay in every denominator.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import _clip, load_norm, pairs_for, read_csv

ORIG_LABELS = PROJECT_ROOT / "external/audit/machine_labels/main_revised/20261102-140036_claude-opus-5-5/labels_NOT_HUMAN.csv"
ORIG_MAN = PROJECT_ROOT / "config/audit/annotation_sample_manifest.json"
NEW_MAN = PROJECT_ROOT / "config/audit/manifest_expansion1.json"
NEW_NORM = PROJECT_ROOT / "external/audit/expansion1/normalized"
OUT = PROJECT_ROOT / "reports/coding_expansion1"
CLASSES = ["OPPORTUNITY_A", "OPPORTUNITY_B", "NOT_OPPORTUNITY", "UNCERTAIN", "INVALID_OUTPUT"]
B, SEED = 10000, 20261104


def final(r: dict) -> str:
    return r["classification"] if r["output_status"] == "valid" else "INVALID_OUTPUT"


def traces_of(sample: str) -> list[dict]:
    if sample == "original":
        m = json.loads(ORIG_MAN.read_text())
        return [t for t in m["workloads"]["coding"]["traces"] if t["stage"] == "main"]
    m = json.loads(NEW_MAN.read_text())
    return [t for t in m["traces"] if t["stage"] == "evaluated"]


def per_trace(rows: list[dict], traces: list[dict]) -> list[dict]:
    by = {}
    for r in rows:
        by.setdefault(r["trace_id"], []).append(final(r))
    out = []
    for t in traces:
        labs = by.get(t["trace_id"], [])
        assert len(labs) == t["k_sampled"], (t["trace_id"], len(labs), t["k_sampled"])
        out.append({"trace_id": t["trace_id"], "n_eligible": t["n_eligible_pairs"], "k": t["k_sampled"],
                    **{c: sum(x == c for x in labs) for c in CLASSES}})
    return out


def rates(pt: list[dict], c: str) -> dict:
    n = sum(t["n_eligible"] for t in pt)
    k = sum(t["k"] for t in pt)
    return {"sampled_pairs": sum(t[c] for t in pt), "denominator_pairs": k,
            "unweighted_share_of_sampled_pairs": sum(t[c] for t in pt) / k,
            "trace_weighted": sum(t[c] / t["k"] for t in pt) / len(pt),
            "pair_weighted": sum(t["n_eligible"] * t[c] / t["k"] for t in pt) / n,
            "traces_with_any": sum(t[c] > 0 for t in pt), "n_traces": len(pt)}


def cluster_ci(pt: list[dict], c: str, rng: random.Random) -> dict:
    """Percentile 95% CI by resampling traces (clusters) with replacement; pairs stay inside their trace."""
    tw, pw = [], []
    for _ in range(B):
        s = [rng.choice(pt) for _ in pt]
        tw.append(sum(t[c] / t["k"] for t in s) / len(s))
        pw.append(sum(t["n_eligible"] * t[c] / t["k"] for t in s) / sum(t["n_eligible"] for t in s))
    q = lambda v: [sorted(v)[int(0.025 * B)], sorted(v)[int(0.975 * B) - 1]]  # noqa: E731
    return {"trace_weighted_95ci": q(tw), "pair_weighted_95ci": q(pw)}


def summarize(name: str, rows: list[dict], traces: list[dict]) -> dict:
    pt = per_trace(rows, traces)
    rng = random.Random(f"{SEED}|{name}")
    cls = {c: {**rates(pt, c), **cluster_ci(pt, c, rng)} for c in CLASSES}
    valid = [r for r in rows if r["output_status"] == "valid"]
    return {"n_traces": len(pt), "n_pairs": len(rows), "n_valid": len(valid),
            "counts": {c: cls[c]["sampled_pairs"] for c in CLASSES}, "classes": cls,
            "per_trace": pt,
            "field_counts_valid": {f: dict(Counter(r[f] for r in valid)) for f in (
                "structural_independence", "information_dependency", "args_prereqs_available_at_launch",
                "task_creates_opportunity", "env_concurrency_support", "uncertainty")}}


def pre_a_check(r: dict) -> dict:
    """Supplementary (not a label). Citing B's own event (B's arguments) is expected; any other availability
    citation after A's issue (e.g. A's result) is flagged as possible post-A information."""
    import re
    cited = [int(x) for x in re.findall(r"\[(\d+)\]", r.get("availability_evidence", ""))]
    a, b = int(r["_a_event"]), int(r["_b_event"])
    post = sorted({x for x in cited if a < x and x != b})
    return {"cited": cited, "post_A_cited_excluding_B_event": post, "flag_post_A_information": bool(post),
            "cites_A_result": r.get("_a_result") in cited}


def candidates(rows: list[dict]) -> list[dict]:
    traces = {p.stem: json.loads(p.read_text()) for p in NEW_NORM.glob("*.json")}
    out = []
    for r in rows:
        if final(r) not in ("OPPORTUNITY_A", "OPPORTUNITY_B"):
            continue
        n = traces[r["trace_id"]]
        pr = {p["pair_id"]: p for p in pairs_for(n)}[r["pair_id"]]
        calls = {c["call_id"]: c for c in n["tool_calls"]}
        a, b = calls[pr["call_a_id"]], calls[pr["call_b_id"]]
        r["_a_event"], r["_b_event"], r["_a_result"] = a["issued_event"], b["issued_event"], a["result_event"]
        out.append({"pair_id": r["pair_id"], "class": final(r), "uncertainty": r["uncertainty"],
                    "instance_id": n["source"]["instance_id"], "repo": n["source"]["repo"],
                    "trajectory_id": n["source"]["trajectory_id"], "row_offset": n["source"]["row_offset"],
                    "A": {"event": a["issued_event"], "tool": a["tool_name"], "arguments": a["arguments"]},
                    "B": {"event": b["issued_event"], "tool": b["tool_name"], "arguments": b["arguments"]},
                    "same_response": pr["same_response"], "launch_event_assessed": r["launch_event_assessed"],
                    "availability": r["args_prereqs_available_at_launch"],
                    "information_dependency": r["information_dependency"], "state_dependency": r["state_dependency"],
                    "task_creates_opportunity": r["task_creates_opportunity"],
                    "env_concurrency_support": r["env_concurrency_support"],
                    "availability_evidence": r["availability_evidence"],
                    "information_dependency_evidence": r["information_dependency_evidence"],
                    "state_interactions": r["state_interactions"], "justification_evidence": r["justification_evidence"],
                    "missing_context": r["missing_context"], "rationale": r["rationale"],
                    "supplementary_pre_A_citation_check": pre_a_check(r),
                    "original_timing": "unavailable (source records no timestamps or durations)"})
    return out


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--new", required=True)
    a = ap.parse_args(argv)
    orig = [r for r in read_csv(ORIG_LABELS) if r["workload"] == "coding"]
    new = read_csv(PROJECT_ROOT / a.new)
    assert all(r["label_source"].startswith("llm:") for r in orig + new)
    assert not {r["trace_id"] for r in orig} & {r["trace_id"] for r in new}
    to, tn = traces_of("original"), traces_of("new")
    rep = {"status": "machine-generated, unvalidated (Claude Opus 5.5 revised judge); not human labels",
           "new_labels": a.new, "bootstrap": {"resamples": B, "seed": SEED, "unit": "trace"},
           "original": summarize("original", orig, to), "new": summarize("new", new, tn),
           "combined": summarize("combined", orig + new, to + tn)}
    # original A candidates get the same supplementary check, for comparability
    trs = {t["trace_id"]: t for t in load_norm("coding")}
    orig_checks = {}
    for r in orig:
        if final(r) == "OPPORTUNITY_A":
            n = trs[r["trace_id"]]
            pr = {p["pair_id"]: p for p in pairs_for(n)}[r["pair_id"]]
            cs = {c["call_id"]: c for c in n["tool_calls"]}
            r["_a_event"], r["_b_event"], r["_a_result"] = pr["call_a_event"], pr["call_b_event"], cs[pr["call_a_id"]]["result_event"]
            orig_checks[r["pair_id"]] = pre_a_check(r)
    rep["supplementary_pre_A_citation_check_original_A"] = orig_checks
    cands = candidates(new)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.json").write_text(json.dumps(rep, indent=1))
    (OUT / "candidates.json").write_text(json.dumps(cands, indent=1, ensure_ascii=False))
    for k in ("original", "new", "combined"):
        s = rep[k]
        print(k, s["n_traces"], s["n_pairs"], s["counts"],
              {c: (round(s["classes"][c]["trace_weighted"], 3), [round(x, 3) for x in s["classes"][c]["trace_weighted_95ci"]])
               for c in ("OPPORTUNITY_A", "UNCERTAIN")})
    print("new candidates:", [(c["pair_id"], c["class"]) for c in cands])
    return 0


if __name__ == "__main__":
    sys.exit(main())
