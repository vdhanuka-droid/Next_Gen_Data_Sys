"""Annotation workflow: per-rater sheets, trace context, validation, agreement.

Subcommands (run from the project root):

  generate   --phase {calibration,main} --rubric-version V RUN_DIR [RUN_DIR...]
             Writes annotations/<phase>/{rater_A.csv, rater_B.csv, context/*.md,
             suggestions_auto_NOT_HUMAN.csv, phase_manifest.json}.
  validate   --phase P      Check both rater sheets (enums, completeness, rater ids).
  agreement  --phase P      Raw agreement, Cohen's kappa, confusion matrix.
  consensus  --phase P      Write consensus_template.csv (both labels side by side,
                            blank final columns) for the adjudication meeting.

Unit of annotation: each ordered adjacent pair (A, B) of agent-issued tool calls
in one trace, in execution order. Raters label only the rater columns; the
structural columns are generated and must not be edited.
"""

from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Optional

from pilot import PROJECT_ROOT
from pilot.schedule import CLASSIFICATIONS, ENV_SUPPORT

ANNOT_DIR = PROJECT_ROOT / "annotations"
RUBRIC_DIR = PROJECT_ROOT / "docs" / "rubric"
RATERS = ("A", "B")
YNU = ("Y", "N", "UNCERTAIN")
LABEL_SOURCES = ("human",)

STRUCT_COLS = [
    "pair_id", "trace_id", "task_id", "pair_index",
    "call_a_id", "call_a_event", "call_a_tool", "call_a_type", "call_a_args",
    "call_b_id", "call_b_event", "call_b_tool", "call_b_type", "call_b_args",
    "same_model_batch", "eligibility",
    "intervening_user_msgs", "intervening_agent_texts", "a_is_write", "b_is_write",
    "default_launch_event", "context_file",
]
RATER_COLS = [
    "rater_id", "rubric_version", "label_source",
    "launch_event", "args_prereqs_available", "availability_evidence",
    "information_dependency", "conditional_necessity", "reads_writes_state",
    "classification", "rationale", "env_support", "env_evidence",
    "online_identifiable", "notes",
]
REQUIRED_RATER_COLS = [
    "rater_id", "rubric_version", "label_source", "launch_event",
    "args_prereqs_available", "availability_evidence", "information_dependency",
    "conditional_necessity", "classification", "rationale", "env_support",
    "env_evidence", "online_identifiable",
]
ENUMS = {
    "label_source": LABEL_SOURCES,
    "args_prereqs_available": YNU,
    "information_dependency": YNU,
    "conditional_necessity": YNU,
    "classification": CLASSIFICATIONS,
    "env_support": ENV_SUPPORT,
    "online_identifiable": YNU,
}


# ---------------------------------------------------------------- structure

def agent_calls_in_order(norm: dict) -> list[dict]:
    calls = [c for c in norm["tool_calls"] if c["requestor"] == "assistant"]
    return sorted(calls, key=lambda c: (c["issued_event_index"], c["position_in_batch"]))


def eligibility(a: dict, b: dict) -> str:
    """Mechanical eligibility; see rubric section 'Eligibility'."""
    for c in (a, b):
        if c.get("execution_status") == "rejected":
            return "excluded:rejected_call"
        if c.get("result_event_index") is None:
            return "excluded:no_result"
    if a["batch_id"] == b["batch_id"]:
        return "already_batched"
    return "eligible"


def pairs_for_trace(norm: dict) -> list[dict]:
    calls = agent_calls_in_order(norm)
    events = norm["events"]
    short = norm["trace_id"][:8]
    out = []
    for k in range(len(calls) - 1):
        a, b = calls[k], calls[k + 1]
        between = [e for e in events if a["issued_event_index"] < e["event_index"] < b["issued_event_index"]]
        out.append(
            {
                "pair_id": f"{short}-p{k:02d}",
                "trace_id": norm["trace_id"],
                "task_id": norm["task_id"],
                "pair_index": k,
                "call_a_id": a["call_id"],
                "call_a_event": a["issued_event_index"],
                "call_a_tool": a["tool_name"],
                "call_a_type": a["tool_type"],
                "call_a_args": json.dumps(a["arguments"], sort_keys=True),
                "call_b_id": b["call_id"],
                "call_b_event": b["issued_event_index"],
                "call_b_tool": b["tool_name"],
                "call_b_type": b["tool_type"],
                "call_b_args": json.dumps(b["arguments"], sort_keys=True),
                "same_model_batch": "Y" if a["batch_id"] == b["batch_id"] else "N",
                "eligibility": eligibility(a, b),
                "intervening_user_msgs": sum(1 for e in between if e["kind"] == "user_text"),
                "intervening_agent_texts": sum(1 for e in between if e["kind"] == "agent_text"),
                "a_is_write": "Y" if a["tool_type"] == "write" else "N",
                "b_is_write": "Y" if b["tool_type"] == "write" else "N",
                "default_launch_event": a["issued_event_index"],
                "context_file": f"context/{short}.md",
            }
        )
    return out


# ---------------------------------------------------------------- context

def _fmt_s(s: Optional[float]) -> str:
    return "missing" if s is None else f"{s * 1000:.3f} ms"


def render_context(norm: dict) -> str:
    calls = {c["call_id"]: c for c in norm["tool_calls"]}
    task = norm.get("task") or {}
    scen = (task.get("user_scenario") or {}).get("instructions")
    t = norm.get("timing") or {}
    lines = [
        f"# Trace {norm['trace_id']}",
        "",
        f"- task_id: `{norm['task_id']}`  reward: `{norm['reward']}`  termination: `{norm['termination_reason']}`",
        f"- agent: `{norm['run_config']['agent']}`",
        f"- raw trace: `{norm['raw_trace']['file']}` (simulation `{norm['simulation_id']}`)",
    ]
    if t.get("available"):
        lines.append(
            f"- task wall {t['task_wall_s']:.2f} s; agent model {t['agent_model_s']:.2f} s; "
            f"user sim {t['user_sim_model_s']:.2f} s; tool exec {t['tool_exec_s'] * 1000:.2f} ms"
        )
    lines += [
        "",
        "## User scenario (hidden from the agent: do NOT treat as agent-available information)",
        "",
        "```",
        json.dumps(scen, indent=2) if not isinstance(scen, str) else scen,
        "```",
        "",
        "## Agent-visible conversation",
        "",
        "Event indices match the `*_event` and `launch_event` columns. The agent's "
        "system prompt (instructions + airline policy) is visible at every point; it is "
        "stored in the normalized trace under `policy`.",
        "",
    ]
    for e in norm["events"]:
        i, kind = e["event_index"], e["kind"]
        if kind in ("agent_tool_batch", "user_tool_batch"):
            mt = e.get("model_timing") or {}
            lines.append(
                f"### [{i}] {kind} - {len(e['call_ids'])} call(s) in ONE model response "
                f"(model {_fmt_s(mt.get('duration_s'))})"
            )
            for cid in e["call_ids"]:
                c = calls[cid]
                tm = c["timing"]
                lines.append(
                    f"- `{cid}` **{c['tool_name']}** ({c['tool_type']}) "
                    f"args=`{json.dumps(c['arguments'], sort_keys=True)}` -> result at [{c['result_event_index']}], "
                    f"exec {_fmt_s(tm.get('exec_s')) if tm.get('available') else 'missing (' + tm.get('missing_reason', '?') + ')'}"
                )
        elif kind == "tool_result":
            c = calls.get(e["tool_call_id"], {})
            err = " **ERROR**" if e.get("error") else ""
            lines.append(f"### [{i}] tool_result for `{e['tool_call_id']}` ({c.get('tool_name')}){err}")
            lines += ["```json", e["content"] or "", "```"]
        else:
            mt = e.get("model_timing") or {}
            extra = f" (model {_fmt_s(mt.get('duration_s'))})" if mt else ""
            lines.append(f"### [{i}] {kind}{extra}")
            lines += ["", (e["content"] or "").strip(), ""]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- suggestions

def _scalars(obj: Any) -> Iterable[str]:
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _scalars(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _scalars(v)
    elif isinstance(obj, bool) or obj is None:
        return
    else:
        s = str(obj)
        if len(s) >= 3:
            yield s


def heuristic_suggestion(norm: dict, pair: dict) -> dict:
    """Automated hint for adjudication/debugging. NOT a human label.

    Checks where each scalar argument of B first appears in agent-visible
    content (conversation text and tool outputs; the policy is ignored).
    """
    calls = {c["call_id"]: c for c in norm["tool_calls"]}
    a, b = calls[pair["call_a_id"]], calls[pair["call_b_id"]]
    launch = a["issued_event_index"]
    a_result = a["result_event_index"]
    findings, verdicts = [], []
    for val in _scalars(b["arguments"]):
        pat = re.compile(re.escape(val), re.IGNORECASE)
        first = next((e["event_index"] for e in norm["events"]
                      if e.get("content") and pat.search(e["content"])), None)
        if first is None:
            findings.append(f"{val!r}: not found in visible content")
            verdicts.append("unknown")
        elif first < launch:
            findings.append(f"{val!r}: visible at [{first}] before launch [{launch}]")
            verdicts.append("available")
        elif first == a_result:
            findings.append(f"{val!r}: first appears in A's result [{first}]")
            verdicts.append("from_A")
        else:
            findings.append(f"{val!r}: first appears at [{first}] (after launch)")
            verdicts.append("later")
    if "from_A" in verdicts:
        sug = "INFORMATION_DEPENDENCY"
    elif verdicts and all(v == "available" for v in verdicts) and "write" not in (a["tool_type"], b["tool_type"]):
        sug = "INDEPENDENT_REQUIRED"
    else:
        sug = "UNCERTAIN"
    return {
        "pair_id": pair["pair_id"],
        "source": "heuristic_v1 (automated; NOT a human annotation)",
        "suggested_classification": sug,
        "write_involved": "Y" if "write" in (a["tool_type"], b["tool_type"]) else "N",
        "intervening_user_msgs": pair["intervening_user_msgs"],
        "evidence": " | ".join(findings) or "B has no scalar arguments",
        "caveat": "Never suggests CONDITIONAL or STATE_CONFLICT; string matching cannot see semantics.",
    }


# ---------------------------------------------------------------- io helpers

def load_selection() -> dict:
    return json.loads((PROJECT_ROOT / "config" / "task_selection.json").read_text())


def load_normalized(run_dirs: list[str]) -> list[dict]:
    out = []
    for d in run_dirs:
        for p in sorted(glob.glob(str(Path(d) / "**" / "normalized" / "*.json"), recursive=True)):
            out.append(json.loads(Path(p).read_text()))
    return out


def rubric_path(version: str) -> Path:
    return RUBRIC_DIR / f"rubric_{version}.md"


def rubric_status(version: str) -> str:
    p = rubric_path(version)
    if not p.exists():
        raise SystemExit(f"rubric file {p} does not exist")
    m = re.search(r"^Status:\s*(\S+)", p.read_text(), re.MULTILINE)
    return m.group(1) if m else "UNKNOWN"


def read_csv(path: Path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], cols: list[str]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


def _sheet_has_labels(path: Path) -> bool:
    if not path.exists():
        return False
    return any(any((r.get(c) or "").strip() for c in RATER_COLS) for r in read_csv(path))


# ---------------------------------------------------------------- commands

def cmd_generate(args) -> int:
    sel = load_selection()
    wanted = sel["calibration"] if args.phase == "calibration" else sel["main"]
    status = rubric_status(args.rubric_version)
    if args.phase == "main" and status != "FROZEN":
        raise SystemExit(f"main phase requires a FROZEN rubric; {args.rubric_version} is {status}")
    traces = [n for n in load_normalized(args.run_dirs) if n["task_id"] in wanted]
    by_task = Counter(n["task_id"] for n in traces)
    missing = [t for t in wanted if t not in by_task]
    dupes = [t for t, c in by_task.items() if c > 1]
    if dupes:
        raise SystemExit(f"multiple traces for task(s) {dupes}; pass only the intended run dirs")
    if missing and not args.allow_missing:
        raise SystemExit(f"no normalized trace for task(s) {missing} (use --allow-missing to proceed)")

    out = ANNOT_DIR / args.phase
    (out / "context").mkdir(parents=True, exist_ok=True)
    for r in RATERS:
        if _sheet_has_labels(out / f"rater_{r}.csv"):
            raise SystemExit(f"{out}/rater_{r}.csv already contains labels; refusing to overwrite")

    traces.sort(key=lambda n: wanted.index(n["task_id"]))
    rows, sugg = [], []
    for n in traces:
        (out / "context" / f"{n['trace_id'][:8]}.md").write_text(render_context(n))
        for p in pairs_for_trace(n):
            rows.append(p)
            sugg.append(heuristic_suggestion(n, p))
    for r in RATERS:
        write_csv(out / f"rater_{r}.csv",
                  [{**p, "rubric_version": args.rubric_version} for p in rows],
                  STRUCT_COLS + RATER_COLS)
    write_csv(out / "suggestions_auto_NOT_HUMAN.csv", sugg, list(sugg[0].keys()) if sugg else ["pair_id"])
    manifest = {
        "phase": args.phase,
        "rubric_version": args.rubric_version,
        "rubric_status": status,
        "rubric_sha256": hashlib.sha256(rubric_path(args.rubric_version).read_bytes()).hexdigest(),
        "tasks_expected": wanted,
        "tasks_missing": missing,
        "traces": [{"trace_id": n["trace_id"], "task_id": n["task_id"], "run_dir": n["run_dir"]} for n in traces],
        "n_pairs": len(rows),
        "eligibility_counts": dict(Counter(p["eligibility"] for p in rows)),
    }
    (out / "phase_manifest.json").write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest, indent=2))
    return 0


def validate_sheet(rows: list[dict], expected_version: str) -> list[str]:
    errs = []
    rater_ids = {r.get("rater_id", "").strip() for r in rows} - {""}
    if len(rater_ids) > 1:
        errs.append(f"multiple rater_id values in one sheet: {sorted(rater_ids)}")
    for r in rows:
        pid = r["pair_id"]
        required = not r["eligibility"].startswith("excluded")
        for c in REQUIRED_RATER_COLS:
            if required and not (r.get(c) or "").strip():
                errs.append(f"{pid}: missing {c}")
        for c, allowed in ENUMS.items():
            v = (r.get(c) or "").strip()
            if v and v not in allowed:
                errs.append(f"{pid}: {c}={v!r} not in {allowed}")
        if (r.get("rubric_version") or "").strip() not in ("", expected_version):
            errs.append(f"{pid}: rubric_version {r['rubric_version']!r} != {expected_version!r}")
        le = (r.get("launch_event") or "").strip()
        if le:
            if not le.isdigit():
                errs.append(f"{pid}: launch_event must be an event index, got {le!r}")
            elif int(le) > int(r["call_a_event"]):
                errs.append(f"{pid}: launch_event {le} is after call A's issue event {r['call_a_event']}")
        if (r.get("classification") == "INDEPENDENT_REQUIRED"
                and (r.get("args_prereqs_available") != "Y"
                     or r.get("information_dependency") != "N"
                     or r.get("conditional_necessity") != "N")):
            errs.append(f"{pid}: INDEPENDENT_REQUIRED requires available=Y, info_dep=N, conditional=N")
        if r.get("classification") == "CONDITIONAL" and r.get("conditional_necessity") != "Y":
            errs.append(f"{pid}: CONDITIONAL requires conditional_necessity=Y")
    return errs


def _load_both(phase: str) -> tuple[list[dict], list[dict], str]:
    out = ANNOT_DIR / phase
    man = json.loads((out / "phase_manifest.json").read_text())
    a, b = read_csv(out / "rater_A.csv"), read_csv(out / "rater_B.csv")
    if [r["pair_id"] for r in a] != [r["pair_id"] for r in b]:
        raise SystemExit("rater sheets have different pair_id lists; structural columns were edited")
    for c in STRUCT_COLS:
        for ra, rb in zip(a, b):
            if ra[c] != rb[c]:
                raise SystemExit(f"structural column {c} differs for {ra['pair_id']}; regenerate")
    return a, b, man["rubric_version"]


def cmd_validate(args) -> int:
    a, b, version = _load_both(args.phase)
    errs = [f"rater_A {e}" for e in validate_sheet(a, version)]
    errs += [f"rater_B {e}" for e in validate_sheet(b, version)]
    ida = {r["rater_id"].strip() for r in a} - {""}
    idb = {r["rater_id"].strip() for r in b} - {""}
    if ida and idb and ida == idb:
        errs.append(f"rater_A and rater_B have the same rater_id {ida}; two distinct humans are required")
    for e in errs:
        print(e)
    print(f"{len(errs)} problem(s) in phase {args.phase} ({len(a)} pairs)")
    return 1 if errs else 0


def cohen_kappa(x: list[str], y: list[str]) -> Optional[float]:
    n = len(x)
    if n == 0:
        return None
    po = sum(1 for i, j in zip(x, y) if i == j) / n
    cx, cy = Counter(x), Counter(y)
    pe = sum(cx[k] * cy[k] for k in set(cx) | set(cy)) / (n * n)
    return None if pe == 1 else (po - pe) / (1 - pe)


def agreement(a: list[dict], b: list[dict], field: str) -> dict:
    keep = [(ra, rb) for ra, rb in zip(a, b)
            if not ra["eligibility"].startswith("excluded")
            and ra.get(field, "").strip() and rb.get(field, "").strip()]
    x = [ra[field] for ra, _ in keep]
    y = [rb[field] for _, rb in keep]
    conf = Counter(f"{i} | {j}" for i, j in zip(x, y))
    return {
        "field": field,
        "n_compared": len(keep),
        "raw_agreement": (sum(i == j for i, j in zip(x, y)) / len(keep)) if keep else None,
        "cohen_kappa": cohen_kappa(x, y),
        "confusion_A_vs_B": dict(sorted(conf.items())),
        "disagreements": [ra["pair_id"] for ra, rb in keep if ra[field] != rb[field]],
    }


def cmd_agreement(args) -> int:
    a, b, _ = _load_both(args.phase)
    res = {f: agreement(a, b, f) for f in ("classification", "env_support", "online_identifiable")}
    res["note"] = ("Agreement between two independent human raters. Do not compute or report this "
                   "for any label set produced by an LLM or the heuristic suggestions.")
    (ANNOT_DIR / args.phase / "agreement.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))
    return 0


CONSENSUS_COLS = [
    "pair_id", "trace_id", "task_id", "call_a_id", "call_a_tool", "call_b_id", "call_b_tool",
    "same_model_batch", "eligibility",
    "A_classification", "B_classification", "A_env_support", "B_env_support",
    "A_launch_event", "B_launch_event", "agree",
    "final_classification", "final_env_support", "final_launch_event",
    "final_online_identifiable", "adjudication_note", "adjudicators",
]


def cmd_consensus(args) -> int:
    a, b, _ = _load_both(args.phase)
    out = ANNOT_DIR / args.phase / "consensus_template.csv"
    if (ANNOT_DIR / args.phase / "consensus.csv").exists():
        print("note: consensus.csv exists; writing consensus_template.csv only")
    rows = []
    for ra, rb in zip(a, b):
        agree = ra["classification"] == rb["classification"] and ra["env_support"] == rb["env_support"]
        rows.append({
            **{c: ra[c] for c in ("pair_id", "trace_id", "task_id", "call_a_id", "call_a_tool",
                                  "call_b_id", "call_b_tool", "same_model_batch", "eligibility")},
            "A_classification": ra["classification"], "B_classification": rb["classification"],
            "A_env_support": ra["env_support"], "B_env_support": rb["env_support"],
            "A_launch_event": ra["launch_event"], "B_launch_event": rb["launch_event"],
            "agree": "Y" if agree else "N",
        })
    write_csv(out, rows, CONSENSUS_COLS)
    print(f"wrote {out}; fill final_* columns jointly and save as consensus.csv")
    return 0


MANUAL_EVAL_COLS = [
    "trace_id", "task_id", "item_id", "item_type", "item", "auto_result", "auto_source", "auto_evidence",
    "rater_id", "human_met", "evidence_event_index", "notes",
]


def cmd_manual_eval(args) -> int:
    """Task-success sheet for traces whose reward is not from the upstream judge.

    One row per communicate_info fact (auto result from the local judge, if any),
    one per NL assertion (guidance only: not in the airline reward basis, never
    auto-scored here), one for the deterministic DB check, and one TASK_SUCCESS
    row that only a human fills. human_met in {Y, N, UNCERTAIN}.
    """
    out = ANNOT_DIR / args.phase
    out.mkdir(parents=True, exist_ok=True)
    path = out / "manual_eval.csv"
    if path.exists() and any(r.get("human_met") for r in read_csv(path)):
        raise SystemExit(f"{path} already contains human verdicts; refusing to overwrite")
    rows = []
    for n in load_normalized(args.run_dirs):
        ec = ((n.get("task") or {}).get("evaluation_criteria") or {})
        ri = n.get("reward_info") or {}
        sc = n.get("scoring") or {}
        checks = {c["info"]: c for c in (ri.get("communicate_checks") or [])}
        base = {"trace_id": n["trace_id"], "task_id": n["task_id"]}
        for i, info in enumerate(ec.get("communicate_info") or []):
            c = checks.get(info)
            rows.append({**base, "item_id": f"comm{i}", "item_type": "communicate_info", "item": info,
                         "auto_result": ("met" if c["met"] else "not_met") if c else "unscored",
                         "auto_source": sc.get("communicate_judge_model") or "none",
                         "auto_evidence": (c or {}).get("justification", "")})
        for i, a in enumerate(ec.get("nl_assertions") or []):
            rows.append({**base, "item_id": f"nl{i}", "item_type": "nl_assertion_guidance", "item": a,
                         "auto_result": "unscored", "auto_source": "none (not in airline reward basis)"})
        rows.append({**base, "item_id": "db", "item_type": "db_state", "item": "final DB matches gold actions replay",
                     "auto_result": {1.0: "match", 0.0: "mismatch"}.get(sc.get("db_reward"), "unscored"),
                     "auto_source": "deterministic DB replay (no LLM)"})
        rows.append({**base, "item_id": "task", "item_type": "TASK_SUCCESS",
                     "item": f"overall task success (auto reward={n.get('reward')}, scoring={sc.get('status')})",
                     "auto_result": "unscored", "auto_source": "human only"})
    write_csv(path, rows, MANUAL_EVAL_COLS)
    print(f"wrote {path} ({len(rows)} rows)")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    global ANNOT_DIR
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=["openai", "local"], default="openai",
                    help="local: use annotations/local/ so local-model traces never mix with the baseline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--phase", choices=["calibration", "main"], required=True)
    g.add_argument("--rubric-version", required=True)
    g.add_argument("--allow-missing", action="store_true")
    g.add_argument("run_dirs", nargs="+")
    m = sub.add_parser("manual-eval")
    m.add_argument("--phase", choices=["calibration", "main"], required=True)
    m.add_argument("run_dirs", nargs="+")
    for name in ("validate", "agreement", "consensus"):
        s = sub.add_parser(name)
        s.add_argument("--phase", choices=["calibration", "main"], required=True)
    args = ap.parse_args(argv)
    if args.profile == "local":
        ANNOT_DIR = PROJECT_ROOT / "annotations" / "local"
    return {"generate": cmd_generate, "validate": cmd_validate, "agreement": cmd_agreement,
            "consensus": cmd_consensus, "manual-eval": cmd_manual_eval}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
