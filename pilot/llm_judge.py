"""Local LLM judge for the opportunity audit (provisional machine labels, never human labels).

  python -m pilot.llm_judge run --stage calibration [--limit N]
  python -m pilot.llm_judge evaluate --stage calibration --run <run_dir>

`run` sends each sampled pair (rubric + preceding context + pair card) to the local Ollama
model once, with a JSON schema, and records the raw request metadata, the raw response and
the parsed labels. Invalid outputs are recorded as invalid; nothing is repaired or retried.
Outputs go only to external/audit/annotation_packages/ADJUDICATION_ONLY/llm_judge/<stage>/<run_id>/,
outside both raters' materials. label_source is always "llm:<model>".

`evaluate` compares a run with the adjudicated HUMAN reference (annotations/audit/stage/<stage>/consensus.csv).
Calibration pairs are the prompt-development set: metrics on them are not a reliability
estimate; validate the frozen prompt on fresh human-labeled pairs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import read_csv, write_csv
from pilot.audit_stage import ENUMS, PKG, STAGE_DIR, class_rule_errors, cohen_kappa

PROMPT = PROJECT_ROOT / "config" / "audit" / "llm_judge_prompt_v0.1.md"
RUBRIC = PROJECT_ROOT / "docs" / "rubric" / "audit_rubric_v0.2.md"
OUT_ROOT = PKG / "ADJUDICATION_ONLY" / "llm_judge"
SETTINGS = {
    "api_base": "http://127.0.0.1:11434", "model": "qwen3:8b", "think": True, "keep_alive": "30m",
    "options": {"temperature": 0.0, "seed": 300, "num_ctx": 24576, "num_predict": 8192},
    "prompt_char_budget": 52000,
}
LABEL_FIELDS = ["launch_event_assessed", "args_prereqs_available_at_launch", "information_dependency",
                "state_dependency", "calls_justified", "calls_required", "duplicate_or_erroneous",
                "conditional_necessity", "env_permission", "env_concurrency_support",
                "already_batched_assessment", "uncertainty", "classification"]
SCHEMA = {
    "type": "object",
    "properties": {
        "launch_event_assessed": {"type": "integer", "description": "event index, or -1 for NONE"},
        **{k: {"type": "string", "enum": sorted(ENUMS[k])} for k in LABEL_FIELDS if k in ENUMS},
        "rationale": {"type": "string"},
        "cited_events": {"type": "array", "items": {"type": "integer"}},
    },
    "required": LABEL_FIELDS + ["rationale", "cited_events"],
}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def context_excerpt(context_md: str, b_event: int, budget: int) -> tuple[str, int]:
    """Trace text before call B's event; if too long keep the task head and the most recent tail."""
    m = re.search(rf"^### \[{b_event}\] ", context_md, flags=re.M)
    if m is None:
        raise ValueError(f"no heading for call B's event [{b_event}]; refusing to pass the whole trace")
    text = context_md[: m.start()]
    later = [int(x) for x in re.findall(r"^### \[(\d+)\]", text, flags=re.M) if int(x) >= b_event]
    if later:
        raise ValueError(f"excerpt contains events at or after B: {later[:3]}")
    if len(text) <= budget:
        return text, 0
    head_end = text.find("### [2]")
    head = text[: min(head_end if head_end > 0 else 6000, 8000)]
    tail = text[-(budget - len(head) - 200):]
    dropped = len(text) - len(head) - len(tail)
    return f"{head}\n\n…[TRUNCATED {dropped} characters of earlier trace]…\n\n{tail}", dropped


def check_output(lab: dict, row: dict) -> list[str]:
    errs = [f"{k} missing" for k in LABEL_FIELDS + ["rationale", "cited_events"] if k not in lab]
    for k, allowed in ENUMS.items():
        if k in lab and lab[k] not in allowed:
            errs.append(f"{k}={lab[k]!r} invalid")
    errs += class_rule_errors(row["pair_id"], lab.get("classification", ""), lab)
    c = lab.get("classification")
    if c in ("OPPORTUNITY_A", "OPPORTUNITY_B"):
        try:
            if int(lab["launch_event_assessed"]) > int(row["call_a_event"]):
                errs.append("launch_event_assessed after call A")
        except (ValueError, TypeError, KeyError):
            errs.append(f"{c} requires an integer launch_event_assessed")
    if row["workload"] == "research" and lab.get("already_batched_assessment") in ("Y", "N"):
        errs.append("research batching is inferred; Y/N not allowed")
    if not lab.get("cited_events") or not re.search(r"\[\d+\]", lab.get("rationale", "")):
        errs.append("rationale must cite event numbers")
    return errs


def call_ollama(prompt: str) -> tuple[dict, str]:
    body = {"model": SETTINGS["model"], "messages": [{"role": "user", "content": prompt}], "stream": False,
            "format": SCHEMA, "think": SETTINGS["think"], "keep_alive": SETTINGS["keep_alive"],
            "options": SETTINGS["options"]}
    req = urllib.request.Request(f"{SETTINGS['api_base']}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        raw = r.read().decode()
    return json.loads(raw), raw


def model_identity() -> dict:
    tags = json.loads(urllib.request.urlopen(f"{SETTINGS['api_base']}/api/tags", timeout=10).read())
    tag = next(m for m in tags["models"] if m["name"] == SETTINGS["model"])
    ver = json.loads(urllib.request.urlopen(f"{SETTINGS['api_base']}/api/version", timeout=10).read())["version"]
    return {"digest": tag["digest"], "ollama_version": ver}


def cmd_run(args) -> int:
    rows = read_csv(STAGE_DIR / args.stage / "rater_A.csv")  # structural columns only are used
    if args.limit:
        rows = rows[: args.limit]
    run_id = time.strftime("%Y%m%d-%H%M%S")
    out = OUT_ROOT / args.stage / run_id
    out.mkdir(parents=True, exist_ok=True)
    template, rubric = PROMPT.read_text(), RUBRIC.read_text()
    cfg = {"run_id": run_id, "stage": args.stage, "n_pairs": len(rows), "settings": SETTINGS, "schema": SCHEMA,
           "prompt_file": str(PROMPT.relative_to(PROJECT_ROOT)), "prompt_sha256": _sha(PROMPT),
           "rubric_file": str(RUBRIC.relative_to(PROJECT_ROOT)), "rubric_sha256": _sha(RUBRIC),
           "model": model_identity(), "label_source": f"llm:{SETTINGS['model']}",
           "status": "PROVISIONAL machine labels; not human labels; hidden from raters",
           "development_set": args.stage == "calibration"}
    (out / "run_config.json").write_text(json.dumps(cfg, indent=2))
    labels = []
    for i, row in enumerate(rows):
        card = (PROJECT_ROOT / row["card_file"]).read_text()
        ctx_md = (PROJECT_ROOT / f"external/audit/{row['workload']}/context/{row['trace_id']}.md").read_text()
        budget = SETTINGS["prompt_char_budget"] - len(template) - len(rubric) - len(card)
        ctx, dropped = context_excerpt(ctx_md, int(row["call_b_event"]), max(budget, 4000))
        prompt = template.format(rubric=rubric, context=ctx, card=card)
        rec = {"pair_id": row["pair_id"], "prompt_chars": len(prompt), "context_chars_dropped": dropped,
               "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}
        t0 = time.time()
        lab, errs = {}, []
        try:
            resp, raw = call_ollama(prompt)
            rec.update(raw_response=raw, wall_s=round(time.time() - t0, 1),
                       done_reason=resp.get("done_reason"), prompt_eval_count=resp.get("prompt_eval_count"),
                       eval_count=resp.get("eval_count"))
            if resp.get("done_reason") == "length":
                errs.append("output truncated (num_predict)")
            if (resp.get("prompt_eval_count") or 0) + (resp.get("eval_count") or 0) >= SETTINGS["options"]["num_ctx"]:
                errs.append("context full: possible prompt truncation")
            try:
                lab = json.loads(resp["message"]["content"])
                if isinstance(lab.get("launch_event_assessed"), int):  # schema encodes NONE as -1
                    v = lab["launch_event_assessed"]
                    lab["launch_event_assessed"] = "NONE" if v == -1 else str(v)
                errs += check_output(lab, row)
            except Exception as e:
                errs.append(f"unparseable output: {e!r}")
        except Exception as e:
            errs.append(f"request failed: {e!r}")
        rec["errors"] = errs
        with open(out / "raw_responses.jsonl", "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        labels.append({"pair_id": row["pair_id"], "workload": row["workload"], "trace_id": row["trace_id"],
                       "label_source": cfg["label_source"], "output_status": "valid" if not errs else "invalid",
                       "errors": "; ".join(errs), **{k: lab.get(k, "") for k in LABEL_FIELDS},
                       "rationale": lab.get("rationale", ""), "cited_events": json.dumps(lab.get("cited_events", []))})
        print(f"[{i + 1}/{len(rows)}] {row['pair_id']}: {lab.get('classification', '-')} "
              f"({'valid' if not errs else 'INVALID: ' + errs[0]}) {rec.get('wall_s')}s", flush=True)
        write_csv(out / "labels_NOT_HUMAN.csv", labels,
                  ["pair_id", "workload", "trace_id", "label_source", "output_status", "errors", *LABEL_FIELDS,
                   "rationale", "cited_events"])
    print(f"wrote {out}")
    return 0


def evaluate(machine: list[dict], ref: list[dict]) -> dict:
    """Machine labels vs adjudicated human reference (final_* fields)."""
    by = {r["pair_id"]: r for r in machine}
    pairs = [(by[r["pair_id"]], r) for r in ref if r["pair_id"] in by]
    n = len(pairs)
    pred = [m["classification"] if m["output_status"] == "valid" else "INVALID" for m, _ in pairs]
    gold = [r["final_classification"] for _, r in pairs]

    def pr(cls):
        tp = sum(p == g == cls for p, g in zip(pred, gold))
        npred, ngold = pred.count(cls), gold.count(cls)
        return {"predicted": npred, "reference": ngold, "true_positive": tp,
                "precision": tp / npred if npred else None, "recall": tp / ngold if ngold else None,
                "false_positive_pairs": [m["pair_id"] for (m, _), p, g in zip(pairs, pred, gold) if p == cls != g],
                "missed_pairs": [m["pair_id"] for (m, _), p, g in zip(pairs, pred, gold) if g == cls != p]}

    def field(f):
        valid = [(m[f], r[f"final_{f}"]) for m, r in pairs if m["output_status"] == "valid"]
        return {"n": len(valid), "percent_agreement": sum(a == b for a, b in valid) / len(valid) if valid else None,
                "cohen_kappa": cohen_kappa([a for a, _ in valid], [b for _, b in valid]),
                "confusion_model_vs_reference": dict(Counter(f"{a}->{b}" for a, b in valid))}

    cond_vs_dep = {
        "reference_conditional_Y_model_info_dep_Y": sum(1 for m, r in pairs if r["final_conditional_necessity"] == "Y"
                                                         and m.get("information_dependency") == "Y"),
        "reference_B_predicted_otherwise": [m["pair_id"] for (m, r), p in zip(pairs, pred)
                                            if r["final_classification"] == "OPPORTUNITY_B" and p != "OPPORTUNITY_B"],
        "reference_info_dep_Y_predicted_B": [m["pair_id"] for (m, r), p in zip(pairs, pred)
                                             if r["final_information_dependency"] == "Y" and p == "OPPORTUNITY_B"],
    }
    return {
        "n_pairs_compared": n,
        "classification_confusion_model_to_reference": dict(Counter(f"{p}->{g}" for p, g in zip(pred, gold))),
        "classification_agreement": sum(p == g for p, g in zip(pred, gold)) / n if n else None,
        "OPPORTUNITY_A": pr("OPPORTUNITY_A"), "OPPORTUNITY_B": pr("OPPORTUNITY_B"),
        "abstention": {"uncertain": pred.count("UNCERTAIN"), "invalid_output": pred.count("INVALID"),
                       "rate": (pred.count("UNCERTAIN") + pred.count("INVALID")) / n if n else None},
        "conditional_vs_information_dependency": cond_vs_dep,
        "fields": {f: field(f) for f in ("information_dependency", "conditional_necessity",
                                         "args_prereqs_available_at_launch", "state_dependency",
                                         "calls_required", "duplicate_or_erroneous")},
    }


def cmd_evaluate(args) -> int:
    ref_p = STAGE_DIR / args.stage / "consensus.csv"
    if not ref_p.exists():
        raise SystemExit(f"no adjudicated human reference ({ref_p}); machine labels cannot be evaluated yet")
    run = Path(args.run)
    res = evaluate(read_csv(run / "labels_NOT_HUMAN.csv"), read_csv(ref_p))
    res["run"] = str(run)
    res["caveat"] = ("DEVELOPMENT SET: the prompt may be revised using these pairs; this is not a reliability "
                     "estimate. Validate the frozen prompt on fresh human-labeled pairs."
                     if args.stage == "calibration" else
                     "Validation on pairs not used for prompt development (confirm before relying on it).")
    (run / f"evaluation_vs_{args.stage}_consensus.json").write_text(json.dumps(res, indent=2))
    print(json.dumps({k: res[k] for k in ("n_pairs_compared", "classification_agreement", "abstention", "caveat")}, indent=2))
    for c in ("OPPORTUNITY_A", "OPPORTUNITY_B"):
        print(c, {k: res[c][k] for k in ("predicted", "reference", "precision", "recall")})
    return 0


AGENT_PKG = PROJECT_ROOT / "external" / "audit" / "llm_judge_agent_package"
MACHINE_LABELS = PROJECT_ROOT / "external" / "audit" / "machine_labels"
MACHINE_PROMPT = PROJECT_ROOT / "config" / "audit" / "llm_judge_prompt_v0.2_machine.md"
MACHINE_RUBRIC = PROJECT_ROOT / "docs" / "rubric" / "audit_rubric_v0.3_machine.md"
EVIDENCE_FIELDS = ["availability_evidence", "dependency_evidence", "state_interactions",
                   "justification_evidence", "env_evidence"]


def check_machine_output(lab: dict, row: dict) -> list[str]:
    """check_output plus the audit-v0.3-machine amendments (M2 justified B; M7 evidence fields)."""
    errs = check_output(lab, row)
    if lab.get("classification") == "OPPORTUNITY_B" and lab.get("calls_justified") != "Y":
        errs.append("OPPORTUNITY_B requires calls_justified=Y (M2)")
    if lab.get("classification") in ("OPPORTUNITY_A", "OPPORTUNITY_B") and lab.get("information_dependency") == "Y":
        errs.append("information from A needed for B blocks A/B (M3)")
    errs += [f"{k} empty (M7)" for k in EVIDENCE_FIELDS if not str(lab.get(k, "")).strip()]
    return errs


def _variant(args) -> tuple[Path, Path, Path, str]:
    """(prompt, rubric, package root, label dir root) for the chosen variant."""
    if args.variant == "machine":
        return MACHINE_PROMPT, MACHINE_RUBRIC, AGENT_PKG / f"{args.stage}_machine", "machine"
    return PROMPT, RUBRIC, AGENT_PKG / args.stage, "dev"


def cmd_package_agent(args) -> int:
    """Isolated per-trace packages for a fresh Claude Code subagent judge: rubric, instructions,
    pair cards and the preceding context of each pair (cut before call B). Nothing else."""
    rows = read_csv(STAGE_DIR / args.stage / "rater_A.csv")  # structural columns only
    prompt_p, rubric_p, root, variant = _variant(args)
    template = prompt_p.read_text().split("=== RUBRIC ===")[0]
    if root.exists() and any(root.glob("*/labels.jsonl")):
        raise SystemExit(f"{root} already has judge outputs; refusing to overwrite")
    (root).mkdir(parents=True, exist_ok=True)
    (root / "rubric.md").write_text(rubric_p.read_text())
    extra = (", " + ", ".join(f"{k} (text citing events)" for k in EVIDENCE_FIELDS)) if variant == "machine" else ""
    by_trace: dict[str, list[dict]] = {}
    for r in rows:
        by_trace.setdefault(r["trace_id"], []).append(r)
    for tid, prs in by_trace.items():
        d = root / tid
        d.mkdir(exist_ok=True)
        ctx_md = (PROJECT_ROOT / f"external/audit/{prs[0]['workload']}/context/{tid}.md").read_text()
        lines = []
        for r in prs:
            card = (PROJECT_ROOT / r["card_file"]).read_text()
            (d / f"{r['pair_id']}__card.md").write_text(card)
            ctx, _ = context_excerpt(ctx_md, int(r["call_b_event"]), 10**9)
            (d / f"{r['pair_id']}__context_before_B.md").write_text(ctx)
            lines.append(f"- {r['pair_id']}: card `{r['pair_id']}__card.md`, context `{r['pair_id']}__context_before_B.md`"
                         f" (call_a_event {r['call_a_event']}, call_b_event {r['call_b_event']}, workload {r['workload']})")
        fields = ", ".join(f"{k} ({'|'.join(sorted(ENUMS[k]))})" for k in LABEL_FIELDS if k in ENUMS)
        (d / "INSTRUCTIONS.md").write_text(f"""{template}
=== YOUR TASK ===
Judge the {len(prs)} pairs below, one at a time, independently of each other. For each pair read
the rubric (`../rubric.md`), the pair card, and the preceding-context file (read all of it; it ends
just before call B). Use ONLY the files in this directory and `../rubric.md`. Do not open any other
file or directory, run no commands, and do not search the web.

Pairs:
{chr(10).join(lines)}

Write `labels.jsonl` in this directory: exactly one JSON object per line, one line per pair, with keys
pair_id, launch_event_assessed (integer; -1 = NONE), {fields}{extra}, rationale (cite events like [51]),
cited_events (list of integers). No other text in the file.
""")
    print(json.dumps({t: len(p) for t, p in by_trace.items()}, indent=2))
    print(root)
    return 0


def cmd_ingest_agent(args) -> int:
    """Validate subagent outputs (no repair) into a judge run directory like `run` produces."""
    prompt_p, rubric_p, root, variant = _variant(args)
    rows = {r["pair_id"]: r for r in read_csv(STAGE_DIR / args.stage / "rater_A.csv")}
    run_id = time.strftime("%Y%m%d-%H%M%S") + f"_{args.label}"
    out = (MACHINE_LABELS if variant == "machine" else OUT_ROOT) / args.stage / run_id
    checker = check_machine_output if variant == "machine" else check_output
    fields_out = LABEL_FIELDS + (EVIDENCE_FIELDS if variant == "machine" else [])
    out.mkdir(parents=True, exist_ok=True)
    got: dict[str, dict] = {}
    parse_errors: dict[str, str] = {}
    for f in sorted(root.glob("*/labels.jsonl")):
        for i, line in enumerate(f.read_text().splitlines()):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
                got[o["pair_id"]] = o
            except Exception as e:
                parse_errors[f"{f.parent.name}:{i}"] = repr(e)
    labels = []
    for pid, row in rows.items():
        lab = dict(got.get(pid, {}))
        errs = [] if lab else ["no output for this pair"]
        if isinstance(lab.get("launch_event_assessed"), int):
            v = lab["launch_event_assessed"]
            lab["launch_event_assessed"] = "NONE" if v == -1 else str(v)
        if lab:
            errs += checker(lab, row)
        labels.append({"pair_id": pid, "workload": row["workload"], "trace_id": row["trace_id"],
                       "label_source": f"llm:{args.label}", "output_status": "valid" if not errs else "invalid",
                       "errors": "; ".join(errs), **{k: lab.get(k, "") for k in fields_out},
                       "rationale": lab.get("rationale", ""), "cited_events": json.dumps(lab.get("cited_events", []))})
    write_csv(out / "labels_NOT_HUMAN.csv", labels,
              ["pair_id", "workload", "trace_id", "label_source", "output_status", "errors", *fields_out,
               "rationale", "cited_events"])
    (out / "run_config.json").write_text(json.dumps({
        "variant": variant, "prompt_file": str(prompt_p.relative_to(PROJECT_ROOT)),
        "rubric_file": str(rubric_p.relative_to(PROJECT_ROOT)),
        "generation_settings": "not controllable through Claude Code subagents (temperature, seed, max tokens "
                               "unavailable); one attempt per pair, no retries",
        "run_id": run_id, "stage": args.stage, "judge": args.label,
        "how": "fresh Claude Code general-purpose subagents (model=opus), one per trace, isolated package",
        "package": str(root), "prompt_sha256": _sha(prompt_p), "rubric_sha256": _sha(rubric_p),
        "parse_errors": parse_errors, "status": "PROVISIONAL machine labels; not human labels; hidden from raters",
        "development_set": args.stage == "calibration"}, indent=2))
    for f in root.glob("*/labels.jsonl"):
        (out / f"raw_{f.parent.name}.jsonl").write_text(f.read_text())
    print(json.dumps(dict(Counter(f"{x['output_status']}:{x['classification'] or '-'}" for x in labels)), indent=2))
    print(out)
    return 0


# --- Revised exploratory machine audit (audit-v0.4-machine-revised): one isolated context per pair ---

REVISED_PROMPT = PROJECT_ROOT / "config" / "audit" / "llm_judge_prompt_v0.3_machine_revised.md"
REVISED_RUBRIC = PROJECT_ROOT / "docs" / "rubric" / "audit_rubric_v0.4_machine_revised.md"
REVISED_FREEZE = PROJECT_ROOT / "config" / "audit" / "machine_audit_revised_freeze.json"
REVISED_ENUMS = {"structural_independence": {"INDEPENDENT", "DEPENDENT", "UNCERTAIN"},
                 "task_creates_opportunity": {"Y", "N", "UNCERTAIN"}}
REVISED_EVIDENCE = ["availability_evidence", "information_dependency_evidence", "conditional_necessity_evidence",
                    "state_interactions", "justification_evidence", "executor_evidence", "task_naturalness_evidence"]
REVISED_FIELDS = LABEL_FIELDS + sorted(REVISED_ENUMS) + REVISED_EVIDENCE + ["missing_context"]
# header lines of the context files that describe the trace's outcome, never shown to a judge
_HIDDEN_HEADER = ("- outcome:", "- gold answer")


def context_through_b(context_md: str, b_event: int, b_call_id: str) -> str:
    """Trace history [0]..B's own event (B's message and call), without B's result, later events,
    the trace outcome or a gold answer."""
    m = re.search(rf"^### \[{b_event}\] ", context_md, flags=re.M)
    if m is None:
        raise ValueError(f"no heading for call B's event [{b_event}]")
    nxt = re.search(r"^### \[(\d+)\]", context_md[m.end():], flags=re.M)
    text = context_md[: m.end() + nxt.start()] if nxt else context_md
    head, sep, events = text.partition("\n### [0]")
    head = "\n".join(x for x in head.splitlines() if not x.startswith(_HIDDEN_HEADER))
    text = head + sep + events
    later = [int(x) for x in re.findall(r"^### \[(\d+)\]", text, flags=re.M) if int(x) > b_event]
    b_block = text[text.rfind(f"### [{b_event}] "):]
    if later or f"tool result for {b_call_id}" in text or b_call_id not in b_block:
        raise ValueError(f"history for B [{b_event}] fails isolation checks (later={later[:3]})")
    if any(x.startswith(_HIDDEN_HEADER) for x in head.splitlines()):
        raise ValueError("history still contains the trace outcome or gold answer")
    return text


def revised_card(card_md: str) -> str:
    """The pair card without B's result (it is the card's last section)."""
    marker = "Result (shown for completeness"
    if card_md.count(marker) != 1:
        raise ValueError("card does not have exactly one B-result section")
    return card_md[: card_md.index(marker)].rstrip() + "\n\n(B's result is withheld: judge at B's issuance.)\n"


def _cited(text: str) -> list[int]:
    return [int(x) for x in re.findall(r"\[(\d+)\]", text or "")]


def check_revised_output(lab: dict, row: dict) -> list[str]:
    """check_output plus M2/M3 and the R3-R9 evidence and consistency rules."""
    errs = check_output(lab, row)
    c, b_ev, a_ev = lab.get("classification"), int(row["call_b_event"]), int(row["call_a_event"])
    for k, allowed in REVISED_ENUMS.items():
        if lab.get(k) not in allowed:
            errs.append(f"{k}={lab.get(k)!r} invalid")
    if c == "OPPORTUNITY_B" and lab.get("calls_justified") != "Y":
        errs.append("OPPORTUNITY_B requires calls_justified=Y (M2)")
    for k in REVISED_EVIDENCE:
        if not _cited(lab.get(k, "")):
            errs.append(f"{k} must cite events (R3)")
    if not str(lab.get("missing_context", "")).strip():
        errs.append("missing_context empty")
    cited = set(lab.get("cited_events") or []) | {n for k in REVISED_EVIDENCE + ["rationale"] for n in _cited(lab.get(k, ""))}
    if [n for n in cited if not isinstance(n, int) or n > b_ev]:
        errs.append(f"cites events after B's issuance [{b_ev}]")
    if lab.get("args_prereqs_available_at_launch") == "Y" and not [n for n in _cited(lab.get("availability_evidence", "")) if n <= a_ev]:
        errs.append("available=Y needs availability evidence at or before A's issue (R4)")
    av, inf, st = (lab.get(k) for k in ("args_prereqs_available_at_launch", "information_dependency", "state_dependency"))
    want = ("INDEPENDENT" if (av, inf, st) == ("Y", "N", "N")
            else "DEPENDENT" if "N" == av or "Y" in (inf, st) else "UNCERTAIN")
    if lab.get("structural_independence") != want:
        errs.append(f"structural_independence must be {want} given availability/dependency fields (R9)")
    if inf == "Y" and lab.get("launch_event_assessed") not in (-1, "NONE"):
        errs.append("information_dependency=Y requires launch_event_assessed=-1 (M3)")
    return errs


def cmd_package_revised(args) -> int:
    """One isolated directory per pair: INSTRUCTIONS.md, rubric.md, card.md, history_through_B.md."""
    rows = read_csv(STAGE_DIR / args.stage / "rater_A.csv")  # structural columns only
    root = AGENT_PKG / f"{args.stage}_revised"
    if root.exists() and any(root.glob("*/label.json")):
        raise SystemExit(f"{root} already has judge outputs; refusing to overwrite")
    root.mkdir(parents=True, exist_ok=True)
    template = REVISED_PROMPT.read_text()
    for r in rows:
        d = root / r["pair_id"]
        d.mkdir(exist_ok=True)
        ctx_md = (PROJECT_ROOT / f"external/audit/{r['workload']}/context/{r['trace_id']}.md").read_text()
        (d / "rubric.md").write_text(REVISED_RUBRIC.read_text())
        (d / "card.md").write_text(revised_card((PROJECT_ROOT / r["card_file"]).read_text()))
        (d / "history_through_B.md").write_text(context_through_b(ctx_md, int(r["call_b_event"]), r["call_b_id"]))
        (d / "INSTRUCTIONS.md").write_text(f"""{template}
=== YOUR TASK ===
Pair `{r['pair_id']}` ({r['workload']}): call A `{r['call_a_id']}` at event [{r['call_a_event']}],
call B `{r['call_b_id']}` at event [{r['call_b_event']}].

Read, in this directory only: `rubric.md`, `card.md`, and `history_through_B.md` (read ALL of it, in
chunks if it is long; it ends with B's own event, i.e. B's message and call, and B's result is
withheld). Use nothing else: do not open any other file or directory, run no commands, do not search
the web. There are no other pairs or labels for you to consult.

Write `label.json` in this directory: exactly one JSON object as specified above, with
pair_id = "{r['pair_id']}". No other text in the file.
""")
    print(len(rows), root)
    return 0


def cmd_ingest_revised(args) -> int:
    """Validate per-pair outputs (no repair) into external/audit/machine_labels/<stage>_revised/<run>/."""
    rows = {r["pair_id"]: r for r in read_csv(STAGE_DIR / args.stage / "rater_A.csv")}
    root = AGENT_PKG / f"{args.stage}_revised"
    run_id = time.strftime("%Y%m%d-%H%M%S") + f"_{args.label}"
    out = MACHINE_LABELS / f"{args.stage}_revised" / run_id
    out.mkdir(parents=True, exist_ok=True)
    labels, parse_errors, raw = [], {}, {}
    for pid, row in rows.items():
        f = root / pid / "label.json"
        lab: dict = {}
        if f.exists():
            raw[pid] = f.read_text()
            try:
                lab = json.loads(raw[pid])
            except Exception as e:
                parse_errors[pid] = repr(e)
        errs = [] if lab else ["no parseable output for this pair"]
        if lab and lab.get("pair_id") != pid:
            errs.append(f"pair_id mismatch {lab.get('pair_id')!r}")
        if lab:
            errs += check_revised_output(lab, row)
            v = lab.get("launch_event_assessed")
            lab["launch_event_assessed"] = "NONE" if v == -1 else str(v)
        labels.append({"pair_id": pid, "workload": row["workload"], "trace_id": row["trace_id"],
                       "label_source": f"llm:{args.label}", "output_status": "valid" if not errs else "invalid",
                       "errors": "; ".join(errs), **{k: lab.get(k, "") for k in REVISED_FIELDS},
                       "rationale": lab.get("rationale", ""), "cited_events": json.dumps(lab.get("cited_events", []))})
    write_csv(out / "labels_NOT_HUMAN.csv", labels,
              ["pair_id", "workload", "trace_id", "label_source", "output_status", "errors", *REVISED_FIELDS,
               "rationale", "cited_events"])
    (out / "raw_outputs.json").write_text(json.dumps(raw, indent=1))
    (out / "run_config.json").write_text(json.dumps({
        "variant": "revised", "prompt_file": str(REVISED_PROMPT.relative_to(PROJECT_ROOT)),
        "rubric_file": str(REVISED_RUBRIC.relative_to(PROJECT_ROOT)), "prompt_sha256": _sha(REVISED_PROMPT),
        "rubric_sha256": _sha(REVISED_RUBRIC), "freeze": json.loads(REVISED_FREEZE.read_text()),
        "run_id": run_id, "stage": args.stage, "judge": args.label, "package": str(root),
        "how": "fresh Claude Code general-purpose subagents (model=opus), ONE PER PAIR, isolated package",
        "generation_settings": "not controllable through Claude Code subagents; one attempt per pair, no retries",
        "parse_errors": parse_errors,
        "status": "REVISED EXPLORATORY machine labels on the same sample; machine-generated, unvalidated; not human labels"},
        indent=2))
    print(json.dumps(dict(Counter(f"{x['workload']}:{x['output_status']}:{x['classification'] or '-'}" for x in labels)), indent=2))
    print(out)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "evaluate", "package-agent", "ingest-agent", "package-revised", "ingest-revised"])
    ap.add_argument("--label", default="claude-opus-5-5")
    ap.add_argument("--variant", choices=["dev", "machine"], default="dev")
    ap.add_argument("--stage", choices=["calibration", "main"], required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--run")
    args = ap.parse_args(argv)
    return {"run": cmd_run, "evaluate": cmd_evaluate, "package-agent": cmd_package_agent,
            "ingest-agent": cmd_ingest_agent,
            "package-revised": cmd_package_revised, "ingest-revised": cmd_ingest_revised}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
