"""Settle the one open arm: repeat-last-command on expensive calls, on fresh held-out traces.

The follow-up round left exactly one question open. repeat-last-command was right on 2 of the
10 expensive calls it fired on (0.200, 95% Wilson [0.057, 0.510]); the aws-cli break-even is
0.391, so ten launches could not call it either way. The rule is already committed and needs no
model and no fitting, so scoring it on traces it has never seen is a clean held-out test.

  python -m pilot.open_arm select                      # -> config/audit/selected_openarm300.json (before any fetch)
  python -m pilot.open_arm fetch --parquet <file>      # same parquet export and offset controls as amendment 1
  python -m pilot.open_arm normalize                   # replacement rule unchanged
  python -m pilot.open_arm score                       # -> reports/prediction/open_arm.json, once

Nothing is refitted and no rule is changed: selection generator, normalizer, decision points,
argument normalization, usable flag and cost tags all come from the committed files. Still no
live agent, no execution and no latency: this is not a speed-up measurement.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import CODING_N, draws, normalize_coding, usable
from pilot.predict_next_call import (SEL, SEL_SEED, _sha, decision_points, load as load_old,
                                     used_offsets)
from pilot.predict_followup import enrich, predict_repeat_last, score

RULES = PROJECT_ROOT / "config/audit/openarm_rules.json"
SELO = PROJECT_ROOT / "config/audit/selected_openarm300.json"
EXT = PROJECT_ROOT / "external/audit/openarm"
OUT = PROJECT_ROOT / "reports/prediction"
N_NEW = 300
BREAK_EVEN = 0.3913            # aws-cli: 2.79 / (4.34 + 2.79), from docs/speculation_D_results.md


def all_used() -> set[int]:
    u = used_offsets()
    sel = json.loads(SEL.read_text())
    u |= set(sel["offsets"]) | {r["index"] for r in sel["replacements"]}
    if SELO.exists():
        s = json.loads(SELO.read_text())
        u |= set(s["offsets"]) | {r["index"] for r in s["replacements"]}
    return u


def wilson(k: int, n: int, z: float = 1.96) -> list:
    if n == 0:
        return [None, None]
    p, d = k / n, 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(c - m, 4), round(c + m, 4)]


def cmd_select(args) -> int:
    if SELO.exists():
        raise SystemExit(f"{SELO} exists; the selection is fixed")
    used = all_used()
    pool = [x for x in draws(SEL_SEED, CODING_N, 1200)[40:] if x not in used]
    new = pool[:N_NEW]
    assert len(new) == N_NEW and not set(new) & used
    SELO.write_text(json.dumps({"rules_sha256": _sha(RULES), "resolved": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                "python": sys.version.split()[0], "n_already_used_offsets": len(used),
                                "rule": "the next 300 unused draws of the frozen generator "
                                        "random.Random(20261102).sample(range(67074), k), prefix-consistent, "
                                        "skipping every offset already drawn in any earlier stage",
                                "offsets": new, "replacements": []}, indent=1) + "\n")
    print(f"{N_NEW} offsets selected; {len(used)} already used")
    return 0


def cmd_fetch(args) -> int:
    """Amendment 1's parquet path, unchanged, including the three offset-mapping controls."""
    from pilot.predict_next_call import CONTROL_OFFSETS
    import duckdb
    sel = json.loads(SELO.read_text())
    pq = str(Path(args.parquet).resolve())
    con = duckdb.connect()
    n_rows = con.execute(f"select count(*) from read_parquet('{pq}')").fetchone()[0]
    if n_rows != CODING_N:
        raise SystemExit(f"parquet has {n_rows} rows, expected {CODING_N}; stop")
    want = [o for o in sel["offsets"] + [r["index"] for r in sel["replacements"]]
            if not (EXT / "raw" / f"offset{o}.json").exists()]
    (EXT / "raw").mkdir(parents=True, exist_ok=True)
    ids = ",".join(str(x) for x in sorted(set(want) | set(CONTROL_OFFSETS)))
    cur = con.execute(f"select *, file_row_number as _fr from read_parquet('{pq}', file_row_number=true) "
                      f"where file_row_number in ({ids})")
    cols = [d[0] for d in cur.description]
    controls, n = {}, 0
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
            (EXT / "raw" / f"offset{off}.json").write_text(blob)
            n += 1
    if not controls or not all(controls.values()):
        raise SystemExit(f"offset mapping NOT verified: {controls}")
    (EXT / "fetch_log.json").write_text(json.dumps(
        {"fetched": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "source": "parquet export (amendment 1)",
         "parquet": pq, "parquet_rows": n_rows, "written": n,
         "offset_mapping_controls": {str(k): v for k, v in controls.items()}}, indent=1))
    print(f"{n} rows written; offset mapping verified on {sorted(controls)}")
    return 0


def effective(sel: dict) -> list[int]:
    rep = {r["replaces"]: r["index"] for r in sel["replacements"]}
    out = []
    for o in sel["offsets"]:
        while o in rep:
            o = rep[o]
        out.append(o)
    return out


def cmd_normalize(args) -> int:
    sel = json.loads(SELO.read_text())
    (EXT / "normalized").mkdir(parents=True, exist_ok=True)
    report = {}
    for off in sel["offsets"] + [r["index"] for r in sel["replacements"]]:
        p = EXT / "raw" / f"offset{off}.json"
        if not p.exists():
            report[off] = "not retrieved"
            continue
        try:
            nz = normalize_coding(json.loads(p.read_text()), off)
        except Exception as e:
            report[off] = f"cannot be parsed: {e!r}"
            continue
        report[off] = usable(nz) or "ok"
        (EXT / "normalized" / f"{nz['trace_id']}.json").write_text(json.dumps(nz, indent=1, ensure_ascii=False))
    bad = [o for o in effective(sel) if report.get(o) != "ok"]
    if bad:
        used = all_used()
        pool = [x for x in draws(SEL_SEED, CODING_N, 1500)[40:] if x not in used]
        for o, new in zip(bad, pool):
            sel["replacements"].append({"replaces": o, "index": new, "reason": report[o]})
        SELO.write_text(json.dumps(sel, indent=1) + "\n")
        print(f"{len(bad)} unusable; replacements recorded, run fetch and normalize again")
    (EXT / "normalize_report.json").write_text(json.dumps(report, indent=1))
    print("ok:", sum(v == "ok" for v in report.values()), "of", len(report),
          "| reasons:", Counter(v for v in report.values() if v != "ok").most_common())
    return 0


def load(trace_id: str) -> dict:
    p = EXT / "normalized" / f"{trace_id}.json"
    return json.loads(p.read_text()) if p.exists() else load_old(trace_id)


def cmd_score(args) -> int:
    sel = json.loads(SELO.read_text())
    ids = [f"coding-o{o}" for o in effective(sel)]
    old = set(json.loads((PROJECT_ROOT / "config/audit/prediction_split.json").read_text())
              ["population_in_selection_order"])
    assert not (set(ids) & old), "held-out set overlaps the earlier population"
    pts = []
    for tid in ids:
        pts.extend(enrich(load(tid)))
    rep_c = score(pts, predict_repeat_last, "c_repeat_last_command", "held-out traces, rule unchanged")
    exp = rep_c["by_cost"]["expensive"]
    k, n = exp["n_exact"], exp["n_predicted"]
    ci = wilson(k, n)
    verdict = ("below break-even" if ci[1] is not None and ci[1] < BREAK_EVEN else
               "above break-even" if ci[0] is not None and ci[0] > BREAK_EVEN else "still unsettled")
    out = {"study": "open_arm_repeat_last_command", "rules": _sha(RULES), "selection": _sha(SELO),
           "status": "machine-computed, unvalidated; held-out, nothing refitted, no model, no execution, "
                     "no latency measured, not a speed-up",
           "n_traces": len(ids), "n_points": len(pts),
           "cost_distribution": dict(Counter(p["cost"] for p in pts).most_common()),
           "predictor": {k2: v for k2, v in rep_c.items() if k2 != "rows"},
           "open_arm": {"scope": "expensive targets", "launches": n, "exact": k,
                        "exact_per_launch": (k / n) if n else None, "wilson95": ci,
                        "break_even": BREAK_EVEN, "verdict": verdict,
                        "usable_per_launch": (exp["n_exact_and_usable"] / n) if n else None,
                        "note": "usable is 0 by construction: a repeated test command is not read-only "
                                "under the committed allowlist. The exact-per-launch rate is the number "
                                "the break-even comparison needs, and it assumes test runs may be "
                                "speculated at all."},
           "firing_rate": {"expensive_points": rep_c["by_cost"]["expensive"]["n_points"],
                           "expensive_launches_per_trace": round(n / len(ids), 3),
                           "coverage_on_expensive": exp["coverage"]}}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "open_arm.json").write_text(json.dumps(out, indent=1))
    (OUT / "rows_open_arm.json").write_text(json.dumps(rep_c["rows"], indent=1))
    print(json.dumps(out, indent=1))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("select", cmd_select), ("normalize", cmd_normalize), ("score", cmd_score)):
        sub.add_parser(name).set_defaults(fn=fn)
    f = sub.add_parser("fetch")
    f.add_argument("--parquet", required=True)
    f.set_defaults(fn=cmd_fetch)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
