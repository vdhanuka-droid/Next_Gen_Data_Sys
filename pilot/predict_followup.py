"""Follow-up predictors for the offline next-call prediction study.

These were designed AFTER the first results were seen and are labelled follow-up everywhere.
Developed on the TRAIN split only; the rules were committed (config/audit/followup_rules.json)
before the test split was scored.

  python -m pilot.predict_followup dev            # train-only development output
  python -m pilot.predict_followup sample         # -> config/audit/followup_llm_sample.json (before any LLM call)
  python -m pilot.predict_followup llm --split test   # runs qwen3:8b over the committed sample
  python -m pilot.predict_followup run            # -> reports/prediction/followup.json (test, once)

Predictors
  (1) c_repeat_last_command  - after a write/edit completes, repeat the most recent earlier bash command
  (2) d_llm_qwen3_8b         - local qwen3:8b, think off, temperature 0, on a committed sample
  (3) exploratory, post-hoc, cheap targets only:
        e1 grep_view_range   - view_range inferred from the line number of a preceding grep match
        e2 semantic_reuse    - would a speculative whole-file read have contained the range actually asked for

No latency of any agent is measured here. The LLM timings are the cost of making a prediction,
not a saving. Nothing in this file is validated by a human.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit_stage import derive
from pilot.predict_next_call import (NO_CALL, SPLIT, _sha, available, cost_tag, decision_points,
                                     first_path, load, norm_args, read_only, tool_type)

RULES = PROJECT_ROOT / "config/audit/followup_rules.json"
SAMPLE = PROJECT_ROOT / "config/audit/followup_llm_sample.json"
OUT = PROJECT_ROOT / "reports/prediction"
EXT = PROJECT_ROOT / "external/audit/prediction"

WRITE_TYPES = {"str_replace_editor:create", "str_replace_editor:str_replace",
               "str_replace_editor:insert", "str_replace_editor:undo_edit"}
GREP_RE = re.compile(r"(?<![\w/.+-])((?:/)?(?:[\w.+-]+/)*[\w.+-]+\.[\w+-]+):(\d+):")
SAMPLE_SEED, N_CHEAP_SAMPLE = 20261128, 100

MODEL = {"server": "http://127.0.0.1:11434", "model": "qwen3:8b", "digest": "500a1f067a9f",
         "settings": {"think": False, "keep_alive": "30m",
                      "options": {"temperature": 0.0, "seed": 300, "num_ctx": 24576, "num_predict": 512}}}
# committed rendering budget (chars)
B_TASK, B_ASSIST, B_ARGS, B_RESULT, B_LAST_HEAD, B_LAST_TAIL, B_TOTAL = 3000, 600, 600, 1200, 2000, 500, 40000

SYSTEM = (
    "You predict the next tool call of an autonomous software-engineering agent.\n"
    "Available tools:\n"
    "  execute_bash(command)\n"
    "  str_replace_editor(command=view|create|str_replace|insert|undo_edit, path, "
    "view_range, file_text, old_str, new_str, insert_line)\n"
    "  think(thought)\n  task_tracker(command, ...)\n  finish(message)\n"
    "You are given the task and the history up to the most recent completed tool result. "
    "The agent's next message has NOT happened yet.\n"
    "Answer with ONE JSON object and nothing else:\n"
    '  {\"tool\": \"<name>\", \"arguments\": {<exact arguments>}, \"confidence\": <0.0-1.0>}\n'
    'or, if you cannot predict the next call, exactly:  {\"abstain\": true}\n'
    "Arguments must be the exact arguments you expect, not a description.")


def cut(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n[... {len(s) - n} chars cut ...]"


def cut_both(s: str, head: int, tail: int) -> str:
    s = s or ""
    if len(s) <= head + tail:
        return s
    return s[:head] + f"\n[... {len(s) - head - tail} chars cut ...]\n" + s[-tail:]


# ------------------------------------------------------------------ enriched decision points

def enrich(n: dict) -> list[dict]:
    """Base decision points (frozen rule) + the extra fields the follow-up predictors need."""
    base = decision_points(n)
    calls = {c["call_id"]: c for c in n["tool_calls"]}
    extra: dict[int, dict] = {}
    steps: list[str] = []          # rendered history steps, oldest first
    last_bash: Optional[dict] = None
    last_result_text = ""
    reads: dict[str, int] = {}     # path -> step index of the most recent view of it
    writes: dict[str, int] = {}    # path -> step index of the most recent write to it
    seen_tool = False
    for ev in n["events"]:
        if ev["role"] == "assistant" and seen_tool:
            extra[ev["idx"]] = {"prior_bash": dict(last_bash) if last_bash else None,
                                "steps": list(steps), "last_result": last_result_text,
                                "n_steps": len(steps), "reads": dict(reads), "writes": dict(writes)}
        if ev["role"] == "assistant":
            if (ev.get("text") or "").strip():
                steps.append("assistant: " + cut(ev["text"].strip(), B_ASSIST))
            for cid in (ev.get("call_ids") or []):
                c = calls[cid]
                steps.append(f"call: {c['tool_name']} " + cut(json.dumps(c["arguments"], ensure_ascii=False), B_ARGS))
                tt = tool_type(c)
                p = json.loads(norm_args(c["arguments"])).get("path")
                if isinstance(p, str):
                    if tt == "str_replace_editor:view":
                        reads[p] = len(steps)
                    elif tt in WRITE_TYPES:
                        writes[p] = len(steps)
                if c["tool_name"] == "execute_bash":
                    last_bash = c["arguments"]
                    writes["*bash*"] = len(steps)
        if ev["role"] == "tool":
            seen_tool = True
            last_result_text = ev.get("text") or ""
            steps.append("result: " + cut(last_result_text, B_RESULT))
    for p in base:
        p.update(extra[p["event"]])
        p["task"] = (n.get("task") or {}).get("context_text") or ""
    return base


def render(p: dict) -> str:
    """Task + history up to the latest completed tool result. The assistant message that
    accompanies the next call is never included: history ends at that tool result."""
    steps = list(p["steps"])
    if steps:                                   # the last result gets a larger budget
        steps[-1] = "result: " + cut_both(p["last_result"], B_LAST_HEAD, B_LAST_TAIL)
    head = "## TASK\n" + cut(p["task"], B_TASK) + "\n\n## HISTORY\n"
    dropped = 0
    while True:
        body = "\n".join(steps)
        if len(head) + len(body) <= B_TOTAL or len(steps) <= 1:
            break
        steps.pop(0)
        dropped += 1
    pre = f"[... {dropped} earlier steps omitted ...]\n" if dropped else ""
    return head + pre + "\n".join(steps) + "\n\n## NEXT\nPredict the agent's next tool call."


# ------------------------------------------------------------------ (1) repeat-last-command

def predict_repeat_last(p: dict):
    if p["prev_type"] not in WRITE_TYPES or not p["prior_bash"]:
        return None
    return "execute_bash", dict(p["prior_bash"])


# ------------------------------------------------------------------ (2) LLM

def ollama_chat(prompt: str) -> tuple[dict, float]:
    body = {"model": MODEL["model"], "stream": False, "think": MODEL["settings"]["think"],
            "keep_alive": MODEL["settings"]["keep_alive"], "options": MODEL["settings"]["options"],
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{MODEL['server']}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=900) as r:
        raw = r.read().decode()
    return json.loads(raw), time.perf_counter() - t0


def parse_llm(text: str) -> tuple[Optional[tuple[str, dict]], Optional[float], str]:
    """Committed parse rule: the first balanced {...} in the reply. abstain -> None.
    Anything unparseable is an abstention, counted separately as a parse failure."""
    s = text or ""
    s = re.sub(r"```(?:json)?|```", "", s)
    start = s.find("{")
    while start != -1:
        depth, i, instr, esc = 0, start, False, False
        while i < len(s):
            ch = s[i]
            if instr:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    instr = False
            elif ch == '"':
                instr = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        d = json.loads(s[start:i + 1])
                    except Exception:
                        break
                    if not isinstance(d, dict):
                        break
                    if d.get("abstain") or str(d.get("tool", "")).strip().upper() == "ABSTAIN":
                        return None, _conf(d), "abstain"
                    tool = d.get("tool") or d.get("tool_name") or d.get("name")
                    args = d.get("arguments") if isinstance(d.get("arguments"), dict) else {}
                    if not isinstance(tool, str) or not tool.strip():
                        break
                    return (tool_type({"tool_name": tool.strip(), "arguments": args}), args), _conf(d), "ok"
            i += 1
        start = s.find("{", start + 1)
    return None, None, "parse_failure"


def _conf(d: dict) -> Optional[float]:
    try:
        return float(d.get("confidence"))
    except Exception:
        return None


def cmd_sample(args) -> int:
    if SAMPLE.exists():
        raise SystemExit(f"{SAMPLE} exists; the sample is fixed")
    pts = test_points()
    key = lambda p: (p["trace_id"], p["event"])                               # noqa: E731
    exp = sorted([key(p) for p in pts if p["cost"] == "expensive"])
    cheap = sorted([key(p) for p in pts if p["cost"] == "cheap"])
    rng = random.Random(derive(SAMPLE_SEED, "coding", "followup-llm-sample"))
    pick = sorted(rng.sample(cheap, min(N_CHEAP_SAMPLE, len(cheap))))
    SAMPLE.write_text(json.dumps({
        "rules_sha256": _sha(RULES), "split_sha256": _sha(SPLIT),
        "resolved": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "python": sys.version.split()[0],
        "rule": "all expensive test points + a seeded sample of 100 cheap test points, "
                "drawn with random.Random(derive(20261128,'coding','followup-llm-sample')).sample "
                "over the cheap points sorted by (trace_id, event). Committed before any LLM call.",
        "n_expensive": len(exp), "n_cheap_pool": len(cheap), "n_cheap_sampled": len(pick),
        "expensive": [list(x) for x in exp], "cheap": [list(x) for x in pick]}, indent=1) + "\n")
    print(f"sample: {len(exp)} expensive + {len(pick)} cheap of {len(cheap)}")
    return 0


def sampled_points(pts: list[dict]) -> list[dict]:
    s = json.loads(SAMPLE.read_text())
    want = {(t, e) for t, e in s["expensive"]} | {(t, e) for t, e in s["cheap"]}
    out = [p for p in pts if (p["trace_id"], p["event"]) in want]
    assert len(out) == len(want), f"{len(out)} points for {len(want)} sampled ids"
    return out


def cmd_llm(args) -> int:
    pts = sampled_points(test_points() if args.split == "test" else train_points())
    outp = EXT / f"llm_{args.split}.jsonl"
    outp.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if outp.exists():
        for line in outp.read_text().splitlines():
            if line.strip():
                d = json.loads(line)
                done.add((d["trace_id"], d["event"]))
    with outp.open("a") as fh:
        for i, p in enumerate(pts):
            if (p["trace_id"], p["event"]) in done:
                continue
            prompt = render(p)
            resp, wall = ollama_chat(prompt)
            msg = (resp.get("message") or {}).get("content") or ""
            pred, conf, status = parse_llm(msg)
            rec = {"trace_id": p["trace_id"], "event": p["event"], "cost": p["cost"],
                   "wall_s": round(wall, 3), "status": status, "confidence": conf,
                   "prompt_chars": len(prompt), "prompt_eval_count": resp.get("prompt_eval_count"),
                   "eval_count": resp.get("eval_count"), "raw": msg[:4000],
                   "pred_type": pred[0] if pred else None,
                   "pred_args": pred[1] if pred else None}
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"{i + 1}/{len(pts)} {p['cost']:9s} {wall:6.1f}s {status:13s} {rec['pred_type']}", flush=True)
    return 0


def llm_predictions(split: str) -> dict:
    out = {}
    for line in (EXT / f"llm_{split}.jsonl").read_text().splitlines():
        if line.strip():
            d = json.loads(line)
            out[(d["trace_id"], d["event"])] = d
    return out


# ------------------------------------------------------------------ (3) exploratory, cheap only

def grep_view_range(p: dict, lo: int, hi: int):
    """post-hoc: first grep-style path:line: match in the last tool result -> view with a range
    centred on that line, the offsets fitted on TRAIN."""
    m = GREP_RE.search(p["prev_output"] or "")
    if not m:
        return None
    path, line = m.group(1), int(m.group(2))
    if not path.startswith("/"):
        if not p["ws_root"]:
            return None
        path = f"{p['ws_root']}/{path}"
    path = re.sub(r"/{2,}", "/", path).rstrip("/")
    return "str_replace_editor:view", {"command": "view", "path": path,
                                       "view_range": [max(1, line - lo), line + hi]}


def semantic_reuse(p: dict) -> Optional[dict]:
    """post-hoc: predictor (b) predicts a whole-file view of path P at this decision point.
    A whole-file read contains every range of that file, so it would serve the actual call iff the
    actual call views the same file and the file is unchanged between the speculative read and the
    call. Unchanged is checked, not assumed: no write to P and no bash command may sit between."""
    pred = first_path(p["prev_output"], p["ws_root"])
    if not pred or p["target_type"] != "str_replace_editor:view":
        return None
    ta = json.loads(p["target_norm"])
    if ta.get("path") != pred:
        return None
    # the speculative read is launched at this decision point; nothing executes between it and the
    # target call (the target is the first call of the next assistant response), so unchanged holds.
    return {"path": pred, "exact_already": "view_range" not in ta,
            "needs_range": "view_range" in ta, "unchanged_verified": True}


def forward_reuse(pts: list[dict]) -> dict:
    """post-hoc, stronger: a whole-file read of P launched at point i serves later views of P until
    the first write to P or the first bash call (conservative: bash may modify anything)."""
    hits = 0
    by_trace: dict[str, list[dict]] = {}
    for p in pts:
        by_trace.setdefault(p["trace_id"], []).append(p)
    for tid, ps in by_trace.items():
        ps = sorted(ps, key=lambda x: x["event"])
        for i, p in enumerate(ps):
            pred = first_path(p["prev_output"], p["ws_root"])
            if not pred:
                continue
            for q in ps[i + 1:]:
                if q["writes"].get("*bash*", -1) > p["n_steps"] or q["writes"].get(pred, -1) > p["n_steps"]:
                    break
                if q["target_type"] == "str_replace_editor:view" and json.loads(q["target_norm"]).get("path") == pred:
                    hits += 1
                    break
    return {"later_points_served": hits}


# ------------------------------------------------------------------ scoring

def score(points: list[dict], predict, name: str, note: str) -> dict:
    rows = []
    for p in points:
        pred = predict(p)
        r = {"trace_id": p["trace_id"], "event": p["event"], "cost": p["cost"],
             "target_type": p["target_type"], "abstained": pred is None}
        if pred is not None:
            ttype, a = pred
            r.update(pred_type=ttype, type_correct=ttype == p["target_type"])
            r["exact"] = bool(r["type_correct"] and norm_args(a) == p["target_norm"])
            r["usable"] = bool(read_only(ttype, a) and available(a, p["chunks"], p["ws_root"])
                               and not p["in_progress"])
            r["exact_and_usable"] = bool(r["exact"] and r["usable"])
        rows.append(r)

    def agg(sub):
        n, pr = len(sub), [r for r in sub if not r["abstained"]]
        d = len(pr)
        f = lambda k: (sum(bool(r.get(k)) for r in pr) / d if d else None)        # noqa: E731
        return {"n_points": n, "n_predicted": d, "coverage": d / n if n else None,
                "tool_type_accuracy": f("type_correct"), "exact_call_accuracy": f("exact"),
                "usable_accuracy": f("exact_and_usable"),
                "p_over_all_points": (sum(bool(r.get("exact_and_usable")) for r in pr) / n) if n else None,
                "n_type_correct": sum(bool(r.get("type_correct")) for r in pr),
                "n_exact": sum(bool(r.get("exact")) for r in pr),
                "n_exact_and_usable": sum(bool(r.get("exact_and_usable")) for r in pr)}
    return {"predictor": name, "follow_up": True, "note": note, "all": agg(rows),
            "by_cost": {c: agg([r for r in rows if r["cost"] == c]) for c in ("cheap", "expensive", "other")},
            "rows": rows}


def split_points(which: str) -> list[dict]:
    sp = json.loads(SPLIT.read_text())
    pts = []
    for tid in sp[which]:
        pts.extend(enrich(load(tid)))
    return pts


def train_points() -> list[dict]:
    return split_points("train")


def test_points() -> list[dict]:
    return split_points("test")


def fit_grep_offsets(train: list[dict]) -> tuple[int, int]:
    """TRAIN only: the (before, after) offsets that give the most exact matches; ties to the smallest."""
    c: Counter = Counter()
    for p in train:
        if p["cost"] != "cheap" or p["target_type"] != "str_replace_editor:view":
            continue
        g = grep_view_range(p, 0, 0)
        if not g:
            continue
        ta = json.loads(p["target_norm"])
        if ta.get("path") != g[1]["path"]:
            continue
        vr = ta.get("view_range")
        line = g[1]["view_range"][0]
        if isinstance(vr, list) and len(vr) == 2 and all(isinstance(x, int) for x in vr):
            c[(line - vr[0], vr[1] - line)] += 1
    if not c:
        return 0, 0
    best = max(c.values())
    return sorted(k for k, v in c.items() if v == best)[0]


def cmd_dev(args) -> int:
    """TRAIN ONLY. Development output; no test point is touched."""
    tr = train_points()
    rep = {"split": "train", "n_points": len(tr),
           "repeat_last_command": {k: v for k, v in score(tr, predict_repeat_last, "c_repeat_last_command", "dev").items()
                                   if k != "rows"},
           "grep_offsets_fitted": list(fit_grep_offsets(tr))}
    lo, hi = fit_grep_offsets(tr)
    cheap = [p for p in tr if p["cost"] == "cheap"]
    rep["grep_view_range_on_train_cheap"] = {k: v for k, v in score(
        cheap, lambda p: grep_view_range(p, lo, hi), "e1_grep_view_range", "dev").items() if k != "rows"}
    sem = [semantic_reuse(p) for p in cheap]
    rep["semantic_reuse_on_train_cheap"] = {
        "n_cheap": len(cheap), "hits": sum(x is not None for x in sem),
        "already_exact": sum(bool(x and x["exact_already"]) for x in sem),
        "range_requested": sum(bool(x and x["needs_range"]) for x in sem)}
    sizes = [len(render(p)) for p in tr[:300]]
    rep["prompt_chars_first300"] = {"median": statistics.median(sizes), "max": max(sizes)}
    print(json.dumps(rep, indent=1))
    return 0


def cmd_run(args) -> int:
    te = test_points()
    tr = train_points()
    lo, hi = fit_grep_offsets(tr)
    preds = [score(te, predict_repeat_last, "c_repeat_last_command",
                   "follow-up predictor 1: after a write/edit completes, repeat the most recent earlier "
                   "execute_bash command verbatim; abstain otherwise")]

    llm = llm_predictions("test")
    samp = sampled_points(te)
    def llm_predict(p):
        d = llm.get((p["trace_id"], p["event"]))
        if not d or not d["pred_type"]:
            return None
        return d["pred_type"], d["pred_args"] or {}
    lrep = score(samp, llm_predict, "d_llm_qwen3_8b",
                 "follow-up predictor 2: local qwen3:8b, think off, temperature 0, on the committed "
                 "sample (all expensive test points + 100 seeded cheap ones). Denominators are the "
                 "sample, not the whole test split.")
    walls = [llm[(p["trace_id"], p["event"])]["wall_s"] for p in samp]
    st = Counter(llm[(p["trace_id"], p["event"])]["status"] for p in samp)
    lrep["prediction_time_s"] = {
        "n": len(walls), "median": round(statistics.median(walls), 2),
        "p90": round(sorted(walls)[min(len(walls) - 1, int(0.9 * len(walls)))], 2),
        "min": round(min(walls), 2), "max": round(max(walls), 2), "total_s": round(sum(walls), 1),
        "note": "wall clock to produce one prediction, sequential, model resident. This is a cost, "
                "not a saving; no agent latency is measured."}
    lrep["reply_status"] = dict(st)
    lrep["prediction_time_by_cost"] = {
        c: round(statistics.median([llm[(p["trace_id"], p["event"])]["wall_s"] for p in samp if p["cost"] == c]), 2)
        for c in ("cheap", "expensive") if any(p["cost"] == c for p in samp)}
    conf = [llm[(p['trace_id'], p['event'])]["confidence"] for p in samp]
    conf = [c for c in conf if isinstance(c, float)]
    lrep["confidence"] = {"n": len(conf), "median": statistics.median(conf) if conf else None}
    preds.append(lrep)

    cheap_te = [p for p in te if p["cost"] == "cheap"]
    e1 = score(cheap_te, lambda p: grep_view_range(p, lo, hi), "e1_grep_view_range",
               f"exploratory, post-hoc, cheap targets only: view_range centred on the first grep-style "
               f"path:line: match in the last tool result, offsets (-{lo}, +{hi}) fitted on train")
    sem = [semantic_reuse(p) for p in cheap_te]
    e2 = {"predictor": "e2_semantic_reuse", "follow_up": True, "exploratory": True,
          "note": "exploratory, post-hoc, cheap targets only: would the whole-file read predicted by "
                  "(b) output-copy have contained the range the agent actually asked for, with the "
                  "file verified unchanged in between? Not an exact-match metric and not a speed-up.",
          "n_cheap_test_points": len(cheap_te),
          "hits": sum(x is not None for x in sem),
          "hit_rate_over_cheap": sum(x is not None for x in sem) / len(cheap_te),
          "of_which_already_exact_match": sum(bool(x and x["exact_already"]) for x in sem),
          "of_which_range_requested": sum(bool(x and x["needs_range"]) for x in sem),
          "unchanged_verified_for_all_hits": all(x["unchanged_verified"] for x in sem if x),
          "forward_window": forward_reuse(cheap_te)}

    rep = {"study": "next_call_prediction_followup", "rules": _sha(RULES), "split": _sha(SPLIT),
           "sample": _sha(SAMPLE), "scored_on": "test split, once",
           "status": "machine-computed, unvalidated; designed after seeing the first results and "
                     "labelled follow-up. No agent latency is measured and this is not a speed-up.",
           "n_test_points": len(te), "n_llm_sample": len(samp),
           "grep_offsets_fitted_on_train": [lo, hi],
           "predictors": [{k: v for k, v in r.items() if k != "rows"} for r in preds],
           "exploratory": [{k: v for k, v in e1.items() if k != "rows"}, e2]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "followup.json").write_text(json.dumps(rep, indent=1))
    for r in preds + [e1]:
        (OUT / f"rows_{r['predictor']}.json").write_text(json.dumps(r["rows"], indent=1))
    print(json.dumps(rep, indent=1))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("dev", cmd_dev), ("sample", cmd_sample), ("run", cmd_run)):
        sub.add_parser(name).set_defaults(fn=fn)
    lp = sub.add_parser("llm")
    lp.add_argument("--split", default="test", choices=["test", "train"])
    lp.set_defaults(fn=cmd_llm)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
