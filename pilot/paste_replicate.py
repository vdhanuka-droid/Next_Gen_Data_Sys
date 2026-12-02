"""Replication of PASTE's prediction method and metrics on our traces.

Plan and every threshold: config/audit/paste_replication_rules.json, committed before this file.
Paper: arXiv:2603.18897v3, Section 4.1 (Pattern Analyzer) and Section 6.7 (Pattern Prediction Accuracy).

  python -m pilot.paste_replicate wiki-split      # -> config/wiki/paste_split.json (before any fitting)
  python -m pilot.paste_replicate run             # -> reports/paste/report.json

Offline only. No model is run, no tool is executed, nothing is speculated. Every number is a
prediction-quality number. This is not a latency measurement and is not a speedup result.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit_stage import derive
from pilot.predict_next_call import (NO_CALL, PATH_RE, WS_ROOT_RE, available, cost_tag, load,
                                     norm_args, population, read_only, tool_type)
from pilot.open_arm import SELO, effective, load as load300

RULES = PROJECT_ROOT / "config/audit/paste_replication_rules.json"
SPLIT92 = PROJECT_ROOT / "config/audit/prediction_split.json"
WIKI_SPLIT = PROJECT_ROOT / "config/wiki/paste_split.json"
WIKI_RUNS = PROJECT_ROOT / "external/wiki/runs/step2"
OUT = PROJECT_ROOT / "reports/paste"

WIKI_SEED, WIKI_TRAIN_FRACTION = 20261201, 0.70
EXIT_RE = re.compile(r"\[Command finished with exit code (-?\d+)\]")

# ---- thresholds, copied from the committed plan; asserted against it at run time -------------
CONTEXT_LENGTHS = (1, 2, 3)
MIN_CONTEXT_SUPPORT = 5
MIN_TOOL_CONFIDENCE = 0.10
MIN_MAPPER_SUPPORT = 5
MIN_MAPPER_ACCURACY = 0.10
BUDGET = 3

SLOT_KEY = {"wiki_open": "title",
            **{f"str_replace_editor:{c}": "path"
               for c in ("view", "create", "str_replace", "insert", "undo_edit")}}
MAPPERS = ("copy_last_call", "indexed0", "indexed1", "indexed2",
           "field_from_earlier_call", "constant")


# ------------------------------------------------------------------ status (event signature)

def coding_status(call: Optional[dict]) -> str:
    if call is None:
        return "na"
    out = call.get("output") or ""
    if call["tool_name"] == "execute_bash":
        m = EXIT_RE.findall(out)
        if not m:
            return "unknown"
        return "ok" if m[-1] == "0" else "fail"
    if call["tool_name"] == "str_replace_editor":
        return "fail" if out.lstrip().startswith("ERROR") else "ok"
    return "ok"


def wiki_status(call: dict) -> str:
    if call["tool"] == "wiki_search":
        return "ok" if call.get("http_status") == 200 and (call.get("search_titles") or []) else "fail"
    return "ok" if (call.get("http_status") == 200 and not call.get("missing")
                    and (call.get("text_full_chars") or 0) > 0) else "fail"


# ------------------------------------------------------------------ payload item extraction

def coding_items(text: str, ws_root: Optional[str]) -> list[str]:
    """Every file path in a tool output, in order, deduplicated. Generalizes the frozen first_path()."""
    out: list[str] = []
    for m in PATH_RE.finditer(text or ""):
        p = m.group(1)
        if "://" in p or p.startswith("http"):
            continue
        p = re.sub(r":\d+$", "", p).rstrip(".,:;)")
        if "." not in p.rsplit("/", 1)[-1]:
            continue
        if not p.startswith("/"):
            if not ws_root:
                continue
            p = f"{ws_root}/{p}"
        p = re.sub(r"/{2,}", "/", p).rstrip("/")
        if p not in out:
            out.append(p)
    return out


# ------------------------------------------------------------------ decision points

def coding_points(n: dict) -> list[dict]:
    calls = {c["call_id"]: c for c in n["tool_calls"]}
    chunks: list[str] = []
    ws_root: Optional[str] = None
    sig: list[tuple[str, str]] = []
    last_out = ""
    earlier: list[tuple[str, dict]] = []
    issued: list[dict] = []
    pts = []
    for ev in n["events"]:
        if ev["role"] == "assistant" and sig:
            target = calls.get((ev.get("call_ids") or [None])[0])
            pts.append({
                "workload": "coding", "unit_id": n["trace_id"], "event": ev["idx"],
                "sig": list(sig), "chunks": list(chunks), "ws_root": ws_root,
                "items": coding_items(last_out, ws_root), "earlier": list(earlier),
                "target_type": tool_type(target),
                "target_norm": norm_args(target["arguments"]) if target else norm_args({}),
                "cost": cost_tag(tool_type(target), target["arguments"] if target else {}),
                "in_progress": [c["call_id"] for c in issued
                                if c["result_event"] is None or c["result_event"] >= ev["idx"]],
            })
        txt = ev.get("text") or ""
        if txt:
            chunks.append(txt)
            if ws_root is None:
                m = WS_ROOT_RE.search(txt)
                if m:
                    ws_root = m.group(0)
        if ev["role"] == "assistant":
            for cid in (ev.get("call_ids") or []):
                c = calls[cid]
                issued.append(c)
                earlier.append((tool_type(c), dict(c["arguments"])))
                if ws_root is None:
                    m = WS_ROOT_RE.search(json.dumps(c["arguments"]))
                    if m:
                        ws_root = m.group(0)
        if ev["role"] == "tool":
            c = calls.get(ev.get("call_id"))
            sig.append((tool_type(c), coding_status(c)))
            last_out = txt
    return pts


def wiki_points(ep: dict) -> list[dict]:
    """One point per model request that follows a tool result: every call after the first, plus
    the final answer (target NO_CALL). The log stores search titles but not page body text."""
    chunks = [ep["question"]]
    sig: list[tuple[str, str]] = []
    items: list[str] = []
    earlier: list[tuple[str, dict]] = []
    pts = []
    calls = ep["calls"]
    for i in range(len(calls) + 1):
        if sig:
            tgt = calls[i] if i < len(calls) else None
            pts.append({
                "workload": "wiki", "unit_id": ep["id"], "event": i,
                "sig": list(sig), "chunks": list(chunks), "ws_root": None,
                "items": list(items), "earlier": list(earlier),
                "target_type": tgt["tool"] if tgt else NO_CALL,
                "target_norm": norm_args(tgt["arguments"]) if tgt else norm_args({}),
                "cost": tgt["tool"] if tgt else NO_CALL,
                "in_progress": [],
            })
        if i >= len(calls):
            break
        c = calls[i]
        earlier.append((c["tool"], dict(c["arguments"])))
        chunks.append(json.dumps(c["arguments"], ensure_ascii=False))
        sig.append((c["tool"], wiki_status(c)))
        if c["tool"] == "wiki_search":
            titles = list(c.get("search_titles") or [])
            items = titles
            chunks.append("\n".join(titles))
        elif c.get("title_resolved"):
            chunks.append(c["title_resolved"])
    return pts


# ------------------------------------------------------------------ mappers

def apply_mapper(mid: str, p: dict, ttype: str, skeleton: dict) -> Optional[dict]:
    if mid == "copy_last_call":
        for t, a in reversed(p["earlier"]):
            if t == ttype:
                return dict(a)
        return None
    if mid.startswith("indexed"):
        key = SLOT_KEY.get(ttype)
        if key is None:
            return None
        i = int(mid[-1])
        if i >= len(p["items"]):
            return None
        out = dict(skeleton)
        out[key] = p["items"][i]
        return out
    if mid == "field_from_earlier_call":
        out = {}
        for k in skeleton:
            v = None
            for _, a in reversed(p["earlier"]):
                if k in a and isinstance(a[k], str) and a[k]:
                    v = a[k]
                    break
            if v is None:
                return None
            out[k] = v
        return out
    if mid == "constant":
        return dict(skeleton)
    raise AssertionError(mid)


# ------------------------------------------------------------------ mining

def contexts(sig: list[tuple[str, str]]) -> list[tuple]:
    """Longest first."""
    return [tuple(sig[-L:]) for L in sorted(CONTEXT_LENGTHS, reverse=True) if len(sig) >= L]


def mine(train: list[dict]) -> dict:
    by_ctx: dict[tuple, Counter] = defaultdict(Counter)
    occ: dict[tuple, list[dict]] = defaultdict(list)
    for p in train:
        for ctx in contexts(p["sig"]):
            by_ctx[ctx][p["target_type"]] += 1
            occ[(ctx, p["target_type"])].append(p)

    pool: dict[tuple, list[dict]] = {}
    for ctx, counts in by_ctx.items():
        total = sum(counts.values())
        if total < MIN_CONTEXT_SUPPORT:
            continue
        cands = []
        for ttype, n in counts.items():
            conf = n / total
            if conf < MIN_TOOL_CONFIDENCE:
                continue
            pts = occ[(ctx, ttype)]
            skeleton = json.loads(Counter(q["target_norm"] for q in pts).most_common(1)[0][0])
            best = None
            for mid in MAPPERS:
                fires = hits = 0
                for q in pts:
                    a = apply_mapper(mid, q, ttype, skeleton)
                    if a is None:
                        continue
                    fires += 1
                    if norm_args(a) == q["target_norm"]:
                        hits += 1
                if fires < MIN_MAPPER_SUPPORT:
                    continue
                acc = hits / fires
                if acc < MIN_MAPPER_ACCURACY:
                    continue
                if best is None or acc > best[1]:
                    best = (mid, acc)
            if best is None:
                continue
            cands.append({"tool": ttype, "conf": conf, "mapper": best[0], "mapper_acc": best[1],
                          "skeleton": skeleton, "score": conf * best[1], "support": n})
        if cands:
            pool[ctx] = sorted(cands, key=lambda c: (-c["score"], MAPPERS.index(c["mapper"]), c["tool"]))
    return pool


def predict(p: dict, pool: dict) -> list[tuple[str, dict]]:
    """Longest matching suffix wins; only fully instantiated candidates are emitted."""
    for ctx in contexts(p["sig"]):
        cands = pool.get(ctx)
        if not cands:
            continue
        out = []
        for c in cands:
            a = apply_mapper(c["mapper"], p, c["tool"], c["skeleton"])
            if a is None:
                continue
            out.append((c["tool"], a))
            if len(out) == BUDGET:
                break
        return out
    return []


# ------------------------------------------------------------------ scoring

def usable(p: dict, ttype: str, args: dict) -> bool:
    if p["in_progress"]:
        return False
    if p["workload"] == "wiki":
        if ttype not in ("wiki_search", "wiki_open"):
            return False
        return available(args, p["chunks"], None)
    return read_only(ttype, args) and available(args, p["chunks"], p["ws_root"])


def score(points: list[dict], pool: dict) -> dict:
    rows = []
    for p in points:
        t0 = time.perf_counter()
        cands = predict(p, pool)
        dt = time.perf_counter() - t0
        types = [t for t, _ in cands]
        exacts = [t == p["target_type"] and norm_args(a) == p["target_norm"] for t, a in cands]
        rows.append({
            "unit_id": p["unit_id"], "cost": p["cost"], "target_type": p["target_type"],
            "covered": bool(cands), "n_cands": len(cands),
            "top1_type": bool(cands) and types[0] == p["target_type"],
            "top3_type": p["target_type"] in types,
            "exact1": bool(exacts) and exacts[0],
            "exact3": any(exacts),
            "usable1": bool(cands) and usable(p, cands[0][0], cands[0][1]),
            "pred_s": dt,
        })
    return {"rows": rows, "overall": agg(rows), "by_cost": {k: agg([r for r in rows if r["cost"] == k])
                                                            for k in sorted({r["cost"] for r in rows})}}


def agg(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    cov = [r for r in rows if r["covered"]]
    def f(key, denom):
        return (sum(1 for r in denom if r[key]) / len(denom)) if denom else None
    return {
        "n": n, "n_covered": len(cov), "coverage": len(cov) / n,
        "top1_tool_accuracy_all": f("top1_type", rows),
        "top1_tool_accuracy_covered": f("top1_type", cov),
        "top3_tool_recall_all": f("top3_type", rows),
        "top3_tool_recall_covered": f("top3_type", cov),
        "hit_rate_tool_all": f("top3_type", rows),
        "hit_rate_exact_all": f("exact3", rows),
        "hit_rate_exact_covered": f("exact3", cov),
        "exact_call_accuracy_top1_all": f("exact1", rows),
        "exact_call_accuracy_top3_all": f("exact3", rows),
        "usable_rate_of_emitted": f("usable1", cov),
        "usable_and_exact_top1_all": (sum(1 for r in rows if r["usable1"] and r["exact1"]) / n),
        "mean_prediction_time_ms": 1000 * statistics.mean(r["pred_s"] for r in rows),
        "median_prediction_time_ms": 1000 * statistics.median(r["pred_s"] for r in rows),
    }


# ------------------------------------------------------------------ data loading

def coding_92_points() -> tuple[list[dict], list[dict]]:
    sp = json.loads(SPLIT92.read_text())
    tr = [q for t in sp["train"] for q in coding_points(load(t))]
    te = [q for t in sp["test"] for q in coding_points(load(t))]
    return tr, te


def coding_300_points() -> list[dict]:
    ids92 = set(population())
    ids = [f"coding-o{o}" for o in effective(json.loads(SELO.read_text()))]
    assert not (set(ids) & ids92), "held-out set overlaps the fitting population"
    return [q for t in ids for q in coding_points(load300(t))]


def wiki_episodes() -> list[dict]:
    return [json.loads(f.read_text()) for f in sorted(WIKI_RUNS.glob("q*_*.json"))]


def cmd_wiki_split(args) -> int:
    if WIKI_SPLIT.exists():
        raise SystemExit(f"{WIKI_SPLIT} exists; the split is fixed")
    eps = wiki_episodes()
    qs = sorted({e["draw_rank"] for e in eps})
    sh = list(qs)
    random.Random(derive(WIKI_SEED, "wiki", "paste-split")).shuffle(sh)
    k = int(len(sh) * WIKI_TRAIN_FRACTION)
    WIKI_SPLIT.parent.mkdir(parents=True, exist_ok=True)
    WIKI_SPLIT.write_text(json.dumps({
        "resolved": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "python": sys.version.split()[0],
        "seed": WIKI_SEED, "derive_key": ["wiki", "paste-split"],
        "unit": "question (draw_rank); both conditions of a question stay on the same side",
        "n_episodes": len(eps), "n_questions": len(qs), "train_fraction": WIKI_TRAIN_FRACTION,
        "train": sorted(sh[:k]), "test": sorted(sh[k:])}, indent=2) + "\n")
    print(f"{len(qs)} questions ({len(eps)} episodes) -> train {k}, test {len(sh) - k}")
    return 0


def wiki_split_points() -> tuple[list[dict], list[dict]]:
    sp = json.loads(WIKI_SPLIT.read_text())
    tr_q, te_q = set(sp["train"]), set(sp["test"])
    tr, te = [], []
    for e in wiki_episodes():
        (tr if e["draw_rank"] in tr_q else te).extend(wiki_points(e))
        assert e["draw_rank"] in tr_q or e["draw_rank"] in te_q
    return tr, te


# ------------------------------------------------------------------ run

def cmd_run(args) -> int:
    plan = json.loads(RULES.read_text())
    pr = plan["predictor"]
    assert tuple(pr["mining"]["context_lengths"]) == CONTEXT_LENGTHS
    assert pr["mining"]["min_context_support"] == MIN_CONTEXT_SUPPORT
    assert pr["mining"]["min_tool_confidence"] == MIN_TOOL_CONFIDENCE
    assert pr["argument_mappers"]["min_mapper_support"] == MIN_MAPPER_SUPPORT
    assert pr["argument_mappers"]["min_mapper_accuracy"] == MIN_MAPPER_ACCURACY

    OUT.mkdir(parents=True, exist_ok=True)
    rep: dict = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "python": sys.version.split()[0],
                 "paper": plan["paper"]["arxiv_id"] + plan["paper"]["version_used"],
                 "thresholds": {"context_lengths": list(CONTEXT_LENGTHS),
                                "min_context_support": MIN_CONTEXT_SUPPORT,
                                "min_tool_confidence": MIN_TOOL_CONFIDENCE,
                                "min_mapper_support": MIN_MAPPER_SUPPORT,
                                "min_mapper_accuracy": MIN_MAPPER_ACCURACY, "budget": BUDGET},
                 "label": "machine-computed, unvalidated; prediction quality only, not a latency result",
                 "workloads": {}}

    t0 = time.perf_counter()
    c_tr, c_te = coding_92_points()
    t_load = time.perf_counter() - t0
    t0 = time.perf_counter()
    c_pool = mine(c_tr)
    t_mine = time.perf_counter() - t0
    rep["coding_fit"] = {"n_train_points": len(c_tr), "n_test_points": len(c_te),
                         "n_contexts_in_pool": len(c_pool),
                         "n_patterns": sum(len(v) for v in c_pool.values()),
                         "mining_seconds": t_mine, "loading_seconds": t_load,
                         "mapper_counts": dict(Counter(c["mapper"] for v in c_pool.values() for c in v))}
    rep["workloads"]["coding_92_test"] = score(c_te, c_pool)
    rep["workloads"]["coding_300_heldout"] = score(coding_300_points(), c_pool)

    w_tr, w_te = wiki_split_points()
    t0 = time.perf_counter()
    w_pool = mine(w_tr)
    rep["wiki_fit"] = {"n_train_points": len(w_tr), "n_test_points": len(w_te),
                       "n_contexts_in_pool": len(w_pool),
                       "n_patterns": sum(len(v) for v in w_pool.values()),
                       "mining_seconds": time.perf_counter() - t0,
                       "mapper_counts": dict(Counter(c["mapper"] for v in w_pool.values() for c in v))}
    rep["workloads"]["wikipedia_test"] = score(w_te, w_pool)

    slim = {k: {"overall": v["overall"], "by_cost": v["by_cost"]} for k, v in rep["workloads"].items()}
    (OUT / "report.json").write_text(json.dumps({**rep, "workloads": slim}, indent=1) + "\n")
    (OUT / "rows.json").write_text(json.dumps(
        {k: v["rows"] for k, v in rep["workloads"].items()}, indent=0) + "\n")

    for name, v in rep["workloads"].items():
        o = v["overall"]
        print(f"\n=== {name}  n={o['n']} ===")
        print(f"  coverage                   {o['coverage']:.3f}  ({o['n_covered']})")
        print(f"  top-1 tool accuracy        {o['top1_tool_accuracy_all']:.3f} over all points")
        print(f"  top-3 tool recall          {o['top3_tool_recall_all']:.3f} over all points")
        print(f"  overall hit rate (tool)    {o['hit_rate_tool_all']:.3f}  budget {BUDGET}")
        print(f"  overall hit rate (exact)   {o['hit_rate_exact_all']:.3f}  budget {BUDGET}")
        print(f"  exact-call top-1           {o['exact_call_accuracy_top1_all']:.4f}")
        print(f"  exact-call top-3           {o['exact_call_accuracy_top3_all']:.4f}")
        ur = o['usable_rate_of_emitted']
        print(f"  usable rate of emitted     {ur:.3f}" if ur is not None else "  usable rate     n/a")
        print(f"  mean prediction time       {o['mean_prediction_time_ms']:.4f} ms")
        for ck, cv in v["by_cost"].items():
            if cv["n"]:
                print(f"    {ck:12s} n={cv['n']:5d} top1 {cv['top1_tool_accuracy_all']:.3f}  "
                      f"top3 {cv['top3_tool_recall_all']:.3f}  "
                      f"exact1 {cv['exact_call_accuracy_top1_all']:.4f}  "
                      f"exact3 {cv['exact_call_accuracy_top3_all']:.4f}")
    print(f"\nwrote {OUT/'report.json'}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("wiki-split").set_defaults(fn=cmd_wiki_split)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
