#!/usr/bin/env python3
"""Widened generation-speed sweep of the modeled multi-turn speculation estimate.

MODELED, NOT MEASURED. No tool is executed and no agent is run. The duration table, token
calibration, decision-point rule and predictors come unchanged from
config/audit/multiturn_model_rules.json; only the generation rate varies, on the middle duration
row. EXTRAPOLATION is any speed outside the measured 6.65-11.42 tokens/s, in either direction.

Plan: config/audit/multiturn_speed_sweep2.json, committed before this was run.
"""
import argparse
import json
import math
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pilot.multiturn_model import model_trace, traces  # noqa: E402

RULES = PROJECT_ROOT / "config/audit/multiturn_model_rules.json"
PLAN = PROJECT_ROOT / "config/audit/multiturn_speed_sweep2.json"
OUT = PROJECT_ROOT / "reports/multiturn_model"
SVG = PROJECT_ROOT / "docs/multiturn_speed_sweep2.svg"


def point(pop, rules, level, rate, lo, hi) -> dict:
    rs = [model_trace(n, rules, level, rate) for _, n in pop]
    base = sum(r["modeled_baseline_s"] for r in rs)
    tool = sum(r["modeled_tool_s"] for r in rs)
    unc = sum(r["oracle_unconstrained_saving_s"] for r in rs)
    ro = sum(r["oracle_unconstrained_readonly_saving_s"] for r in rs)
    pred = sum(r["predictor_saving_s"] for r in rs)
    inside = lo <= rate <= hi
    return {
        "tokens_per_s": rate,
        "extrapolated": not inside,
        "note": "measured range" if inside else
                ("EXTRAPOLATION - below the measured range" if rate < lo else
                 "EXTRAPOLATION - above the measured range"),
        "modeled_baseline_s": base,
        "modeled_think_s": sum(r["modeled_think_s"] for r in rs),
        "q1_tool_s": tool, "q1_tool_share": tool / base,
        "q2_overlap_ceiling_s": unc, "q2_overlap_ceiling_share": unc / base,
        "q3_overlap_ceiling_readonly_s": ro, "q3_overlap_ceiling_readonly_share": ro / base,
        "q4_predictor_s": pred, "q4_predictor_share": pred / base,
        "committed_oracle_s": sum(r["oracle_saving_s"] for r in rs),
        "q2_share_of_tool_time": unc / tool if tool else None,
    }


def run(rules: dict, plan: dict) -> dict:
    pop = traces()
    level = plan["unchanged"]["duration_level"].split()[0]
    lo, hi = plan["sweep"]["measured_range"]
    rows = [point(pop, rules, level, r, lo, hi) for r in plan["sweep"]["tokens_per_s"]]

    peak = max(rows, key=lambda r: r["q2_overlap_ceiling_share"])
    at_endpoint = peak["tokens_per_s"] in (rows[0]["tokens_per_s"], rows[-1]["tokens_per_s"])
    dense = []
    if at_endpoint:                       # declared in the plan before running
        rates = [0.5 * (5000 / 0.5) ** (i / 59) for i in range(60)]
        dense = [point(pop, rules, level, round(r, 4), lo, hi) for r in rates]
        dpeak = max(dense, key=lambda r: r["q2_overlap_ceiling_share"])
    else:
        dpeak = peak
    return {
        "status": "MODELED - no tool executed, no agent run, no latency measured",
        "duration_level": level, "n_traces": len(pop),
        "measured_range_tokens_per_s": [lo, hi], "measured_point_tokens_per_s": 10.73,
        "extrapolation_warning": "Every row flagged extrapolated is arithmetic, not an "
                                 "observation. Only 10.73 tokens/s lies inside the range this "
                                 "project has measured.",
        "rows": rows,
        "peak_on_requested_grid": {"tokens_per_s": peak["tokens_per_s"],
                                   "q2_share": peak["q2_overlap_ceiling_share"],
                                   "at_grid_endpoint": at_endpoint},
        "dense_scan_ran": bool(dense),
        "peak_dense": {"tokens_per_s": dpeak["tokens_per_s"],
                       "q2_share": dpeak["q2_overlap_ceiling_share"],
                       "q2_s": dpeak["q2_overlap_ceiling_s"],
                       "baseline_s": dpeak["modeled_baseline_s"],
                       "extrapolated": dpeak["extrapolated"]},
        "dense_rows": dense,
    }


# ------------------------------------------------------------------ plot (stdlib only)

W, H = 780, 560
L, R = 78, 26
P1T, P1B = 58, 268          # panel 1: seconds
P2T, P2B = 322, 500         # panel 2: share


def _x(rate, rmin, rmax):
    lo, hi = math.log10(rmin), math.log10(rmax)
    return L + (math.log10(rate) - lo) / (hi - lo) * (W - L - R)


def draw(res: dict, path: Path) -> None:
    rows = res["rows"]
    rates = [r["tokens_per_s"] for r in rows]
    rmin, rmax = min(rates), max(rates)
    mlo, mhi = res["measured_range_tokens_per_s"]
    smax = max(r["q2_overlap_ceiling_s"] for r in rows) * 1.2
    pmax = max(r["q2_overlap_ceiling_share"] for r in rows) * 1.25

    def yv(v, vmax, top, bot):
        return bot - (v / vmax) * (bot - top)

    g = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
         f'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
         f'<text x="18" y="26" font-size="14" font-weight="600" fill="#1a1a1a">'
         f'MODELED: speculative overlap ceiling vs generation speed</text>',
         f'<text x="18" y="44" font-size="10.5" fill="#6b6b6b">392 traces, middle duration table. '
         f'Sum of min(thinking window, tool time). No tool executed, no latency measured.</text>']

    for (top, bot, vmax, key, label, colour, fmt) in (
            (P1T, P1B, smax, "q2_overlap_ceiling_s", "overlap ceiling (seconds)", "#b5572f", "s"),
            (P2T, P2B, pmax, "q2_overlap_ceiling_share", "overlap ceiling (share of task time)",
             "#2f6fb5", "%")):
        xa, xb = _x(mlo, rmin, rmax), _x(mhi, rmin, rmax)
        g.append(f'<rect x="{xa:.1f}" y="{top}" width="{xb - xa:.1f}" height="{bot - top}" '
                 f'fill="#dfeadd"/>')
        g.append(f'<text x="{(xa + xb) / 2:.1f}" y="{top - 5}" font-size="9.5" fill="#4a7a52" '
                 f'text-anchor="middle">measured</text>')
        g.append(f'<text x="{L + 4}" y="{top + 14}" font-size="11.5" font-weight="600" '
                 f'fill="#333">{label}</text>')
        g.append(f'<text x="{L - 6}" y="{top + 4}" font-size="9.5" fill="#9a8f78" '
                 f'text-anchor="end">EXTRAP</text>')
        for i in range(5):
            v = vmax * i / 4
            y = yv(v, vmax, top, bot)
            g.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" stroke="#ececec"/>')
            txt = f"{v / 1000:.0f}k" if fmt == "s" and v >= 1000 else (
                f"{v:.0f}" if fmt == "s" else f"{100 * v:.1f}%")
            g.append(f'<text x="{L - 8}" y="{y + 4:.1f}" font-size="10" fill="#555" '
                     f'text-anchor="end">{txt}</text>')
        g.append(f'<line x1="{L}" y1="{bot}" x2="{W - R}" y2="{bot}" stroke="#333"/>')
        g.append(f'<line x1="{L}" y1="{top}" x2="{L}" y2="{bot}" stroke="#333"/>')
        pts = " ".join(f"{_x(r['tokens_per_s'], rmin, rmax):.1f},"
                       f"{yv(r[key], vmax, top, bot):.1f}" for r in rows)
        g.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="2.5"/>')
        for r in rows:
            x, y = _x(r["tokens_per_s"], rmin, rmax), yv(r[key], vmax, top, bot)
            g.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{colour}"/>')
            lab = f"{r[key]:.0f}" if fmt == "s" else f"{100 * r[key]:.2f}%"
            g.append(f'<text x="{x:.1f}" y="{y - 10:.1f}" font-size="9.5" fill="{colour}" '
                     f'text-anchor="middle">{lab}</text>')
            g.append(f'<line x1="{x:.1f}" y1="{bot}" x2="{x:.1f}" y2="{bot + 4}" stroke="#333"/>')
            g.append(f'<text x="{x:.1f}" y="{bot + 16}" font-size="10" fill="#555" '
                     f'text-anchor="middle">{r["tokens_per_s"]:g}</text>')

    # mark the peak on the share panel
    pk = res["peak_dense"]
    if rmin <= pk["tokens_per_s"] <= rmax:
        xp = _x(pk["tokens_per_s"], rmin, rmax)
        yp = yv(pk["q2_share"], pmax, P2T, P2B)
        g.append(f'<line x1="{xp:.1f}" y1="{P2T}" x2="{xp:.1f}" y2="{P2B}" stroke="#7a3fa0" '
                 f'stroke-width="1.5" stroke-dasharray="4,3"/>')
        g.append(f'<circle cx="{xp:.1f}" cy="{yp:.1f}" r="5" fill="none" stroke="#7a3fa0" '
                 f'stroke-width="2"/>')
        g.append(f'<text x="{xp - 8:.1f}" y="{P2T + 30}" font-size="10" fill="#7a3fa0" '
                 f'text-anchor="end">peak {pk["tokens_per_s"]:g} tok/s</text>')
    else:
        g.append(f'<text x="{W - R - 4}" y="{P2T + 30}" font-size="10" fill="#7a3fa0" '
                 f'text-anchor="end">share still rising at {rmax:g} tok/s; '
                 f'peak {pk["tokens_per_s"]:g} tok/s (off scale)</text>')

    g.append(f'<text x="{(L + W - R) / 2:.0f}" y="{H - 14}" font-size="11" fill="#333" '
             f'text-anchor="middle">generation speed (tokens per second, log scale) - '
             f'everything outside the shaded band is extrapolation</text>')
    g.append("</svg>")
    path.write_text("\n".join(g) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)
    rules, plan = json.loads(RULES.read_text()), json.loads(PLAN.read_text())
    res = run(rules, plan)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "speed_sweep2.json").write_text(json.dumps(res, indent=1))
    draw(res, SVG)

    print(f"MODELED sweep, {res['n_traces']} traces, {res['duration_level']} duration table.\n")
    print(f"{'tok/s':>7s} {'':>6s} {'baseline_s':>11s} | {'(1) tool_s':>10s} {'(1)%':>7s} | "
          f"{'(2) ceil_s':>10s} {'(2)%':>7s} | {'(3) RO_s':>8s} {'(3)%':>7s} | "
          f"{'(4) pred_s':>10s} {'(4)%':>8s}")
    for r in res["rows"]:
        flag = "EXTRAP" if r["extrapolated"] else "meas."
        print(f"{r['tokens_per_s']:7g} {flag:>6s} {r['modeled_baseline_s']:11.0f} | "
              f"{r['q1_tool_s']:10.0f} {100 * r['q1_tool_share']:6.2f}% | "
              f"{r['q2_overlap_ceiling_s']:10.0f} {100 * r['q2_overlap_ceiling_share']:6.2f}% | "
              f"{r['q3_overlap_ceiling_readonly_s']:8.1f} "
              f"{100 * r['q3_overlap_ceiling_readonly_share']:6.3f}% | "
              f"{r['q4_predictor_s']:10.2f} {100 * r['q4_predictor_share']:7.4f}%")
    p, pd = res["peak_on_requested_grid"], res["peak_dense"]
    print(f"\npeak of (2) as a share on the requested grid: {p['tokens_per_s']:g} tok/s "
          f"({100 * p['q2_share']:.2f}%)" + ("  [grid endpoint]" if p["at_grid_endpoint"] else ""))
    if res["dense_scan_ran"]:
        print(f"peak located by the declared dense scan: {pd['tokens_per_s']:g} tok/s "
              f"({100 * pd['q2_share']:.2f}%, {pd['q2_s']:.0f} s of {pd['baseline_s']:.0f} s)"
              + ("  EXTRAPOLATION" if pd["extrapolated"] else ""))
    print(f"\nEXTRAP = outside the measured 6.65-11.42 tok/s, in either direction.")
    print(f"plot: {SVG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
