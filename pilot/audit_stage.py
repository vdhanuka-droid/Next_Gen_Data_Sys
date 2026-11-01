"""Human annotation stage for the opportunity audit (sampled pairs, two independent raters).

  python -m pilot.audit_stage sample                 # -> config/audit/annotation_sample_manifest.json (once)
  python -m pilot.audit_stage packages               # rater packages, blank sheets, adjudication-only suggestions
  python -m pilot.audit_stage validate  --stage calibration|main
  python -m pilot.audit_stage agreement --stage calibration|main     # before any adjudication
  python -m pilot.audit_stage consensus --stage calibration|main     # template; humans save consensus.csv
  python -m pilot.audit_stage check-consensus --stage main
  python -m pilot.audit_stage estimate  --stage main                 # only from adjudicated human labels

Procedure: config/audit/annotation_sampling.json. Rubric: docs/rubric/audit_rubric_v0.2.md
(draft, calibration) then audit_rubric_v1.0.md (Status: FROZEN, required for the main stage).

Sheets (IDs and call arguments only) live in annotations/audit/stage/<stage>/. Pair cards
(arguments, results, intervening messages; research content decrypted) live in
external/audit/annotation_packages/ (gitignored, never publish). Automated suggestions are
written only to external/audit/annotation_packages/ADJUDICATION_ONLY/ and never into a
rater's directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import EXT, _clip, load_norm, pairs_for, read_csv, suggest, write_csv

SAMPLING = PROJECT_ROOT / "config" / "audit" / "annotation_sampling.json"
MANIFEST = PROJECT_ROOT / "config" / "audit" / "annotation_sample_manifest.json"
STAGE_DIR = PROJECT_ROOT / "annotations" / "audit" / "stage"
PKG = EXT / "annotation_packages"
RUBRIC_DIR = PROJECT_ROOT / "docs" / "rubric"
STAGE_RUBRIC = {"calibration": "audit-v0.2", "main": "audit-v1.0"}
WORKLOADS = ("coding", "research")

ENV_NOTES = {
    "coding": ("OpenHands v0.54.0 CodeActAgent, native tool calling. execute_bash: 'One command at a time' in one "
               "persistent shell. Several tool_calls per assistant message are possible; concurrent execution "
               "by this scaffold is unverified. str_replace_editor view is read-only."),
    "research": ("BrowseComp-Plus openai_client.py: parallel_tool_calls not disabled (several calls per response "
                 "allowed by the API); the client executes them sequentially (batch-only). search and "
                 "get_document are read-only. Response boundaries are INFERRED, not recorded."),
}

SHEET_STRUCT = ["stage", "pair_id", "workload", "trace_id", "call_a_id", "call_b_id", "call_a_event",
                "call_b_event", "call_a_tool", "call_b_tool", "proposed_launch_event", "batching_evidence",
                "card_file"]
RATER_COLS = [
    "rater_id", "rubric_version", "label_source",
    "launch_event_assessed", "args_prereqs_available_at_launch", "availability_evidence",
    "information_dependency", "state_dependency", "dependency_evidence",
    "calls_justified", "calls_required", "duplicate_or_erroneous",
    "conditional_necessity",
    "env_permission", "env_concurrency_support", "env_evidence",
    "already_batched_assessment",
    "uncertainty", "classification", "rationale", "notes",
]
ENUMS = {
    "label_source": {"human"},
    "args_prereqs_available_at_launch": {"Y", "N", "UNCERTAIN"},
    "information_dependency": {"Y", "N", "UNCERTAIN"},
    "state_dependency": {"Y", "N", "UNCERTAIN"},
    "calls_justified": {"Y", "N", "UNCERTAIN"},
    "calls_required": {"Y", "N", "UNCERTAIN"},
    "duplicate_or_erroneous": {"NONE", "A", "B", "BOTH", "UNCERTAIN"},
    "conditional_necessity": {"Y", "N", "UNCERTAIN"},
    "env_permission": {"PERMITTED", "PROHIBITED", "UNCERTAIN"},
    "env_concurrency_support": {"SUPPORTED", "BATCH_ONLY", "BLOCKED", "UNCERTAIN"},
    "already_batched_assessment": {"Y", "N", "NOT_VERIFIABLE", "UNCERTAIN"},
    "uncertainty": {"LOW", "MEDIUM", "HIGH"},
    "classification": {"OPPORTUNITY_A", "OPPORTUNITY_B", "NOT_OPPORTUNITY", "UNCERTAIN"},
}
AGREEMENT_FIELDS = ["classification", "args_prereqs_available_at_launch", "information_dependency",
                    "state_dependency", "calls_justified", "calls_required", "duplicate_or_erroneous",
                    "conditional_necessity", "env_permission", "env_concurrency_support", "uncertainty"]
CONSENSUS_COLS = ["stage", "pair_id", "workload", "trace_id", "agree_classification",
                  "A_classification", "B_classification", "A_rationale", "B_rationale",
                  "final_classification", "final_args_prereqs_available_at_launch",
                  "final_information_dependency", "final_state_dependency", "final_calls_justified",
                  "final_calls_required", "final_duplicate_or_erroneous", "final_conditional_necessity",
                  "final_env_permission", "final_env_concurrency_support", "adjudicators", "adjudication_note"]


def derive(seed: int, *parts: str) -> int:
    return int(hashlib.sha256("|".join([str(seed), *parts]).encode()).hexdigest()[:16], 16)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------ sampling

def build_manifest(traces_by_w: dict[str, list[dict]], cfg: dict) -> dict:
    seed, k = cfg["seed"], cfg["pairs_per_trace"]
    out = {"schema": "pilot.audit_annotation_manifest.v1", "sampling_config_sha256": None, "workloads": {}}
    for w, traces in traces_by_w.items():
        ids = [t["trace_id"] for t in traces]
        cal = random.Random(derive(seed, w, "calibration")).sample(ids, cfg["calibration_traces_per_workload"])
        rows = []
        for t in traces:
            pairs = pairs_for(t)
            n = len(pairs)
            kt = min(k, n)
            idx = random.Random(derive(seed, t["trace_id"], "pairs")).sample(range(n), kt)
            rows.append({
                "trace_id": t["trace_id"], "stage": "calibration" if t["trace_id"] in cal else "main",
                "n_eligible_pairs": n, "k_sampled": kt, "inclusion_probability": kt / n if n else None,
                "short_trace_all_pairs_included": n < k,
                "sampled_pair_indices_draw_order": idx,
                "sampled_pairs": [{"pair_id": pairs[i]["pair_id"], "pair_index": i,
                                   "call_a_id": pairs[i]["call_a_id"], "call_b_id": pairs[i]["call_b_id"]}
                                  for i in sorted(idx)],
            })
        out["workloads"][w] = {"calibration_traces": cal, "traces": rows,
                               "n_pairs_calibration": sum(r["k_sampled"] for r in rows if r["stage"] == "calibration"),
                               "n_pairs_main": sum(r["k_sampled"] for r in rows if r["stage"] == "main")}
    return out


def cmd_sample(args) -> int:
    if MANIFEST.exists() and not args.dry_run:
        raise SystemExit(f"{MANIFEST} exists; the sample is fixed. Delete it only if no labeling has started.")
    cfg = json.loads(SAMPLING.read_text())
    m = build_manifest({w: load_norm(w) for w in WORKLOADS}, cfg)
    m["sampling_config_sha256"] = _sha(SAMPLING)
    m["selection_rules_sha256"] = _sha(PROJECT_ROOT / "config" / "audit" / "selection_rules.json")
    if not args.dry_run:
        MANIFEST.write_text(json.dumps(m, indent=2))
    print(json.dumps({w: {"calibration_traces": v["calibration_traces"], "calibration_pairs": v["n_pairs_calibration"],
                          "main_pairs": v["n_pairs_main"]} for w, v in m["workloads"].items()}, indent=2))
    return 0


# ------------------------------------------------------------------ packages

def _state_note(c: dict) -> str:
    if c["tool_kind"] == "write":
        return f"WRITE {c['tool_name']} {c['arguments'].get('command')} {c['arguments'].get('path', '')}"
    if c["tool_name"] == "execute_bash":
        return f"POSSIBLE STATE CHANGE (bash): {_clip(c['arguments'].get('command', ''), 300)}"
    if c["tool_name"] == "task_tracker":
        return "agent-internal task list update"
    return ""


def pair_card(n: dict, row: dict, stage: str) -> str:
    calls = {c["call_id"]: c for c in n["tool_calls"]}
    a, b = calls[row["call_a_id"]], calls[row["call_b_id"]]
    ctx = f"external/audit/{n['workload']}/context/{n['trace_id']}.md"
    L = [f"# {row['pair_id']}  ({stage}, {n['workload']})", "",
         f"- trace: `{n['trace_id']}`; source: `{json.dumps(n['source'])}`",
         f"- call A: `{a['call_id']}` (event [{a['issued_event']}], response {a['response_index']})",
         f"- call B: `{b['call_id']}` (event [{b['issued_event']}], response {b['response_index']})",
         f"- full preceding context: `{ctx}` (events [0]..[{b['issued_event']}])",
         f"- batching: same_response={row['same_response']}; {a['batch_evidence']}",
         f"- environment notes: {ENV_NOTES[n['workload']]}", "",
         "## Proposed launch point (assess it; do not take it as given)", "",
         f"Event [{a['issued_event']}]: the model response that issued call A. Question: could call B, with its "
         "actual arguments, have been issued at this point (or earlier: give the event index)?", "",
         "## Task context (truncated; see the context file)", "", "```", _clip(n["task"]["context_text"], 3000), "```", "",
         f"## Call A `{a['tool_name']}` (kind: {a['tool_kind']})", "", "Arguments:", "```json",
         _clip(json.dumps(a["arguments"], indent=1, ensure_ascii=False), 6000), "```", "Result:", "```",
         _clip(a["output"] or "(none)", 6000), "```", "",
         "## Between A's issue and B's issue", ""]
    between = [e for e in n["events"] if a["issued_event"] < e["idx"] < b["issued_event"]]
    state = [s for s in [_state_note(a)] if s]
    for e in between:
        if e["role"] == "tool" and e.get("call_id") == a["call_id"]:
            continue  # A's result shown above
        if e.get("call_ids"):
            for cid in e["call_ids"]:
                c = calls[cid]
                L += [f"- [{e['idx']}] call `{cid}` {c['tool_name']} ({c['tool_kind']}): "
                      f"`{_clip(json.dumps(c['arguments'], ensure_ascii=False), 600)}`"]
                if _state_note(c):
                    state.append(_state_note(c))
            if e.get("text"):
                L += [f"  - message text: {_clip(e['text'], 1500)}"]
        elif e["role"] == "tool":
            L += [f"- [{e['idx']}] result of `{e.get('call_id')}`:", "  ```", "  " + _clip(e.get("text", ""), 2000), "  ```"]
        else:
            L += [f"- [{e['idx']}] {e['role']}: {_clip(e.get('text', ''), 2500) or '(empty: no text recorded)'}"]
    if not between:
        L.append("- (nothing: B was issued in the same response as A)")
    elif all(e["role"] == "tool" and e.get("call_id") == a["call_id"] for e in between):
        L.append(f"- only A's result (event [{a['result_event']}], shown above); no other messages")
    L += ["", "## State changes at or after A, before B", ""]
    L += [f"- {s}" for s in state] or ["- none recorded (no write tools; no bash)" if n["workload"] == "coding"
                                       else "- none: search/get_document are read-only"]
    L += ["", f"## Call B `{b['tool_name']}` (kind: {b['tool_kind']})", "", "Arguments:", "```json",
          _clip(json.dumps(b["arguments"], indent=1, ensure_ascii=False), 6000), "```",
          "Result (shown for completeness; availability is judged at the launch point, before this result existed):",
          "```", _clip(b["output"] or "(none)", 4000), "```"]
    return "\n".join(L)


RATER_README = """# Rater package ({rater}) — opportunity audit

Do this alone. Do not look at the other rater's sheet, at any file named *NOT_HUMAN*, or at
external/audit/annotation_packages/ADJUDICATION_ONLY/ until adjudication.

Rubric: docs/rubric/audit_rubric_v0.2.md (calibration). The main stage uses
docs/rubric/audit_rubric_v1.0.md after it is frozen.

1. Calibration: fill annotations/audit/stage/calibration/rater_{rater}.csv (20 pairs).
   For each row open the pair card listed in `card_file`
   (external/audit/annotation_packages/cards/<pair_id>.md) and, where needed, the full context file.
   Fill every rater column. rater_id = your initials (different from the other rater);
   rubric_version = audit-v0.2; label_source = human.
2. Run `python -m pilot.audit_stage validate --stage calibration` until it reports 0 problems.
3. Wait for agreement, the calibration discussion and the frozen rubric v1.0.
4. Main: fill annotations/audit/stage/main/rater_{rater}.csv (80 pairs) independently, with rubric_version = audit-v1.0.
"""


def cmd_packages(args) -> int:
    m = json.loads(MANIFEST.read_text())
    if m["sampling_config_sha256"] != _sha(SAMPLING):
        raise SystemExit("annotation_sampling.json changed after the manifest was drawn")
    traces = {t["trace_id"]: t for w in WORKLOADS for t in load_norm(w)}
    for stage in ("calibration", "main"):
        for r in ("A", "B"):
            p = STAGE_DIR / stage / f"rater_{r}.csv"
            if p.exists() and any(x.get("classification") for x in read_csv(p)):
                raise SystemExit(f"{p} already contains labels; refusing to overwrite")
    sheets: dict[str, list[dict]] = defaultdict(list)
    sugg: dict[str, list[dict]] = defaultdict(list)
    (PKG / "cards").mkdir(parents=True, exist_ok=True)
    for w in WORKLOADS:
        for tr in m["workloads"][w]["traces"]:
            n = traces[tr["trace_id"]]
            prs = {p["pair_id"]: p for p in pairs_for(n)}
            for sp in tr["sampled_pairs"]:
                row = prs[sp["pair_id"]]
                assert (row["call_a_id"], row["call_b_id"]) == (sp["call_a_id"], sp["call_b_id"]), "pair drift"
                card = PKG / "cards" / f"{row['pair_id']}.md"
                card.write_text(pair_card(n, row, tr["stage"]))
                calls = {c["call_id"]: c for c in n["tool_calls"]}
                sheets[tr["stage"]].append({
                    "stage": tr["stage"], "pair_id": row["pair_id"], "workload": w, "trace_id": n["trace_id"],
                    "call_a_id": row["call_a_id"], "call_b_id": row["call_b_id"],
                    "call_a_event": row["call_a_event"], "call_b_event": row["call_b_event"],
                    "call_a_tool": row["call_a_tool"], "call_b_tool": row["call_b_tool"],
                    "proposed_launch_event": calls[row["call_a_id"]]["issued_event"],
                    "batching_evidence": ("recorded" if w == "coding" else "INFERRED (not verified)")
                                         + f"; same_response={row['same_response']}",
                    "card_file": f"external/audit/annotation_packages/cards/{row['pair_id']}.md",
                })
                sugg[tr["stage"]].append({**suggest(n, row), "stage": tr["stage"]})
    for stage, rows in sheets.items():
        for r in ("A", "B"):
            write_csv(STAGE_DIR / stage / f"rater_{r}.csv", rows, SHEET_STRUCT + RATER_COLS)
        write_csv(PKG / "ADJUDICATION_ONLY" / f"{stage}_suggestions_auto_NOT_HUMAN.csv", sugg[stage],
                  ["stage", "pair_id", "source", "suggested", "evidence", "caveat"])
    for r in ("A", "B"):
        d = PKG / f"rater_{r}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "README.md").write_text(RATER_README.format(rater=r))
    print(json.dumps({s: {"pairs": len(v), "by_workload": dict(Counter(x["workload"] for x in v))}
                      for s, v in sheets.items()}, indent=2))
    return 0


# ------------------------------------------------------------------ validation and agreement

def rubric_ok(stage: str) -> Optional[str]:
    if stage == "main":
        p = RUBRIC_DIR / "audit_rubric_v1.0.md"
        if not p.exists() or "Status: FROZEN" not in p.read_text():
            return "main stage requires docs/rubric/audit_rubric_v1.0.md with 'Status: FROZEN'"
    return None


def class_rule_errors(pid: str, c: str, f: dict, prefix: str = "") -> list[str]:
    """Opportunity definitions (rubric §4); `f` maps field names (with optional prefix) to values."""
    g = lambda k: (f.get(prefix + k) or "").strip()  # noqa: E731
    errs = []
    deciding = [g(k) for k in ("args_prereqs_available_at_launch", "information_dependency",
                               "state_dependency", "conditional_necessity", "duplicate_or_erroneous")]
    base = (g("args_prereqs_available_at_launch"), g("information_dependency"), g("state_dependency"),
            g("duplicate_or_erroneous"))
    if c in ("OPPORTUNITY_A", "OPPORTUNITY_B") and "UNCERTAIN" in deciding:
        errs.append(f"{pid}: a deciding field is UNCERTAIN, so classification must be UNCERTAIN")
    if c == "OPPORTUNITY_A" and (base != ("Y", "N", "N", "NONE") or g("calls_justified") != "Y"
                                 or g("calls_required") != "Y" or g("conditional_necessity") != "N"):
        errs.append(f"{pid}: OPPORTUNITY_A requires available=Y, information/state dependency=N, justified=Y, "
                    "required=Y, conditional=N, duplicate_or_erroneous=NONE")
    if c == "OPPORTUNITY_B" and (base != ("Y", "N", "N", "NONE") or g("conditional_necessity") != "Y"):
        errs.append(f"{pid}: OPPORTUNITY_B requires available=Y (actual arguments and prerequisites), "
                    "information/state dependency=N, conditional=Y, duplicate_or_erroneous=NONE")
    return errs


def validate_rows(rows: list[dict], stage: str) -> list[str]:
    errs = []
    for r in rows:
        pid = r["pair_id"]
        if not r.get("classification"):
            errs.append(f"{pid}: unlabeled")
            continue
        for k, allowed in ENUMS.items():
            v = (r.get(k) or "").strip()
            if v not in allowed:
                errs.append(f"{pid}: {k}={v!r} not in {sorted(allowed)}")
        if r.get("rubric_version") != STAGE_RUBRIC[stage]:
            errs.append(f"{pid}: rubric_version {r.get('rubric_version')!r} != {STAGE_RUBRIC[stage]}")
        for k in ("rater_id", "rationale"):
            if not (r.get(k) or "").strip():
                errs.append(f"{pid}: {k} empty")
        errs += class_rule_errors(pid, r["classification"], r)
        if r["classification"] in ("OPPORTUNITY_A", "OPPORTUNITY_B"):
            try:
                if int(r["launch_event_assessed"]) > int(r["call_a_event"]):
                    errs.append(f"{pid}: launch_event_assessed after call A")
            except (ValueError, TypeError):
                errs.append(f"{pid}: {r['classification']} requires an integer launch_event_assessed")
        if r.get("workload") == "research" and r.get("already_batched_assessment") in ("Y", "N"):
            errs.append(f"{pid}: research batching is inferred; use NOT_VERIFIABLE or UNCERTAIN")
    return errs


def _sheets(stage: str) -> tuple[list[dict], list[dict]]:
    return tuple(read_csv(STAGE_DIR / stage / f"rater_{r}.csv") for r in "AB")


def cmd_validate(args) -> int:
    problem = rubric_ok(args.stage)
    if problem:
        print(problem)
    a, b = _sheets(args.stage)
    errs = {"A": validate_rows(a, args.stage), "B": validate_rows(b, args.stage)}
    ida, idb = {r["rater_id"] for r in a if r.get("rater_id")}, {r["rater_id"] for r in b if r.get("rater_id")}
    if ida & idb:
        errs["A"].append(f"rater_id shared between A and B: {sorted(ida & idb)}")
    if [r["pair_id"] for r in a] != [r["pair_id"] for r in b]:
        errs["A"].append("rater sheets list different pairs")
    for k, v in errs.items():
        print(f"rater_{k}: {len(v)} problem(s)")
        for e in v[:25]:
            print("  ", e)
    return 1 if problem or errs["A"] or errs["B"] else 0


def cohen_kappa(x: list[str], y: list[str]) -> Optional[float]:
    n = len(x)
    if n == 0:
        return None
    po = sum(a == b for a, b in zip(x, y)) / n
    cats = set(x) | set(y)
    pe = sum((x.count(c) / n) * (y.count(c) / n) for c in cats)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def cmd_agreement(args) -> int:
    if cmd_validate(args) != 0:
        raise SystemExit("both sheets must validate before agreement is computed")
    a, b = _sheets(args.stage)
    res = {"stage": args.stage, "computed_before_adjudication": True, "by_workload": {}}
    for w in (*WORKLOADS, "all"):
        ra = [r for r in a if w == "all" or r["workload"] == w]
        rb = [r for r in b if w == "all" or r["workload"] == w]
        res["by_workload"][w] = {
            "n_pairs": len(ra),
            "fields": {f: {"percent_agreement": sum(x[f] == y[f] for x, y in zip(ra, rb)) / len(ra) if ra else None,
                           "cohen_kappa": cohen_kappa([x[f] for x in ra], [y[f] for y in rb])}
                       for f in AGREEMENT_FIELDS}}
    out = STAGE_DIR / args.stage / "agreement.json"
    out.write_text(json.dumps(res, indent=2))
    print(json.dumps({w: v["fields"]["classification"] for w, v in res["by_workload"].items()}, indent=2))
    print(f"wrote {out}")
    return 0


def cmd_consensus(args) -> int:
    ag = STAGE_DIR / args.stage / "agreement.json"
    if not ag.exists():
        raise SystemExit("run agreement first: agreement is computed before adjudication")
    a, b = _sheets(args.stage)
    rows = [{"stage": args.stage, "pair_id": x["pair_id"], "workload": x["workload"], "trace_id": x["trace_id"],
             "agree_classification": "Y" if x["classification"] == y["classification"] else "N",
             "A_classification": x["classification"], "B_classification": y["classification"],
             "A_rationale": x["rationale"], "B_rationale": y["rationale"]} for x, y in zip(a, b)]
    out = STAGE_DIR / args.stage / "consensus_template.csv"
    write_csv(out, rows, CONSENSUS_COLS)
    print(f"wrote {out}; adjudicate and save as consensus.csv (all final_* and adjudicators filled)")
    return 0


FINAL_ENUM = {"final_classification": "classification",
              "final_args_prereqs_available_at_launch": "args_prereqs_available_at_launch",
              "final_information_dependency": "information_dependency",
              "final_state_dependency": "state_dependency", "final_calls_justified": "calls_justified",
              "final_calls_required": "calls_required", "final_duplicate_or_erroneous": "duplicate_or_erroneous",
              "final_conditional_necessity": "conditional_necessity", "final_env_permission": "env_permission",
              "final_env_concurrency_support": "env_concurrency_support"}


def check_consensus_rows(rows: list[dict]) -> list[str]:
    errs = []
    for r in rows:
        for k, e in FINAL_ENUM.items():
            if (r.get(k) or "") not in ENUMS[e]:
                errs.append(f"{r['pair_id']}: {k}={r.get(k)!r}")
        if not (r.get("adjudicators") or "").strip():
            errs.append(f"{r['pair_id']}: adjudicators empty")
        errs += class_rule_errors(r["pair_id"], r.get("final_classification", ""), r, prefix="final_")
    return errs


def cmd_check_consensus(args) -> int:
    p = STAGE_DIR / args.stage / "consensus.csv"
    if not p.exists():
        print(f"{p} missing")
        return 1
    errs = check_consensus_rows(read_csv(p))
    print(f"{len(errs)} problem(s)")
    for e in errs[:25]:
        print("  ", e)
    return 1 if errs else 0


def weighted_rates(rows: list[dict], manifest_traces: list[dict], cls: str) -> dict:
    """Trace-weighted and pair-weighted (Horvitz-Thompson) rates of `cls` among eligible pairs."""
    by_t = defaultdict(list)
    for r in rows:
        by_t[r["trace_id"]].append(r["final_classification"])
    per_trace = []
    for t in manifest_traces:
        labs = by_t.get(t["trace_id"], [])
        if len(labs) != t["k_sampled"]:
            raise ValueError(f"{t['trace_id']}: {len(labs)} labels for {t['k_sampled']} sampled pairs")
        p = sum(x == cls for x in labs) / t["k_sampled"]
        per_trace.append({"trace_id": t["trace_id"], "n_eligible": t["n_eligible_pairs"], "k": t["k_sampled"],
                          "sampled_count": sum(x == cls for x in labs), "p_hat": p,
                          "uncertain_in_sample": sum(x == "UNCERTAIN" for x in labs)})
    n_tot = sum(t["n_eligible"] for t in per_trace)
    return {
        "class": cls, "n_traces": len(per_trace),
        "trace_weighted_rate": sum(t["p_hat"] for t in per_trace) / len(per_trace) if per_trace else None,
        "pair_weighted_rate": sum(t["n_eligible"] * t["p_hat"] for t in per_trace) / n_tot if n_tot else None,
        "estimated_pairs_in_traces": sum(t["n_eligible"] * t["p_hat"] for t in per_trace),
        "eligible_pairs_in_traces": n_tot,
        "per_trace": per_trace,
        "note": "UNCERTAIN labels stay in the denominator; their share is reported per trace. No CI: 8 traces x 5 pairs.",
    }


def cmd_estimate(args) -> int:
    if args.stage != "main":
        raise SystemExit("estimates use main-stage labels under the frozen rubric only")
    problem = rubric_ok("main")
    if problem:
        raise SystemExit(problem)
    p = STAGE_DIR / "main" / "consensus.csv"
    if not p.exists():
        raise SystemExit("no consensus.csv: no human labels, so no opportunity estimates")
    rows = read_csv(p)
    errs = check_consensus_rows(rows)
    if errs:
        raise SystemExit(f"consensus.csv has {len(errs)} problem(s); run check-consensus")
    m = json.loads(MANIFEST.read_text())
    out = {"stage": "main", "source": str(p), "workloads": {}}
    for w in WORKLOADS:
        tr = [t for t in m["workloads"][w]["traces"] if t["stage"] == "main"]
        wr = [r for r in rows if r["workload"] == w]
        out["workloads"][w] = {
            "sampled_label_counts_descriptive": dict(Counter(r["final_classification"] for r in wr)),
            "OPPORTUNITY_A": weighted_rates(wr, tr, "OPPORTUNITY_A"),
            "OPPORTUNITY_B": weighted_rates(wr, tr, "OPPORTUNITY_B"),
            "not_reported": "unweighted sampled proportion (not a corpus pair rate)",
            "timing": "none in source: no latency or savings",
        }
    dest = PROJECT_ROOT / "reports" / "audit_main_estimates.json"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(json.dumps(out, indent=2))
    print(json.dumps({w: {c: {k: v[c][k] for k in ("trace_weighted_rate", "pair_weighted_rate")}
                          for c in ("OPPORTUNITY_A", "OPPORTUNITY_B")} for w, v in out["workloads"].items()}, indent=2))
    print(f"wrote {dest}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["sample", "packages", "validate", "agreement", "consensus",
                                    "check-consensus", "estimate"])
    ap.add_argument("--stage", choices=["calibration", "main"])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd not in ("sample", "packages") and not args.stage:
        ap.error("--stage is required")
    return {"sample": cmd_sample, "packages": cmd_packages, "validate": cmd_validate, "agreement": cmd_agreement,
            "consensus": cmd_consensus, "check-consensus": cmd_check_consensus,
            "estimate": cmd_estimate}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
