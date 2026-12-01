"""Offline analysis of step 2. Reads logs only; makes no request.

Reports exactly what the plan says step 2 reports: hit rate per open, median paired time saved
per task, share of task time spent fetching, HotpotQA exact match and F1 per condition, the extra
requests prefetching cost, and whether episodes in second position were faster.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import string
import sys
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pilot.wiki.report import norm_title  # noqa: E402

RUNS = PROJECT_ROOT / "external/wiki/runs/step2"


# ------------------------------------------------------------------ HotpotQA scoring

def norm_answer(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = "".join(ch for ch in s if ch not in set(string.punctuation))
    s = re.sub(r"\b(a|an|the)\b", " ", s)
    return " ".join(s.split())


def extract_answer(final_text: str) -> str:
    m = re.findall(r"ANSWER:\s*(.+)", final_text or "")
    return m[-1].strip() if m else (final_text or "").strip()


def em_f1(pred: str, gold: str) -> tuple[float, float]:
    p, g = norm_answer(pred), norm_answer(gold)
    em = 1.0 if p == g else 0.0
    pt, gt = p.split(), g.split()
    common = sum(min(pt.count(w), gt.count(w)) for w in set(pt))
    if not common:
        return em, 0.0
    pr, rc = common / len(pt), common / len(gt)
    return em, 2 * pr * rc / (pr + rc)


def med(xs):
    return statistics.median(xs) if xs else None


def analyse(eps: list[dict]) -> dict:
    by_cond: dict[str, list[dict]] = {}
    by_q: dict[int, dict[str, dict]] = {}
    for e in eps:
        by_cond.setdefault(e["condition"], []).append(e)
        by_q.setdefault(e["draw_rank"], {})[e["condition"]] = e

    out = {"n_episodes": len(eps), "n_questions": len(by_q),
           "all_ok": all(e["status"] == "ok" for e in eps),
           "n_capped": sum(1 for e in eps if e["status"] == "call_cap_reached"),
           "conditions": {}}

    for cond, es in sorted(by_cond.items()):
        opens = [c for e in es for c in e["calls"] if c["tool"] == "wiki_open"]
        scored = [em_f1(extract_answer(e.get("final_text")), e["gold_answer"]) for e in es]
        served = [c for c in opens if c.get("served_from_prefetch")]
        eligible = [c for c in opens if c.get("preceding_search")]
        top3 = sum(1 for c in eligible
                   if norm_title(c["title_requested"])
                   in [norm_title(t) for t in c["preceding_search"]["titles"][:3]])
        out["conditions"][cond] = {
            "n_episodes": len(es),
            "median_total_latency_s": med([e["total_latency_s"] for e in es]),
            "median_fetch_s_sum": med([e["fetch_s_sum"] for e in es]),
            "fetch_share_of_task_time_median": med(
                [e["fetch_s_sum"] / e["total_latency_s"] for e in es if e["total_latency_s"]]),
            "fetch_share_of_task_time_pooled": (sum(e["fetch_s_sum"] for e in es)
                                                / sum(e["total_latency_s"] for e in es)),
            "n_calls": sum(e["n_calls"] for e in es),
            "n_opens": len(opens), "n_searches": sum(1 for e in es for c in e["calls"]
                                                     if c["tool"] == "wiki_search"),
            "episodes_with_no_open": sum(1 for e in es
                                         if not [c for c in e["calls"]
                                                 if c["tool"] == "wiki_open"]),
            "opens_eligible": len(eligible),
            "top3_rate": top3 / len(eligible) if eligible else None,
            "exact_match": statistics.mean([x[0] for x in scored]) if scored else None,
            "f1": statistics.mean([x[1] for x in scored]) if scored else None,
            "api_requests_in_episodes": sum(e.get("api_requests_in_episode") or 0 for e in es),
            "verification_requests": sum(e.get("verification_requests") or 0 for e in es),
            "prefetch_hits": len(served),
            "hit_rate_per_open": len(served) / len(opens) if opens else None,
            "hit_finished": sum(1 for c in served if c.get("prefetch_state") == "hit_finished"),
            "hit_running": sum(1 for c in served if c.get("prefetch_state") == "hit_running"),
            "median_wait_on_inflight_s": med([c["prefetch_wait_s"] for c in served
                                              if c.get("prefetch_state") == "hit_running"]),
            "median_fetch_s_open_served": med([c["fetch_s"] for c in served]),
            "median_fetch_s_open_direct": med([c["fetch_s"] for c in opens
                                               if not c.get("served_from_prefetch")]),
            "prefetch_launched": sum((e.get("prefetch") or {}).get("launched", 0) for e in es),
            "prefetch_cancelled_before_start": sum(
                (e.get("prefetch") or {}).get("cancelled_before_start", 0) for e in es),
            "prefetch_abandoned": sum(
                (e.get("prefetch") or {}).get("abandoned_in_flight_or_done", 0) for e in es),
            "byte_identity_checks": sum(len(e.get("byte_identity_checks") or []) for e in es),
            "byte_identity_mismatches": sum(
                1 for e in es for c in (e.get("byte_identity_checks") or [])
                if not c["identical"]),
        }

    paired, paired_pf_first, paired_pf_second = [], [], []
    for r, d in sorted(by_q.items()):
        if "none" not in d or "prefetch" not in d:
            continue
        diff = d["prefetch"]["total_latency_s"] - d["none"]["total_latency_s"]
        paired.append(diff)
        (paired_pf_first if d["prefetch"]["position"] == 1 else paired_pf_second).append(diff)
    out["paired"] = {
        "n_pairs": len(paired),
        "median_prefetch_minus_none_s": med(paired),
        "mean_prefetch_minus_none_s": statistics.mean(paired) if paired else None,
        "questions_favouring_prefetch": sum(1 for x in paired if x < 0),
        "median_when_prefetch_ran_first_s": med(paired_pf_first),
        "median_when_prefetch_ran_second_s": med(paired_pf_second),
        "n_prefetch_first": len(paired_pf_first), "n_prefetch_second": len(paired_pf_second),
    }
    p1 = [e["total_latency_s"] for e in eps if e["position"] == 1]
    p2 = [e["total_latency_s"] for e in eps if e["position"] == 2]
    out["position_effect"] = {
        "median_position_1_s": med(p1), "median_position_2_s": med(p2),
        "median_difference_2_minus_1_s": (med(p2) - med(p1)) if p1 and p2 else None,
        "n_position_1": len(p1), "n_position_2": len(p2),
        "note": "Across episodes, not paired: each question contributes one episode to each "
                "position, but in a condition the randomization chose.",
    }
    n_req = out["conditions"].get("none", {}).get("api_requests_in_episodes", 0)
    p_req = out["conditions"].get("prefetch", {}).get("api_requests_in_episodes", 0)
    out["request_overhead"] = {
        "requests_none": n_req, "requests_prefetch": p_req, "extra": p_req - n_req,
        "ratio": p_req / n_req if n_req else None,
        "verification_excluded": out["conditions"].get("prefetch", {}).get(
            "verification_requests", 0),
    }
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", default=str(RUNS))
    a = ap.parse_args(argv)
    d = Path(a.runs)
    eps = [json.loads(f.read_text()) for f in sorted(d.glob("q*_*.json"))]
    if not eps:
        raise SystemExit(f"no episodes in {d}")
    r = analyse(eps)
    (d / "step2_analysis.json").write_text(json.dumps(r, indent=1))

    n, p = r["conditions"].get("none", {}), r["conditions"].get("prefetch", {})
    print(f"STEP 2 - {r['n_questions']} questions x 2 conditions = {r['n_episodes']} episodes, "
          f"nothing excluded")
    print(f"  all ok: {r['all_ok']}, hit the call cap: {r['n_capped']}")
    print(f"\n{'':34s} {'none':>12s} {'prefetch':>12s}")
    for lab, key, fmt in (
            ("median total latency (s)", "median_total_latency_s", "{:12.2f}"),
            ("median time fetching (s)", "median_fetch_s_sum", "{:12.2f}"),
            ("fetch share of task time (median)", "fetch_share_of_task_time_median", "{:11.1%}"),
            ("fetch share of task time (pooled)", "fetch_share_of_task_time_pooled", "{:11.1%}"),
            ("opens", "n_opens", "{:12d}"),
            ("episodes with no open", "episodes_with_no_open", "{:12d}"),
            ("top-3 rate of opened title", "top3_rate", "{:11.1%}"),
            ("exact match", "exact_match", "{:12.3f}"),
            ("F1", "f1", "{:12.3f}"),
            ("API requests in episodes", "api_requests_in_episodes", "{:12d}")):
        vn, vp = n.get(key), p.get(key)
        sn = fmt.format(vn) if vn is not None else f"{'-':>12s}"
        sp = fmt.format(vp) if vp is not None else f"{'-':>12s}"
        print(f"  {lab:32s} {sn} {sp}")

    print(f"\nPREFETCH HIT RATE")
    print(f"  opens served from a prefetch: {p.get('prefetch_hits')}/{p.get('n_opens')} "
          f"= {100 * (p.get('hit_rate_per_open') or 0):.1f}%")
    print(f"    already finished {p.get('hit_finished')}, still in flight {p.get('hit_running')} "
          f"(median wait {p.get('median_wait_on_inflight_s') or 0:.3f} s)")
    def s3(v):
        return f"{v:.3f} s" if v is not None else "n/a"
    print(f"  median open cost: served {s3(p.get('median_fetch_s_open_served'))} vs "
          f"direct {s3(p.get('median_fetch_s_open_direct'))}")

    pr = r["paired"]
    print(f"\nPAIRED, prefetch - none, over {pr['n_pairs']} questions")
    print(f"  median {pr['median_prefetch_minus_none_s']:+.2f} s   "
          f"mean {pr['mean_prefetch_minus_none_s']:+.2f} s   "
          f"questions favouring prefetch {pr['questions_favouring_prefetch']}/{pr['n_pairs']}")
    def sgn(v):
        return f"{v:+.2f} s" if v is not None else "n/a (no questions in this group)"
    print(f"  when prefetch ran first  ({pr['n_prefetch_first']:2d} questions): "
          f"{sgn(pr['median_when_prefetch_ran_first_s'])}")
    print(f"  when prefetch ran second ({pr['n_prefetch_second']:2d} questions): "
          f"{sgn(pr['median_when_prefetch_ran_second_s'])}")

    pe = r["position_effect"]
    if pe["median_difference_2_minus_1_s"] is not None:
        print(f"\nPOSITION EFFECT  median position 1 {pe['median_position_1_s']:.2f} s, "
              f"position 2 {pe['median_position_2_s']:.2f} s, "
              f"difference {pe['median_difference_2_minus_1_s']:+.2f} s")

    ro = r["request_overhead"]
    print(f"\nREQUEST OVERHEAD  none {ro['requests_none']}, prefetch {ro['requests_prefetch']}, "
          f"extra {ro['extra']:+d} ({ro['ratio']:.2f}x)")
    print(f"  prefetches launched {p.get('prefetch_launched')}, "
          f"cancelled before start {p.get('prefetch_cancelled_before_start')}, "
          f"abandoned in flight or done {p.get('prefetch_abandoned')}")
    print(f"  verification requests, excluded above: {ro['verification_excluded']}")
    print(f"\nBYTE IDENTITY  {p.get('byte_identity_checks')} bodies checked, "
          f"{p.get('byte_identity_mismatches')} mismatches")
    return 0


if __name__ == "__main__":
    sys.exit(main())
