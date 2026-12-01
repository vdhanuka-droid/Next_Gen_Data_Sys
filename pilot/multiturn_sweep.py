#!/usr/bin/env python3
"""Generation-speed sweep of the modeled multi-turn speculation estimate.

MODELED, NOT MEASURED. No tool is executed and no agent is run. The duration table, token
calibration, decision-point rule and predictors are taken unchanged from
config/audit/multiturn_model_rules.json; only the generation rate varies, on the middle duration
row. Speeds above the measured maximum of 11.42 tokens/s are EXTRAPOLATION and are flagged.

Plan: config/audit/multiturn_speed_sweep.json, committed before this was run.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pilot.multiturn_model import model_trace, traces  # noqa: E402

RULES = PROJECT_ROOT / "config/audit/multiturn_model_rules.json"
PLAN = PROJECT_ROOT / "config/audit/multiturn_speed_sweep.json"
OUT = PROJECT_ROOT / "reports/multiturn_model"
SVG = PROJECT_ROOT / "docs/multiturn_speed_sweep.svg"


def sweep(rules: dict, plan: dict) -> dict:
    pop = traces()
    level = plan["unchanged"]["duration_level"].split()[0]        # "middle"
    hi = plan["sweep"]["measured_range"][1]
    rows = []
    for rate in plan["sweep"]["tokens_per_s"]:
        rs = [model_trace(n, rules, level, rate) for _, n in pop]
        base = sum(r["modeled_baseline_s"] for r in rs)
        tool = sum(r["modeled_tool_s"] for r in rs)
        unc = sum(r["oracle_unconstrained_saving_s"] for r in rs)
        ro = sum(r["oracle_unconstrained_readonly_saving_s"] for r in rs)
        cmt = sum(r["oracle_saving_s"] for r in rs)
        pred = sum(r["predictor_saving_s"] for r in rs)
        rows.append({
            "tokens_per_s": rate,
            "extrapolated": rate > hi,
            "note": "EXTRAPOLATION - outside the measured range" if rate > hi else "measured range",
            "modeled_baseline_s": base,
            "modeled_think_s": sum(r["modeled_think_s"] for r in rs),
            "modeled_tool_s": tool,
            "tool_share": tool / base,
            "oracle_unconstrained_s": unc, "oracle_unconstrained_share": unc / base,
            "oracle_readonly_s": ro, "oracle_readonly_share": ro / base,
            "oracle_committed_s": cmt, "oracle_committed_share": cmt / base,
            "predictor_s": pred, "predictor_share": pred / base,
            "oracle_share_of_tool_time": unc / tool if tool else None,
            "per_trace_oracle_share_median": statistics.median(
                [r["oracle_unconstrained_saving_s"] / r["modeled_baseline_s"] for r in rs]),
        })
    return {"status": "MODELED - no tool executed, no agent run, no latency measured",
            "duration_level": level, "n_traces": len(pop),
            "measured_range_tokens_per_s": plan["sweep"]["measured_range"],
            "measured_point_tokens_per_s": plan["sweep"]["measured_point"],
            "extrapolation_warning": "Rows flagged extrapolated are arithmetic, not observations. "
                                     "This project has measured no generator above 11.42 tokens/s.",
            "rows": rows}


# ------------------------------------------------------------------ plot (stdlib only)

W, H = 760, 430
L, R, T, B = 70, 24, 46, 58


def _x(rate, rmin, rmax):
    import math
    lo, hi = math.log10(rmin), math.log10(rmax)
    return L + (math.log10(rate) - lo) / (hi - lo) * (W - L - R)


def _y(v, vmax):
    return H - B - (v / vmax) * (H - T - B)


def draw(res: dict, path: Path) -> None:
    rows = res["rows"]
    rates = [r["tokens_per_s"] for r in rows]
    rmin, rmax = min(rates), max(rates)
    vmax = max(max(r["tool_share"] for r in rows),
               max(r["oracle_unconstrained_share"] for r in rows)) * 1.18
    meas_hi = res["measured_range_tokens_per_s"][1]
    xs_meas = _x(meas_hi, rmin, rmax)

    def poly(key, colour, dash=""):
        pts = " ".join(f"{_x(r['tokens_per_s'], rmin, rmax):.1f},"
                       f"{_y(r[key], vmax):.1f}" for r in rows)
        d = f' stroke-dasharray="{dash}"' if dash else ""
        return (f'<polyline points="{pts}" fill="none" stroke="{colour}" '
                f'stroke-width="2.5"{d}/>')

    def dots(key, colour):
        return "".join(
            f'<circle cx="{_x(r["tokens_per_s"], rmin, rmax):.1f}" '
            f'cy="{_y(r[key], vmax):.1f}" r="4" fill="{colour}"/>' for r in rows)

    g = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
         f'viewBox="0 0 {W} {H}" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif">',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
         # extrapolated region
         f'<rect x="{xs_meas:.1f}" y="{T}" width="{W - R - xs_meas:.1f}" height="{H - T - B}" '
         f'fill="#f4f1ea"/>',
         f'<text x="{(xs_meas + W - R) / 2:.0f}" y="{T + 16}" font-size="11" fill="#9a8f78" '
         f'text-anchor="middle">EXTRAPOLATION - outside the measured range</text>',
         f'<line x1="{xs_meas:.1f}" y1="{T}" x2="{xs_meas:.1f}" y2="{H - B}" '
         f'stroke="#c9bfa8" stroke-width="1" stroke-dasharray="3,3"/>',
         f'<text x="18" y="24" font-size="13" font-weight="600" fill="#1a1a1a">'
         f'MODELED: tool share and oracle saving vs generation speed</text>',
         f'<text x="18" y="40" font-size="10.5" fill="#6b6b6b">'
         f'392 traces, middle duration table. No tool executed, no latency measured.</text>']
    # axes
    g.append(f'<line x1="{L}" y1="{H - B}" x2="{W - R}" y2="{H - B}" stroke="#333" stroke-width="1"/>')
    g.append(f'<line x1="{L}" y1="{T}" x2="{L}" y2="{H - B}" stroke="#333" stroke-width="1"/>')
    for frac in range(0, 6):
        v = vmax * frac / 5
        y = _y(v, vmax)
        g.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W - R}" y2="{y:.1f}" stroke="#e8e8e8" '
                 f'stroke-width="1"/>')
        g.append(f'<text x="{L - 8}" y="{y + 4:.1f}" font-size="10.5" fill="#555" '
                 f'text-anchor="end">{100 * v:.0f}%</text>')
    for r in rows:
        x = _x(r["tokens_per_s"], rmin, rmax)
        g.append(f'<line x1="{x:.1f}" y1="{H - B}" x2="{x:.1f}" y2="{H - B + 5}" stroke="#333"/>')
        g.append(f'<text x="{x:.1f}" y="{H - B + 19}" font-size="10.5" fill="#555" '
                 f'text-anchor="middle">{r["tokens_per_s"]:g}</text>')
    g.append(f'<text x="{(L + W - R) / 2:.0f}" y="{H - 14}" font-size="11" fill="#333" '
             f'text-anchor="middle">generation speed (tokens per second, log scale)</text>')
    # measured point
    xm = _x(res["measured_point_tokens_per_s"], rmin, rmax)
    g.append(f'<text x="{xm:.1f}" y="{H - B + 34}" font-size="10" fill="#2a6f4e" '
             f'text-anchor="middle">measured</text>')
    g.append(poly("tool_share", "#2f6fb5"))
    g.append(poly("oracle_unconstrained_share", "#b5572f", "6,4"))
    g.append(dots("tool_share", "#2f6fb5"))
    g.append(dots("oracle_unconstrained_share", "#b5572f"))
    # value labels
    for r in rows:
        x = _x(r["tokens_per_s"], rmin, rmax)
        g.append(f'<text x="{x:.1f}" y="{_y(r["tool_share"], vmax) - 10:.1f}" font-size="10" '
                 f'fill="#2f6fb5" text-anchor="middle">{100 * r["tool_share"]:.1f}%</text>')
        g.append(f'<text x="{x:.1f}" y="{_y(r["oracle_unconstrained_share"], vmax) + 17:.1f}" '
                 f'font-size="10" fill="#b5572f" text-anchor="middle">'
                 f'{100 * r["oracle_unconstrained_share"]:.1f}%</text>')
    # legend
    g.append(f'<line x1="{L + 8}" y1="{T + 12}" x2="{L + 38}" y2="{T + 12}" stroke="#2f6fb5" '
             f'stroke-width="2.5"/>')
    g.append(f'<text x="{L + 44}" y="{T + 16}" font-size="11" fill="#333">'
             f'tool execution share of task time</text>')
    g.append(f'<line x1="{L + 8}" y1="{T + 30}" x2="{L + 38}" y2="{T + 30}" stroke="#b5572f" '
             f'stroke-width="2.5" stroke-dasharray="6,4"/>')
    g.append(f'<text x="{L + 44}" y="{T + 34}" font-size="11" fill="#333">'
             f'unconstrained-oracle saving (upper bound)</text>')
    g.append("</svg>")
    path.write_text("\n".join(g) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)
    rules, plan = json.loads(RULES.read_text()), json.loads(PLAN.read_text())
    res = sweep(rules, plan)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "speed_sweep.json").write_text(json.dumps(res, indent=1))
    draw(res, SVG)
    print(f"MODELED sweep, {res['n_traces']} traces, {res['duration_level']} duration table.")
    print(f"{'tok/s':>7s} {'':>3s} {'baseline_s':>11s} {'tool%':>7s} {'oracle_s':>9s} "
          f"{'oracle%':>8s} {'RO_s':>6s} {'RO%':>6s} {'pred_s':>7s} {'pred%':>7s}")
    for r in res["rows"]:
        flag = "EXT" if r["extrapolated"] else ""
        print(f"{r['tokens_per_s']:7g} {flag:>3s} {r['modeled_baseline_s']:11.0f} "
              f"{100 * r['tool_share']:6.2f}% {r['oracle_unconstrained_s']:9.0f} "
              f"{100 * r['oracle_unconstrained_share']:7.2f}% {r['oracle_readonly_s']:6.1f} "
              f"{100 * r['oracle_readonly_share']:5.3f}% {r['predictor_s']:7.2f} "
              f"{100 * r['predictor_share']:6.4f}%")
    print("\nEXT = extrapolation outside the measured range (max measured 11.42 tok/s).")
    print(f"plot: {SVG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
