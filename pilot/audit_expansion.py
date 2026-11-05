"""Coding-audit expansion 1: 30 more coding traces under the unchanged committed methodology.

  python -m pilot.audit_expansion select      # -> config/audit/selected_expansion1.json
  python -m pilot.audit_expansion fetch       # rows -> external/audit/expansion1/raw/ (pinned-revision check)
  python -m pilot.audit_expansion normalize   # -> external/audit/expansion1/{normalized,context}/ (+ replacement rule)
  python -m pilot.audit_expansion sample      # -> config/audit/manifest_expansion1.json (once)
  python -m pilot.audit_expansion verify-packager   # new packager byte-identical to the original on original pairs
  python -m pilot.audit_expansion package     # -> external/audit/llm_judge_agent_package/expansion1_revised/<pair>/
  python -m pilot.audit_expansion ingest      # -> external/audit/machine_labels/expansion1_revised/<run>/

Rules: config/audit/expansion1_rules.json. Reuses the frozen functions of pilot.audit, pilot.audit_stage
and pilot.llm_judge unchanged; never writes any original selection, manifest, sheet, package or label file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import time
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import (CODING_DS, CODING_N, SELECTED, _get, _json, draws, normalize_coding, pairs_for, usable,
                         write_context, write_csv)
from pilot.audit_stage import derive, pair_card
from pilot.llm_judge import (AGENT_PKG, MACHINE_LABELS, REVISED_FIELDS, REVISED_FREEZE, REVISED_PROMPT, REVISED_RUBRIC,
                             check_revised_output, context_through_b, revised_card)

RULES = PROJECT_ROOT / "config/audit/expansion1_rules.json"
SEL = PROJECT_ROOT / "config/audit/selected_expansion1.json"
MAN = PROJECT_ROOT / "config/audit/manifest_expansion1.json"
EXP = PROJECT_ROOT / "external/audit/expansion1"
PKG = AGENT_PKG / "expansion1_revised"
SEL_SEED, PAIR_SEED, N_NEW, N_RESERVED = 20261102, 20261104, 30, 6
PINNED = "35455389ab51bf5e2306bfd436ef72d0f98bf882"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def instructions(r: dict) -> str:
    """Byte-for-byte the INSTRUCTIONS.md written by pilot.llm_judge.cmd_package_revised (frozen)."""
    template = REVISED_PROMPT.read_text()
    return f"""{template}
=== YOUR TASK ===
Pair `{r['pair_id']}` ({r['workload']}): call A `{r['call_a_id']}` at event [{r['call_a_event']}],
call B `{r['call_b_id']}` at event [{r['call_b_event']}].

Read, in this directory only: `rubric.md`, `card.md`, and `history_through_B.md` (read ALL of it, in
chunks if it is long; it ends with B's own event, i.e. B's message and call, and B's result is
withheld). Use nothing else: do not open any other file or directory, run no commands, do not search
the web. There are no other pairs or labels for you to consult.

Write `label.json` in this directory: exactly one JSON object as specified above, with
pair_id = "{r['pair_id']}". No other text in the file.
"""


# ------------------------------------------------------------------ selection / fetch / normalize

def cmd_select(args) -> int:
    if SEL.exists():
        raise SystemExit(f"{SEL} exists; selection is fixed")
    orig = json.loads(SELECTED.read_text())["coding"]["offsets"]
    d = draws(SEL_SEED, CODING_N, 10 + N_NEW)
    assert d[:10] == orig, "original 10 not reproduced"
    new = d[10:]
    assert not set(new) & set(orig)
    SEL.write_text(json.dumps({"rules_sha256": _sha(RULES), "resolved": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                               "python": sys.version.split()[0], "original_offsets": orig,
                               "offsets": new, "replacements": []}, indent=2))
    print(new)
    return 0


def cmd_fetch(args) -> int:
    sel = json.loads(SEL.read_text())
    live = _json(f"https://huggingface.co/api/datasets/{CODING_DS}")["sha"]
    if live != PINNED:
        raise SystemExit(f"dataset revision changed ({live}); stop")
    raw = EXP / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    log = {"fetched": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "revision_live": live, "errors": {}}
    for off in sel["offsets"] + [r["index"] for r in sel["replacements"]]:
        p = raw / f"offset{off}.json"
        if p.exists():
            continue
        url = (f"https://datasets-server.huggingface.co/rows?dataset={urllib.parse.quote(CODING_DS)}"
               f"&config=default&split=train&offset={off}&length=1")
        for attempt in range(4):  # transient HTTP errors only; not outcome-based
            try:
                p.write_bytes(_get(url))
                break
            except Exception as e:
                log["errors"].setdefault(str(off), []).append(repr(e))
                time.sleep(5 * (attempt + 1))
    (EXP / "fetch_log.json").write_text(json.dumps(log, indent=2))
    print(json.dumps(log, indent=2))
    return 0


def _norm_path(off: int) -> Path:
    return EXP / "normalized" / f"coding-o{off}.json"


def cmd_normalize(args) -> int:
    """Normalize; apply the unchanged replacement rule (next unused draws) to unusable traces."""
    sel = json.loads(SEL.read_text())
    report = {}
    (EXP / "normalized").mkdir(parents=True, exist_ok=True)
    for off in sel["offsets"] + [r["index"] for r in sel["replacements"]]:
        p = EXP / "raw" / f"offset{off}.json"
        if not p.exists():
            report[off] = "not retrieved"
            continue
        try:
            n = normalize_coding(json.loads(p.read_text()), off)
        except Exception as e:
            report[off] = f"cannot be parsed: {e!r}"
            continue
        report[off] = usable(n) or "ok"
        _norm_path(off).write_text(json.dumps(n, indent=1, ensure_ascii=False))
        write_context(n, EXP / "context" / f"{n['trace_id']}.md")
    replaced = {r["replaces"] for r in sel["replacements"]}
    bad = [o for o in sel["offsets"] if report.get(o) != "ok" and o not in replaced]
    if bad:
        used = set(sel["original_offsets"]) | set(sel["offsets"]) | {r["index"] for r in sel["replacements"]}
        pool = [x for x in draws(SEL_SEED, CODING_N, 10 + N_NEW + 50)[10 + N_NEW:] if x not in used]
        for o, new in zip(bad, pool):
            sel["replacements"].append({"replaces": o, "index": new, "reason": report[o]})
        SEL.write_text(json.dumps(sel, indent=2))
        print("replacements recorded; run fetch and normalize again:", sel["replacements"])
    (EXP / "normalize_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0


def effective_offsets(sel: dict) -> list[int]:
    """Selection order with each unusable trace replaced in place by its replacement."""
    rep = {r["replaces"]: r["index"] for r in sel["replacements"]}
    out = []
    for o in sel["offsets"]:
        while o in rep:
            o = rep[o]
        out.append(o)
    return out


# ------------------------------------------------------------------ sample / package / ingest

def cmd_sample(args) -> int:
    if MAN.exists():
        raise SystemExit(f"{MAN} exists; the sample is fixed")
    sel = json.loads(SEL.read_text())
    cfg = json.loads((PROJECT_ROOT / "config/audit/annotation_sampling.json").read_text())
    assert cfg["seed"] == PAIR_SEED and cfg["pairs_per_trace"] == 5
    traces = []
    for o in effective_offsets(sel):
        n = json.loads(_norm_path(o).read_text())
        assert usable(n) is None, o
        traces.append(n)
    ids = [t["trace_id"] for t in traces]
    reserved = random.Random(derive(PAIR_SEED, "coding", "calibration-expansion1")).sample(ids, N_RESERVED)
    rows = []
    for order, t in enumerate(traces):
        prs = pairs_for(t)
        n, kt = len(prs), min(5, len(prs))
        idx = random.Random(derive(PAIR_SEED, t["trace_id"], "pairs")).sample(range(n), kt)
        rows.append({"selection_order": order, "trace_id": t["trace_id"], "row_offset": t["source"]["row_offset"],
                     "trajectory_id": t["source"]["trajectory_id"], "instance_id": t["source"]["instance_id"],
                     "repo": t["source"]["repo"], "stage": "reserved" if t["trace_id"] in reserved else "evaluated",
                     "n_eligible_pairs": n, "k_sampled": kt, "inclusion_probability": kt / n if n else None,
                     "short_trace_all_pairs_included": n < 5, "sampled_pair_indices_draw_order": idx,
                     "sampled_pairs": [{"pair_id": prs[i]["pair_id"], "pair_index": i, "call_a_id": prs[i]["call_a_id"],
                                        "call_b_id": prs[i]["call_b_id"]} for i in sorted(idx)]})
    m = {"schema": "pilot.audit_expansion_manifest.v1", "rules_sha256": _sha(RULES),
         "sampling_config_sha256": _sha(PROJECT_ROOT / "config/audit/annotation_sampling.json"),
         "selection_sha256": _sha(SEL), "dataset": CODING_DS, "revision": PINNED,
         "seeds": {"trace_selection": SEL_SEED, "pairs": PAIR_SEED,
                   "reserved_key": [PAIR_SEED, "coding", "calibration-expansion1"]},
         "reserved_traces": reserved, "traces": rows,
         "n_pairs_evaluated": sum(r["k_sampled"] for r in rows if r["stage"] == "evaluated"),
         "n_pairs_reserved": sum(r["k_sampled"] for r in rows if r["stage"] == "reserved")}
    MAN.write_text(json.dumps(m, indent=2))
    print(json.dumps({k: m[k] for k in ("reserved_traces", "n_pairs_evaluated", "n_pairs_reserved")}, indent=1))
    return 0


def pair_rows(stage: str = "evaluated") -> list[tuple[dict, dict]]:
    m = json.loads(MAN.read_text())
    out = []
    for tr in m["traces"]:
        if tr["stage"] != stage:
            continue
        n = json.loads(_norm_path(tr["row_offset"]).read_text())
        prs = {p["pair_id"]: p for p in pairs_for(n)}
        for sp in tr["sampled_pairs"]:
            row = prs[sp["pair_id"]]
            assert (row["call_a_id"], row["call_b_id"]) == (sp["call_a_id"], sp["call_b_id"]), "pair drift"
            out.append((n, row))
    return out


def build_pair_dir(d: Path, n: dict, row: dict, ctx_md: str, stage: str, cards: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / "rubric.md").write_text(REVISED_RUBRIC.read_text())
    # as in the original pipeline: the full card is written to a cards/ file (audit_stage.cmd_packages) and
    # read back with read_text (llm_judge.cmd_package_revised), which normalizes \r\n to \n
    cards.mkdir(parents=True, exist_ok=True)
    (cards / f"{row['pair_id']}.md").write_text(pair_card(n, row, stage))
    (d / "card.md").write_text(revised_card((cards / f"{row['pair_id']}.md").read_text()))
    (d / "history_through_B.md").write_text(context_through_b(ctx_md, int(row["call_b_event"]), row["call_b_id"]))
    (d / "INSTRUCTIONS.md").write_text(instructions(row))


def cmd_verify_packager(args) -> int:
    """Rebuild original main pairs in a scratch dir with this packager and compare bytes with the original package."""
    from pilot.audit import load_norm
    m = json.loads((PROJECT_ROOT / "config/audit/annotation_sample_manifest.json").read_text())
    traces = {t["trace_id"]: t for t in load_norm("coding")}
    scratch = EXP / "_verify_packager"
    orig_root = AGENT_PKG / "main_revised"
    res = {}
    for tr in m["workloads"]["coding"]["traces"]:
        if tr["stage"] != "main":
            continue
        n = traces[tr["trace_id"]]
        prs = {p["pair_id"]: p for p in pairs_for(n)}
        ctx = (PROJECT_ROOT / f"external/audit/coding/context/{n['trace_id']}.md").read_text()
        for sp in tr["sampled_pairs"]:
            row = prs[sp["pair_id"]]
            build_pair_dir(scratch / row["pair_id"], n, row, ctx, "main", scratch / "_cards")
            res[row["pair_id"]] = {f: (scratch / row["pair_id"] / f).read_bytes() == (orig_root / row["pair_id"] / f).read_bytes()
                                   for f in ("INSTRUCTIONS.md", "rubric.md", "card.md", "history_through_B.md")}
    ok = all(all(v.values()) for v in res.values())
    (EXP / "verify_packager.json").write_text(json.dumps({"all_identical": ok, "pairs": res}, indent=1))
    print("all identical:", ok, "pairs:", len(res), [k for k, v in res.items() if not all(v.values())][:5])
    return 0 if ok else 1


def cmd_package(args) -> int:
    if not json.loads((EXP / "verify_packager.json").read_text())["all_identical"]:
        raise SystemExit("packager not verified identical to the original")
    if PKG.exists() and any(PKG.glob("*/label.json")):
        raise SystemExit(f"{PKG} already has judge outputs; refusing to overwrite")
    rows = pair_rows("evaluated")
    for n, row in rows:
        ctx = (EXP / "context" / f"{n['trace_id']}.md").read_text()
        build_pair_dir(PKG / row["pair_id"], n, row, ctx, "main", EXP / "cards")
    h = hashlib.sha256()
    for f in sorted(PKG.glob("*/*.md")):
        h.update(str(f.relative_to(PKG)).encode() + f.read_bytes())
    (EXP / "package.json").write_text(json.dumps({"n_pairs": len(rows), "content_sha256": h.hexdigest(),
                                                  "pairs": [r["pair_id"] for _, r in rows]}, indent=1))
    print(len(rows), PKG, h.hexdigest())
    return 0


def cmd_ingest(args) -> int:
    rows = [r for _, r in pair_rows("evaluated")]
    run_id = time.strftime("%Y%m%d-%H%M%S") + "_claude-opus-5-5"
    out = MACHINE_LABELS / "expansion1_revised" / run_id
    out.mkdir(parents=True, exist_ok=True)
    labels, raw, parse_errors = [], {}, {}
    for row in rows:
        pid = row["pair_id"]
        f = PKG / pid / "label.json"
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
        labels.append({"pair_id": pid, "workload": "coding", "trace_id": row["trace_id"],
                       "label_source": "llm:claude-opus-5-5", "output_status": "valid" if not errs else "invalid",
                       "errors": "; ".join(errs), **{k: lab.get(k, "") for k in REVISED_FIELDS},
                       "rationale": lab.get("rationale", ""), "cited_events": json.dumps(lab.get("cited_events", []))})
    write_csv(out / "labels_NOT_HUMAN.csv", labels,
              ["pair_id", "workload", "trace_id", "label_source", "output_status", "errors", *REVISED_FIELDS,
               "rationale", "cited_events"])
    (out / "raw_outputs.json").write_text(json.dumps(raw, indent=1))
    (out / "run_config.json").write_text(json.dumps({
        "variant": "revised (expansion1)", "prompt_sha256": _sha(REVISED_PROMPT), "rubric_sha256": _sha(REVISED_RUBRIC),
        "freeze": json.loads(REVISED_FREEZE.read_text()), "rules_sha256": _sha(RULES), "manifest_sha256": _sha(MAN),
        "package": json.loads((EXP / "package.json").read_text())["content_sha256"], "run_id": run_id,
        "how": "fresh Claude Code general-purpose subagents (model=opus), ONE PER PAIR, isolated package",
        "generation_settings": "not controllable through Claude Code subagents; one attempt per pair, no retries",
        "parse_errors": parse_errors,
        "status": "machine-generated, unvalidated; not human labels"}, indent=2))
    print(json.dumps(dict(Counter(f"{x['output_status']}:{x['classification'] or '-'}" for x in labels)), indent=1))
    print(out)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["select", "fetch", "normalize", "sample", "verify-packager", "package", "ingest"])
    a = ap.parse_args(argv)
    return {"select": cmd_select, "fetch": cmd_fetch, "normalize": cmd_normalize, "sample": cmd_sample,
            "verify-packager": cmd_verify_packager, "package": cmd_package, "ingest": cmd_ingest}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
