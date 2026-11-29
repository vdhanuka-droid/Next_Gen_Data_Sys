"""Offline next-call prediction on coding traces. No live agent, no model, no execution.

  python -m pilot.predict_next_call select     # -> config/audit/selected_prediction60.json (before any fetch)
  python -m pilot.predict_next_call fetch      # rows -> external/audit/prediction/raw/ (pinned-revision check)
  python -m pilot.predict_next_call fetch-parquet --parquet <file>   # same rows from the parquet export
  python -m pilot.predict_next_call normalize  # -> external/audit/prediction/normalized/ (+ replacement rule)
  python -m pilot.predict_next_call split      # -> config/audit/prediction_split.json (before fitting anything)
  python -m pilot.predict_next_call run        # -> reports/prediction/report.json

Rules: config/audit/prediction_rules.json, committed with the drawn offsets before any trace was fetched.
This is a prediction-accuracy study: it measures how often a rule-based guess of the agent's next tool
call is exactly right and usable. It measures no latency and is not a speed-up result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import time
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import CODING_DS, CODING_N, _get, _json, draws, normalize_coding, usable
from pilot.audit_stage import derive

RULES = PROJECT_ROOT / "config/audit/prediction_rules.json"
SEL = PROJECT_ROOT / "config/audit/selected_prediction60.json"
SPLIT = PROJECT_ROOT / "config/audit/prediction_split.json"
EXT = PROJECT_ROOT / "external/audit/prediction"
OUT = PROJECT_ROOT / "reports/prediction"
ORIG_MAN = PROJECT_ROOT / "config/audit/annotation_sample_manifest.json"
EXP_MAN = PROJECT_ROOT / "config/audit/manifest_expansion1.json"
NORM_DIRS = [PROJECT_ROOT / "external/audit/coding/normalized",
             PROJECT_ROOT / "external/audit/expansion1/normalized",
             EXT / "normalized"]
SEL_SEED, SPLIT_SEED, N_NEW = 20261102, 20261128, 60
PINNED = "35455389ab51bf5e2306bfd436ef72d0f98bf882"
TRAIN_FRACTION = 0.70

READ_ONLY_BASH = {"ls", "cat", "head", "tail", "grep", "rg", "egrep", "fgrep", "find", "wc", "which",
                  "pwd", "echo", "file", "stat", "tree"}
EXPENSIVE_MARKERS = ("pytest", "unittest", "tox", "nox", "make ", "pip install", "npm ", "yarn ",
                     "setup.py", "cmake", "cargo ", "go test", "mvn ", "gradle", "./configure")
SHELL_META = (";", "&&", "||", "|", ">", "<", "`", "$(")
PATH_RE = re.compile(r"(?<![\w/.+-])((?:/)?(?:[\w.+-]+/)+[\w.+-]+)")
WS_ROOT_RE = re.compile(r"/workspace/[\w.+-]+")
NO_CALL = "NO_CALL"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def used_offsets() -> set[int]:
    o = json.loads((PROJECT_ROOT / "config/audit/selected.json").read_text())["coding"]
    e = json.loads((PROJECT_ROOT / "config/audit/selected_expansion1.json").read_text())
    return (set(o["offsets"]) | {r["index"] for r in o["replacements"]}
            | set(e["offsets"]) | {r["index"] for r in e["replacements"]})


# ------------------------------------------------------------------ selection / fetch / normalize

def cmd_select(args) -> int:
    if SEL.exists():
        raise SystemExit(f"{SEL} exists; selection is fixed")
    used = used_offsets()
    pool = [x for x in draws(SEL_SEED, CODING_N, 300)[40:] if x not in used]
    new = pool[:N_NEW]
    assert len(new) == N_NEW and not set(new) & used
    SEL.write_text(json.dumps({"rules_sha256": _sha(RULES), "resolved": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                               "python": sys.version.split()[0], "n_already_used_offsets": len(used),
                               "offsets": new, "replacements": []}, indent=2) + "\n")
    print(len(new), new)
    return 0


def cmd_fetch(args) -> int:
    sel = json.loads(SEL.read_text())
    live = _json(f"https://huggingface.co/api/datasets/{CODING_DS}")["sha"]
    if live != PINNED:
        raise SystemExit(f"dataset revision changed ({live}); stop")
    raw = EXT / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    log = {"fetched": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "revision_live": live, "errors": {}}
    for off in sel["offsets"] + [r["index"] for r in sel["replacements"]]:
        p = raw / f"offset{off}.json"
        if p.exists():
            continue
        url = (f"https://datasets-server.huggingface.co/rows?dataset={urllib.parse.quote(CODING_DS)}"
               f"&config=default&split=train&offset={off}&length=1")
        for attempt in range(4):                      # transient HTTP errors only; not outcome-based
            try:
                p.write_bytes(_get(url))
                break
            except Exception as e:
                log["errors"].setdefault(str(off), []).append(repr(e))
                time.sleep(5 * (attempt + 1))
    (EXT / "fetch_log.json").write_text(json.dumps(log, indent=2))
    print("fetched", len(list(raw.glob('*.json'))), "errors:", list(log["errors"]))
    return 0


CONTROL_OFFSETS = {8695: "external/audit/coding/raw", 20894: "external/audit/coding/raw",
                   64500: "external/audit/expansion1/raw"}


def cmd_fetch_parquet(args) -> int:
    """Amendment 1: the datasets-server rows endpoint now refuses this dataset (HTTP 422, parquet scan
    limit), for offsets it served before as well as new ones. The same rows are read from the dataset's
    own parquet export instead. Selection is untouched; row offset N is verified to be the same row the
    rows endpoint returned, on three controls already fetched through the old path."""
    import duckdb
    sel = json.loads(SEL.read_text())
    pq = str(Path(args.parquet).resolve())
    con = duckdb.connect()
    n_rows = con.execute(f"select count(*) from read_parquet('{pq}')").fetchone()[0]
    if n_rows != CODING_N:
        raise SystemExit(f"parquet has {n_rows} rows, expected {CODING_N}; stop")
    want = sel["offsets"] + [r["index"] for r in sel["replacements"]]
    raw = EXT / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    ids = ",".join(str(x) for x in sorted(set(want) | set(CONTROL_OFFSETS)))
    cur = con.execute(f"select *, file_row_number as _fr from read_parquet('{pq}', file_row_number=true) "
                      f"where file_row_number in ({ids})")
    cols = [d[0] for d in cur.description]
    controls = {}
    for rec in cur.fetchall():
        d = dict(zip(cols, rec))
        off = d.pop("_fr")
        blob = json.dumps({"rows": [{"row_idx": off, "row": d}]}, default=str, ensure_ascii=False)
        if off in CONTROL_OFFSETS:
            api = PROJECT_ROOT / CONTROL_OFFSETS[off] / f"offset{off}.json"
            a = json.dumps(normalize_coding(json.loads(api.read_text()), off), sort_keys=True)
            b = json.dumps(normalize_coding(json.loads(blob), off), sort_keys=True)
            controls[off] = (a == b)
        if off in want:
            (raw / f"offset{off}.json").write_text(blob)
    if not controls or not all(controls.values()):
        raise SystemExit(f"offset mapping NOT verified: {controls}")
    (EXT / "fetch_log.json").write_text(json.dumps(
        {"fetched": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "source": "parquet export (amendment 1)",
         "parquet": pq, "parquet_rows": n_rows,
         "rows_endpoint_status": "HTTP 422 Parquet scan size limit exceeded, for old and new offsets alike",
         "offset_mapping_controls": {str(k): v for k, v in controls.items()}}, indent=2))
    print(f"{len(list(raw.glob('*.json')))} rows written; offset mapping verified on {sorted(controls)}")
    return 0


def cmd_normalize(args) -> int:
    sel = json.loads(SEL.read_text())
    (EXT / "normalized").mkdir(parents=True, exist_ok=True)
    report = {}
    for off in sel["offsets"] + [r["index"] for r in sel["replacements"]]:
        p = EXT / "raw" / f"offset{off}.json"
        if not p.exists():
            report[off] = "not retrieved"
            continue
        try:
            n = normalize_coding(json.loads(p.read_text()), off)
        except Exception as e:
            report[off] = f"cannot be parsed: {e!r}"
            continue
        report[off] = usable(n) or "ok"
        (EXT / "normalized" / f"{n['trace_id']}.json").write_text(json.dumps(n, indent=1, ensure_ascii=False))
    # the committed rule replaces any unusable trace, including a replacement that is itself unusable,
    # so the check runs over the CURRENT effective selection, not only the original draws
    bad = [o for o in effective_offsets(sel) if report.get(o) != "ok"]
    if bad:
        used = used_offsets() | set(sel["offsets"]) | {r["index"] for r in sel["replacements"]}
        pool = [x for x in draws(SEL_SEED, CODING_N, 400)[40:] if x not in used]
        for o, new in zip(bad, pool):
            sel["replacements"].append({"replaces": o, "index": new, "reason": report[o]})
        SEL.write_text(json.dumps(sel, indent=2) + "\n")
        print("replacements recorded; run fetch and normalize again:", sel["replacements"])
    (EXT / "normalize_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps({str(k): v for k, v in report.items() if v != "ok"}, indent=2), "ok:",
          sum(v == "ok" for v in report.values()))
    return 0


def effective_offsets(sel: dict) -> list[int]:
    rep = {r["replaces"]: r["index"] for r in sel["replacements"]}
    out = []
    for o in sel["offsets"]:
        while o in rep:
            o = rep[o]
        out.append(o)
    return out


def population() -> list[str]:
    """32 previously used coding traces (8 original main + 24 expansion evaluated) + the 60 new, in order."""
    o = [t["trace_id"] for t in json.loads(ORIG_MAN.read_text())["workloads"]["coding"]["traces"]
         if t["stage"] == "main"]
    e = [t["trace_id"] for t in json.loads(EXP_MAN.read_text())["traces"] if t["stage"] == "evaluated"]
    n = [f"coding-o{x}" for x in effective_offsets(json.loads(SEL.read_text()))]
    ids = o + e + n
    assert len(ids) == len(set(ids)), "duplicate trace id"
    return ids


def load(trace_id: str) -> dict:
    for d in NORM_DIRS:
        p = d / f"{trace_id}.json"
        if p.exists():
            return json.loads(p.read_text())
    raise SystemExit(f"normalized trace not found: {trace_id}")


# ------------------------------------------------------------------ split

def cmd_split(args) -> int:
    if SPLIT.exists():
        raise SystemExit(f"{SPLIT} exists; the split is fixed")
    ids = population()
    shuffled = list(ids)
    random.Random(derive(SPLIT_SEED, "coding", "prediction-split")).shuffle(shuffled)
    k = int(len(shuffled) * TRAIN_FRACTION)
    SPLIT.write_text(json.dumps({"rules_sha256": _sha(RULES), "selection_sha256": _sha(SEL),
                                 "resolved": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                 "python": sys.version.split()[0], "seed": SPLIT_SEED,
                                 "derive_key": ["coding", "prediction-split"],
                                 "n_traces": len(ids), "train_fraction": TRAIN_FRACTION,
                                 "population_in_selection_order": ids,
                                 "train": sorted(shuffled[:k]), "test": sorted(shuffled[k:])}, indent=2) + "\n")
    print(f"{len(ids)} traces -> train {k}, test {len(ids) - k}")
    return 0


# ------------------------------------------------------------------ frozen rules

def tool_type(call: Optional[dict]) -> str:
    if call is None:
        return NO_CALL
    if call["tool_name"] == "str_replace_editor":
        return f"str_replace_editor:{call['arguments'].get('command')}"
    return call["tool_name"]


def norm_args(args: dict) -> str:
    clean = {}
    for k, v in (args or {}).items():
        if v is None or v == "":
            continue
        if isinstance(v, str):
            v = v.strip()
            if k == "path":
                v = re.sub(r"/{2,}", "/", v).rstrip("/") or "/"
            elif k == "command":
                v = re.sub(r"\s+", " ", v).strip()
        clean[k] = v
    return json.dumps(clean, sort_keys=True, separators=(",", ":"))


def first_path(text: str, ws_root: Optional[str]) -> Optional[str]:
    for m in PATH_RE.finditer(text or ""):
        p = m.group(1)
        if "://" in p or p.startswith("http"):
            continue
        p = re.sub(r":\d+$", "", p).rstrip(".,:;)")
        base = p.rsplit("/", 1)[-1]
        if "." not in base:
            continue
        if not p.startswith("/"):
            if not ws_root:
                continue
            p = f"{ws_root}/{p}"
        return re.sub(r"/{2,}", "/", p).rstrip("/")
    return None


def read_only(ttype: str, args: dict) -> bool:
    if ttype == "str_replace_editor:view":
        return True
    if ttype != "execute_bash":
        return False
    cmd = re.sub(r"\s+", " ", str(args.get("command", ""))).strip()
    if not cmd or any(x in cmd for x in SHELL_META):
        return False
    return cmd.split(" ")[0] in READ_ONLY_BASH


def cost_tag(ttype: str, args: dict) -> str:
    if ttype == "str_replace_editor:view":
        return "cheap"
    if ttype != "execute_bash":
        return "other"
    cmd = re.sub(r"\s+", " ", str(args.get("command", ""))).strip()
    if any(x in cmd for x in EXPENSIVE_MARKERS):
        return "expensive"
    if cmd.split(" ")[0] in READ_ONLY_BASH and not any(x in cmd for x in EXPENSIVE_MARKERS):
        return "cheap"
    return "other"


def available(args: dict, chunks: list[str], ws_root: Optional[str]) -> bool:
    for k, v in json.loads(norm_args(args)).items():
        if not isinstance(v, str):
            continue
        if any(v in c for c in chunks):
            continue
        if k == "path" and ws_root and v.startswith(ws_root + "/"):
            rel = v[len(ws_root) + 1:]
            if any(ws_root in c for c in chunks) and any(rel in c for c in chunks):
                continue
        return False
    return True


# ------------------------------------------------------------------ decision points

def decision_points(n: dict) -> list[dict]:
    calls = {c["call_id"]: c for c in n["tool_calls"]}
    chunks: list[str] = []
    ws_root: Optional[str] = None
    last_tool_out: Optional[str] = None
    last_tool_type: Optional[str] = None
    issued: list[dict] = []
    pts = []
    for ev in n["events"]:
        if ev["role"] == "assistant" and last_tool_type is not None:
            target = calls.get((ev.get("call_ids") or [None])[0])
            in_progress = [c["call_id"] for c in issued
                           if c["result_event"] is None or c["result_event"] >= ev["idx"]]
            pts.append({"trace_id": n["trace_id"], "event": ev["idx"],
                        "prev_type": last_tool_type, "prev_output": last_tool_out or "",
                        "ws_root": ws_root, "chunks": list(chunks),
                        "target_type": tool_type(target),
                        "target_args": dict(target["arguments"]) if target else {},
                        "target_norm": norm_args(target["arguments"]) if target else norm_args({}),
                        "cost": cost_tag(tool_type(target), target["arguments"] if target else {}),
                        "in_progress": in_progress})
        txt = ev.get("text") or ""
        if txt:
            chunks.append(txt)
            if ws_root is None:
                m = WS_ROOT_RE.search(txt)
                if m:
                    ws_root = m.group(0)
        if ev["role"] == "assistant":
            for cid in (ev.get("call_ids") or []):
                issued.append(calls[cid])
                if ws_root is None:
                    m = WS_ROOT_RE.search(json.dumps(calls[cid]["arguments"]))
                    if m:
                        ws_root = m.group(0)
        if ev["role"] == "tool":
            c = calls.get(ev.get("call_id"))
            last_tool_type, last_tool_out = tool_type(c), txt
    return pts


# ------------------------------------------------------------------ predictors

def fit_transition(train: list[dict]) -> dict:
    table: dict[str, Counter] = {}
    for p in train:
        table.setdefault(p["prev_type"], Counter())[(p["target_type"], p["target_norm"])] += 1
    return {k: min(sorted(v.items(), key=lambda kv: kv[0]), key=lambda kv: -kv[1])[0] for k, v in table.items()}


def predict_transition(p: dict, table: dict) -> Optional[tuple[str, dict]]:
    hit = table.get(p["prev_type"])
    if hit is None:
        return None
    return hit[0], json.loads(hit[1])


def predict_output_copy(p: dict) -> Optional[tuple[str, dict]]:
    path = first_path(p["prev_output"], p["ws_root"])
    if not path:
        return None
    return "str_replace_editor:view", {"command": "view", "path": path}


# ------------------------------------------------------------------ evaluation

def evaluate(points: list[dict], predict, name: str) -> dict:
    rows = []
    for p in points:
        pred = predict(p)
        r = {"trace_id": p["trace_id"], "event": p["event"], "cost": p["cost"],
             "target_type": p["target_type"], "abstained": pred is None}
        if pred is not None:
            ttype, args = pred
            r["pred_type"] = ttype
            r["type_correct"] = ttype == p["target_type"]
            r["exact"] = bool(r["type_correct"] and norm_args(args) == p["target_norm"])
            r["read_only"] = read_only(ttype, args)
            r["args_available"] = available(args, p["chunks"], p["ws_root"])
            r["no_in_progress"] = not p["in_progress"]
            r["usable"] = bool(r["read_only"] and r["args_available"] and r["no_in_progress"])
            r["exact_and_usable"] = bool(r["exact"] and r["usable"])
            if ttype == "str_replace_editor:view" and p["target_type"] == "str_replace_editor:view":
                # supplementary diagnostic only: same file, ignoring every other argument
                r["path_only_match"] = (json.loads(p["target_norm"]).get("path")
                                        == json.loads(norm_args(args)).get("path"))
        rows.append(r)

    def agg(sub: list[dict]) -> dict:
        n = len(sub)
        pr = [r for r in sub if not r["abstained"]]
        d = len(pr)
        f = lambda key: (sum(bool(r.get(key)) for r in pr) / d if d else None)  # noqa: E731
        return {"n_points": n, "n_predicted": d, "coverage": d / n if n else None,
                "tool_type_accuracy": f("type_correct"), "exact_call_accuracy": f("exact"),
                "usable_accuracy": f("exact_and_usable"),
                "p_over_all_points": (sum(bool(r.get("exact_and_usable")) for r in pr) / n) if n else None,
                "n_type_correct": sum(bool(r.get("type_correct")) for r in pr),
                "n_exact": sum(bool(r.get("exact")) for r in pr),
                "n_exact_and_usable": sum(bool(r.get("exact_and_usable")) for r in pr),
                "n_usable_predictions": sum(bool(r.get("usable")) for r in pr),
                "n_path_only_match": sum(bool(r.get("path_only_match")) for r in pr)}
    return {"predictor": name, "all": agg(rows),
            "by_cost": {c: agg([r for r in rows if r["cost"] == c]) for c in ("cheap", "expensive", "other")},
            "rows": rows}


def cmd_run(args) -> int:
    sp = json.loads(SPLIT.read_text())
    train_ids, test_ids = set(sp["train"]), set(sp["test"])
    train, test, per_trace = [], [], {}
    for tid in sp["population_in_selection_order"]:
        pts = decision_points(load(tid))
        per_trace[tid] = len(pts)
        (train if tid in train_ids else test).extend(pts)
    assert all(tid in train_ids or tid in test_ids for tid in per_trace)
    table = fit_transition(train)
    reps = [evaluate(test, lambda p: predict_transition(p, table), "a_transition"),
            evaluate(test, predict_output_copy, "b_output_copy")]
    tgt = Counter(p["target_type"] for p in test)
    maj = Counter(p["target_type"] for p in train).most_common(1)[0][0]
    rep = {"rules": _sha(RULES), "split": _sha(SPLIT), "status": "machine-computed, unvalidated; no model, no execution, no latency measured",
           "n_traces": {"train": len(train_ids), "test": len(test_ids)},
           "n_points": {"train": len(train), "test": len(test)},
           "decision_points_per_trace": per_trace,
           "test_target_type_distribution": dict(tgt.most_common()),
           "test_cost_distribution": dict(Counter(p["cost"] for p in test).most_common()),
           "majority_type_in_train": maj,
           "majority_baseline_type_accuracy_on_test": sum(p["target_type"] == maj for p in test) / len(test),
           "transition_table": {k: [v[0], json.loads(v[1])] for k, v in table.items()},
           "predictors": [{k: v for k, v in r.items() if k != "rows"} for r in reps]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.json").write_text(json.dumps(rep, indent=1))
    for r in reps:
        (OUT / f"rows_{r['predictor']}.json").write_text(json.dumps(r["rows"], indent=1))
    print(json.dumps({k: v for k, v in rep.items() if k not in ("decision_points_per_trace", "transition_table")}, indent=1))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("select", cmd_select), ("fetch", cmd_fetch), ("normalize", cmd_normalize),
                     ("split", cmd_split), ("run", cmd_run)):
        sub.add_parser(name).set_defaults(fn=fn)
    fp = sub.add_parser("fetch-parquet")
    fp.add_argument("--parquet", required=True)
    fp.set_defaults(fn=cmd_fetch_parquet)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
