"""Offline analysis of the step-1 baseline. Reads logs only; makes no request.

Computes exactly what the plan says step 1 computes:
  - the share of wiki_open calls whose title was the TOP 1 result of the immediately preceding
    wiki_search, and the share in the TOP 3
  - median fetch time against median thinking time before each open

Title matching is the rule committed before any data was collected: equality after strip,
whitespace collapse, casefold, NFKC and underscore-to-space. No fuzzy matching. Redirect
resolution is excluded from the headline, because a prefetcher choosing what to fetch would not
know the redirect target in advance; it is reported separately as a diagnostic.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RUNS = PROJECT_ROOT / "external/wiki/runs/step1_baseline"


def norm_title(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).replace("_", " ")
    return " ".join(s.split()).casefold()


def episodes(d: Path) -> list[dict]:
    return [json.loads(f.read_text()) for f in sorted(d.glob("q*.json"))]


def med(xs):
    return statistics.median(xs) if xs else None


def analyse(eps: list[dict]) -> dict:
    opens, searches = [], []
    top1 = top3 = top10 = eligible = no_search = 0
    top1_r = top3_r = 0
    for ep in eps:
        for c in ep["calls"]:
            if c["tool"] == "wiki_search":
                searches.append(c)
                continue
            if c["tool"] != "wiki_open":
                continue
            opens.append(c)
            ps = c.get("preceding_search")
            if not ps:
                no_search += 1
                continue
            eligible += 1
            titles = [norm_title(t) for t in ps["titles"]]
            want = norm_title(c.get("title_requested", ""))
            got = norm_title(c.get("title_resolved", ""))
            if titles[:1] == [want]:
                top1 += 1
            if want in titles[:3]:
                top3 += 1
            if want in titles:
                top10 += 1
            if titles[:1] == [got]:
                top1_r += 1
            if got in titles[:3]:
                top3_r += 1

    fetch_open = [c["fetch_s"] for c in opens]
    think_open = [c["thinking_window_s"] for c in opens]
    gen_open = [c["thinking_gen_s"] for c in opens]
    totals = [ep["total_latency_s"] for ep in eps]
    fetch_sums = [ep["fetch_s_sum"] for ep in eps]
    return {
        "n_episodes": len(eps),
        "n_ok": sum(1 for e in eps if e["status"] == "ok"),
        "n_capped": sum(1 for e in eps if e["status"] == "call_cap_reached"),
        "n_calls": sum(e["n_calls"] for e in eps),
        "n_searches": len(searches), "n_opens": len(opens),
        "opens_per_episode_median": med([sum(1 for c in e["calls"] if c["tool"] == "wiki_open")
                                         for e in eps]),
        "opens_eligible": eligible, "opens_without_preceding_search": no_search,
        "top1": top1, "top1_rate": top1 / eligible if eligible else None,
        "top3": top3, "top3_rate": top3 / eligible if eligible else None,
        "top10": top10, "top10_rate": top10 / eligible if eligible else None,
        "top1_rate_after_redirects": top1_r / eligible if eligible else None,
        "top3_rate_after_redirects": top3_r / eligible if eligible else None,
        "median_fetch_s_open": med(fetch_open),
        "median_thinking_window_s_before_open": med(think_open),
        "median_thinking_gen_s_before_open": med(gen_open),
        "median_fetch_s_search": med([c["fetch_s"] for c in searches]),
        "ratio_thinking_over_fetch": (med(think_open) / med(fetch_open))
                                     if fetch_open and med(fetch_open) else None,
        "median_total_latency_s": med(totals),
        "median_fetch_sum_s": med(fetch_sums),
        "fetch_share_of_task_time_median": med([e["fetch_s_sum"] / e["total_latency_s"]
                                                for e in eps if e["total_latency_s"]]),
        "opens_whose_fetch_exceeds_its_window": sum(
            1 for c in opens if c["fetch_s"] > c["thinking_window_s"]),
        "missing_pages": sum(1 for c in opens if c.get("missing")),
        "http_non_200": sum(1 for e in eps for c in e["calls"] if c.get("http_status") != 200),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", default=str(RUNS))
    a = ap.parse_args(argv)
    d = Path(a.runs)
    eps = episodes(d)
    if not eps:
        raise SystemExit(f"no episodes in {d}")
    r = analyse(eps)
    (d / "step1_analysis.json").write_text(json.dumps(r, indent=1))

    print(f"STEP 1 BASELINE - {r['n_episodes']} episodes, no speculation, nothing excluded")
    print(f"  episodes ok {r['n_ok']}, hit the 15-call cap {r['n_capped']}")
    print(f"  calls {r['n_calls']}: {r['n_searches']} search, {r['n_opens']} open "
          f"(median {r['opens_per_episode_median']:g} opens per episode)")
    print(f"\nPREDICTABILITY of the opened title, among the {r['opens_eligible']} opens that "
          f"followed a search")
    print(f"  opens with no preceding search: {r['opens_without_preceding_search']} "
          f"(excluded from the rates below)")
    for k, lab in (("top1", "top 1"), ("top3", "top 3"), ("top10", "top 10")):
        n, rate = r[k], r[f"{k}_rate"]
        print(f"  title was the {lab:6s} result: {n:3d}/{r['opens_eligible']:<3d} "
              f"= {100 * rate:5.1f}%" if rate is not None else f"  {lab}: n/a")
    print(f"  diagnostic, after redirect resolution: top 1 "
          f"{100 * (r['top1_rate_after_redirects'] or 0):.1f}%, top 3 "
          f"{100 * (r['top3_rate_after_redirects'] or 0):.1f}%")
    print(f"\nTIME, per open")
    print(f"  median fetch                     {r['median_fetch_s_open']:.3f} s")
    print(f"  median thinking window before it {r['median_thinking_window_s_before_open']:.3f} s "
          f"(generation only: {r['median_thinking_gen_s_before_open']:.3f} s)")
    print(f"  thinking / fetch                 {r['ratio_thinking_over_fetch']:.1f}x")
    print(f"  opens whose fetch outlasts its window: "
          f"{r['opens_whose_fetch_exceeds_its_window']}/{r['n_opens']}")
    print(f"  median search fetch              {r['median_fetch_s_search']:.3f} s")
    print(f"\nPER EPISODE")
    print(f"  median total latency   {r['median_total_latency_s']:.1f} s")
    print(f"  median time fetching   {r['median_fetch_sum_s']:.1f} s "
          f"= {100 * r['fetch_share_of_task_time_median']:.1f}% of task time")
    print(f"\nintegrity: missing pages {r['missing_pages']}, non-200 responses "
          f"{r['http_non_200']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
