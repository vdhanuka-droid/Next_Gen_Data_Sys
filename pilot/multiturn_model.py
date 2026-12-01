#!/usr/bin/env python3
"""Modeled multi-turn speculation estimate over the 392 offline coding traces.

MODELED, NOT MEASURED. No tool is executed and no agent is run. Every second reported here is
the product of a trace's text and a duration table built from this project's own measurements
(config/audit/multiturn_model_rules.json). The traces themselves carry no timestamps
(`timing.available: false`), which is why this is an estimate and not a measurement.

Model, per trace, at every decision point of the frozen rule:
  thinking window = that assistant turn's output tokens / generation rate (tokens per second)
  tool time       = the duration class of the call it issues
  (a) oracle      = every call launched at the start of the thinking window before it, but only
                    if all of its argument strings already existed then; saving = min(think, tool)
  (b) predictor   = repeat-last-command and output-copy; only exact AND usable hits save;
                    misses cost zero, which is the cancel-on-mismatch result
"""
import argparse
import json
import re
import statistics
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pilot.predict_next_call import (NO_CALL, READ_ONLY_BASH, available, load as load92,  # noqa: E402
                                     norm_args, population, read_only, tool_type)
from pilot.predict_followup import enrich, predict_repeat_last  # noqa: E402
from pilot.predict_next_call import predict_output_copy  # noqa: E402
from pilot.open_arm import SELO, effective, load as load300  # noqa: E402

RULES = PROJECT_ROOT / "config/audit/multiturn_model_rules.json"
OUT = PROJECT_ROOT / "reports/multiturn_model"

SPLIT_RE = re.compile(r"&&|\|\||;|\|")
PYTEST_RE = re.compile(r"(?:^|\s)(?:python[0-9.]*\s+-m\s+)?(?:pytest|py\.test)(?:\s|$)")
UNITTEST_RE = re.compile(r"(?:^|\s)python[0-9.]*\s+-m\s+unittest(?:\s|$)")
PYC_RE = re.compile(r"(?:^|\s)python[0-9.]*\s+-c(?:\s|$)")
WRITE_TYPES = {"str_replace_editor:create", "str_replace_editor:str_replace",
               "str_replace_editor:insert", "str_replace_editor:undo_edit"}

# cost order, cheapest first; a compound command takes the most expensive class it contains
BASH_ORDER = ["quick_shell", "python_c", "pytest_single_file", "pytest_suite"]


def sub_class(seg: str):
    """Duration class of one simple command, or None if unrecognized."""
    seg = seg.strip()
    if not seg:
        return None
    toks = seg.split()
    if toks[0] == "cd":
        return "quick_shell" if len(toks) <= 2 else None
    if PYTEST_RE.search(seg) or UNITTEST_RE.search(seg):
        targets = [t for t in toks
                   if not t.startswith("-")
                   and t not in ("pytest", "py.test", "unittest")
                   and not re.fullmatch(r"python[0-9.]*", t)]
        files = [t for t in targets if ".py" in t]
        # one .py target (optionally ::Class::test) and nothing else selected -> single file
        if len(targets) == 1 and len(files) == 1:
            return "pytest_single_file"
        return "pytest_suite"
    if PYC_RE.search(seg):
        return "python_c"
    if toks[0] in READ_ONLY_BASH:
        return "quick_shell"
    return None


def bash_class(cmd: str) -> str:
    """Class of a (possibly compound) shell command.

    Every part must be recognized. If any part is not - `python reproduce.py`, `make`, an
    interrupt - the whole command is 'other', so an unknown cost can never hide behind a
    recognized `cd`. Otherwise the command takes the most expensive class any part matches.
    """
    parts = [s for s in SPLIT_RE.split(cmd) if s.strip()]
    if not parts:
        return "other"
    found = [sub_class(s) for s in parts]
    if any(c is None for c in found):
        return "other"
    return max(found, key=BASH_ORDER.index)


def call_class(ttype: str, args: dict) -> str:
    if ttype == "str_replace_editor:view":
        return "editor_view"
    if ttype in WRITE_TYPES:
        return "editor_write"
    if ttype == "execute_bash":
        return bash_class(json.loads(norm_args(args)).get("command", "") or "")
    if ttype in ("think", "finish", "task_tracker", NO_CALL):
        return "no_execution"
    return "other"


def traces() -> list[tuple[str, dict]]:
    ids92 = population()
    ids300 = [f"coding-o{o}" for o in effective(json.loads(SELO.read_text()))]
    assert not (set(ids92) & set(ids300)), "populations overlap"
    out = [(t, load92(t)) for t in ids92] + [(t, load300(t)) for t in ids300]
    return out


def turn_output(ev: dict, calls: dict) -> str:
    """Everything the model generated on this turn: its text plus the tool call it emitted."""
    out = ev.get("text") or ""
    for cid in (ev.get("call_ids") or []):
        c = calls[cid]
        out += "\n" + c["tool_name"] + " " + json.dumps(c["arguments"], ensure_ascii=False)
    return out


def model_trace(n: dict, rules: dict, level: str, rate: float) -> dict:
    """One trace at one grid point. Every number here is modeled."""
    tbl = {k: v[level] for k, v in rules["duration_table"]["classes"].items()}
    cpt = rules["token_calibration"]["chars_per_token_pooled"]
    calls = {c["call_id"]: c for c in n["tool_calls"]}

    think_by_idx, baseline_think, baseline_tool = {}, 0.0, 0.0
    by_class = {k: 0 for k in tbl}
    other_shapes: dict[str, int] = {}
    for ev in n["events"]:
        if ev["role"] == "assistant":
            t = len(turn_output(ev, calls)) / cpt / rate
            think_by_idx[ev["idx"]] = t
            baseline_think += t
    for c in n["tool_calls"]:
        tt = tool_type(c)
        cl = call_class(tt, c["arguments"])
        baseline_tool += tbl[cl]
        by_class[cl] += 1
        if cl == "other":
            cmd = json.loads(norm_args(c["arguments"])).get("command", "") if tt == "execute_bash" else tt
            shape = " ".join(str(cmd).split()[:2])[:40] or tt
            other_shapes[shape] = other_shapes.get(shape, 0) + 1
    baseline = baseline_think + baseline_tool

    pts = enrich(n)
    windows = oracle = oracle_ro = pred_rep = pred_copy = 0.0
    oracle_unc = oracle_unc_ro = 0.0
    n_windows = n_oracle = n_oracle_ro = n_rep = n_copy = 0
    n_unc_ro = 0
    other_tool_s = other_oracle = other_unc = 0.0
    for p in pts:
        if p["target_type"] == NO_CALL:
            continue
        cl = call_class(p["target_type"], p["target_args"])
        T, W = tbl[cl], think_by_idx.get(p["event"], 0.0)
        n_windows += 1
        windows += W
        if cl == "other":
            other_tool_s += T
        # amendment 1: the unconstrained upper bound - every call overlapped with its own
        # thinking window, with no availability test. Supplementary, never the headline.
        oracle_unc += min(W, T)
        if cl == "other":
            other_unc += min(W, T)
        if read_only(p["target_type"], p["target_args"]):
            oracle_unc_ro += min(W, T)
            n_unc_ro += 1
        if available(p["target_args"], p["chunks"], p["ws_root"]):
            oracle += min(W, T)
            n_oracle += 1
            if cl == "other":
                other_oracle += min(W, T)
            # the safe subset: an oracle that refuses to launch anything but a read-only call
            if read_only(p["target_type"], p["target_args"]):
                oracle_ro += min(W, T)
                n_oracle_ro += 1
        for predict, bucket in ((predict_repeat_last, "rep"), (predict_output_copy, "copy")):
            g = predict(p)
            if g is None:
                continue
            gt, ga = g
            if gt != p["target_type"] or norm_args(ga) != p["target_norm"]:
                continue
            if not (read_only(gt, ga) and available(ga, p["chunks"], p["ws_root"])):
                continue
            if bucket == "rep":
                pred_rep += min(W, T); n_rep += 1
            else:
                pred_copy += min(W, T); n_copy += 1

    return {"trace_id": n["trace_id"], "level": level, "rate_tok_s": rate,
            "modeled_baseline_s": baseline, "modeled_think_s": baseline_think,
            "modeled_tool_s": baseline_tool, "n_calls": len(n["tool_calls"]),
            "calls_by_class": by_class, "n_windows": n_windows, "window_s_total": windows,
            "oracle_saving_s": oracle, "n_oracle_launches": n_oracle,
            "oracle_readonly_saving_s": oracle_ro, "n_oracle_readonly_launches": n_oracle_ro,
            "oracle_unconstrained_saving_s": oracle_unc,
            "oracle_unconstrained_readonly_saving_s": oracle_unc_ro,
            "n_oracle_unconstrained_readonly_launches": n_unc_ro,
            "predictor_repeat_last_s": pred_rep, "n_hits_repeat_last": n_rep,
            "predictor_output_copy_s": pred_copy, "n_hits_output_copy": n_copy,
            "predictor_saving_s": pred_rep + pred_copy, "n_hits_total": n_rep + n_copy,
            "other_class_tool_s": other_tool_s, "other_class_oracle_s": other_oracle,
            "other_class_unconstrained_oracle_s": other_unc,
            "other_shapes": other_shapes}


def run(rules: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    pop = traces()
    grid, summary = rules["sensitivity_grid"], []
    per_trace_mid = []
    for level in grid["duration_levels"]:
        for rate in grid["tokens_per_s"]:
            rows = [model_trace(n, rules, level, rate) for _, n in pop]
            if level == grid["headline"]["duration_level"] and rate == grid["headline"]["tokens_per_s"]:
                per_trace_mid = rows
            tot_b = sum(r["modeled_baseline_s"] for r in rows)
            tot_o = sum(r["oracle_saving_s"] for r in rows)
            tot_p = sum(r["predictor_saving_s"] for r in rows)
            summary.append({
                "duration_level": level, "tokens_per_s": rate, "n_traces": len(rows),
                "modeled_baseline_s_total": tot_b,
                "modeled_think_s_total": sum(r["modeled_think_s"] for r in rows),
                "modeled_tool_s_total": sum(r["modeled_tool_s"] for r in rows),
                "oracle_saving_s_total": tot_o, "oracle_share": tot_o / tot_b if tot_b else None,
                "oracle_readonly_saving_s_total": sum(r["oracle_readonly_saving_s"] for r in rows),
                "oracle_readonly_share": sum(r["oracle_readonly_saving_s"] for r in rows) / tot_b if tot_b else None,
                "n_oracle_readonly_launches_total": sum(r["n_oracle_readonly_launches"] for r in rows),
                "oracle_unconstrained_saving_s_total": sum(r["oracle_unconstrained_saving_s"] for r in rows),
                "oracle_unconstrained_share": sum(r["oracle_unconstrained_saving_s"] for r in rows) / tot_b if tot_b else None,
                "oracle_unconstrained_readonly_saving_s_total": sum(r["oracle_unconstrained_readonly_saving_s"] for r in rows),
                "oracle_unconstrained_readonly_share": sum(r["oracle_unconstrained_readonly_saving_s"] for r in rows) / tot_b if tot_b else None,
                "n_oracle_unconstrained_readonly_launches_total": sum(r["n_oracle_unconstrained_readonly_launches"] for r in rows),
                "predictor_saving_s_total": tot_p, "predictor_share": tot_p / tot_b if tot_b else None,
                "predictor_repeat_last_s_total": sum(r["predictor_repeat_last_s"] for r in rows),
                "predictor_output_copy_s_total": sum(r["predictor_output_copy_s"] for r in rows),
                "n_windows_total": sum(r["n_windows"] for r in rows),
                "n_oracle_launches_total": sum(r["n_oracle_launches"] for r in rows),
                "n_hits_repeat_last_total": sum(r["n_hits_repeat_last"] for r in rows),
                "n_hits_output_copy_total": sum(r["n_hits_output_copy"] for r in rows),
                "per_trace_oracle_share_median": statistics.median(
                    [r["oracle_saving_s"] / r["modeled_baseline_s"] for r in rows if r["modeled_baseline_s"]]),
                "per_trace_predictor_share_median": statistics.median(
                    [r["predictor_saving_s"] / r["modeled_baseline_s"] for r in rows if r["modeled_baseline_s"]]),
                "other_class_tool_s_total": sum(r["other_class_tool_s"] for r in rows),
                "other_class_oracle_s_total": sum(r["other_class_oracle_s"] for r in rows),
                "other_class_unconstrained_oracle_s_total": sum(r["other_class_unconstrained_oracle_s"] for r in rows),
            })
    calls_by_class, other_shapes = {}, {}
    for r in per_trace_mid:
        for k, v in r["calls_by_class"].items():
            calls_by_class[k] = calls_by_class.get(k, 0) + v
        for k, v in r["other_shapes"].items():
            other_shapes[k] = other_shapes.get(k, 0) + v
    res = {"status": "MODELED - no tool executed, no agent run, no latency measured",
           "rules": rules["name"], "n_traces": len(pop), "calls_by_class": calls_by_class,
           "headline": grid["headline"], "grid": summary,
           "other_class_shapes_top": dict(sorted(other_shapes.items(), key=lambda kv: -kv[1])[:25])}
    (out_dir / "per_trace.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in per_trace_mid))
    (out_dir / "summary.json").write_text(json.dumps(res, indent=1))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)
    rules = json.loads(RULES.read_text())
    res = run(rules, Path(a.out))
    h = res["headline"]
    print(f"MODELED estimate over {res['n_traces']} traces. No tool executed.")
    print(f"calls by duration class: {res['calls_by_class']}")
    print(f"\n{'level':8s} {'tok/s':>6s} {'baseline_s':>12s} {'committed':>11s} {'cmtd%':>7s} "
          f"{'uncons':>10s} {'unc%':>7s} {'unc_RO':>9s} {'uncRO%':>7s} {'pred_s':>8s} {'pred%':>7s}")
    for g in res["grid"]:
        mark = " <-" if (g["duration_level"] == h["duration_level"]
                         and g["tokens_per_s"] == h["tokens_per_s"]) else ""
        print(f"{g['duration_level']:8s} {g['tokens_per_s']:6.2f} {g['modeled_baseline_s_total']:12.0f} "
              f"{g['oracle_saving_s_total']:11.0f} {100*g['oracle_share']:6.2f}% "
              f"{g['oracle_unconstrained_saving_s_total']:10.0f} {100*g['oracle_unconstrained_share']:6.2f}% "
              f"{g['oracle_unconstrained_readonly_saving_s_total']:9.0f} "
              f"{100*g['oracle_unconstrained_readonly_share']:6.2f}% "
              f"{g['predictor_saving_s_total']:8.2f} {100*g['predictor_share']:6.3f}%{mark}")
    print("\ncommitted oracle = the pre-registered rule (arguments-available test).")
    print("uncons / unc_RO  = amendment 1, supplementary upper bounds, added after the committed")
    print("                   oracle proved degenerate. Not the headline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
