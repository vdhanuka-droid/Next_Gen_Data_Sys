"""Step 2 of the Wikipedia prefetch experiment: conditions `none` and `prefetch`.

Two episodes per question, order randomized per question with a committed seed, position recorded
so the position effect can be reported.

  none      nothing is prefetched; identical to the step-1 baseline path
  prefetch  when a search returns, the top 3 titles are fetched in the background; a matching
            wiki_open is served from that result, waiting if the fetch is still in flight;
            prefetches that do not match are released when the agent issues its next call

Cancellation, stated honestly: a queued prefetch that has not started is cancelled outright. One
already in flight cannot be killed through urllib without tearing down its socket, so it is
abandoned - its result is discarded and never served - and the episode records that it was still
running, because it still occupied a slot of the shared concurrency cap. Both counts are reported.

Byte identity: every body served from a prefetch is re-fetched directly after the episode, with
identical request parameters, and the two sha256 values are compared. A mismatch is recorded and
reported loudly; it cannot be caught before serving without a blocking fetch that would defeat
the experiment, and a genuine page edit between the two fetches is indistinguishable from a
harness fault, so any mismatch is reported rather than explained away.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pilot.wiki.client import Client, EXTRACT_CHARS, SEARCH_LIMIT  # noqa: E402
from pilot.wiki.agent import CALL_CAP, MODEL, SYSTEM, TOOLS, chat  # noqa: E402
from pilot.wiki.report import norm_title  # noqa: E402

SAMPLE = PROJECT_ROOT / "config/wiki/question_sample40.json"
OUT = PROJECT_ROOT / "external/wiki/runs/step2"
ORDER_SEED = 20261202
PREFETCH_TOP = 3


class Prefetcher:
    """Top-3 background fetches per search, with serve-or-wait and release-on-next-call."""

    def __init__(self, client: Client, t0: float):
        self.client, self.t0 = client, t0
        self.pool = ThreadPoolExecutor(max_workers=PREFETCH_TOP)
        self.lock = threading.Lock()
        self.inflight: dict[str, dict] = {}      # normalized title -> entry
        self.events: list[dict] = []
        self.n_launched = self.n_served = self.n_cancelled = self.n_abandoned = 0

    def launch(self, titles: list[str]) -> None:
        with self.lock:
            for t in titles[:PREFETCH_TOP]:
                key = norm_title(t)
                if key in self.inflight:
                    continue
                started = threading.Event()
                ent = {"title": t, "key": key, "launch_s": time.perf_counter() - self.t0,
                       "started": started, "released": False}

                def job(title=t, ent=ent):
                    ent["started"].set()
                    ent["fetch_start_s"] = time.perf_counter() - self.t0
                    r = self.client.open(title)
                    ent["fetch_end_s"] = time.perf_counter() - self.t0
                    return r

                ent["future"] = self.pool.submit(job)
                self.inflight[key] = ent
                self.n_launched += 1
                self.events.append({"event": "launch", "title": t, "at_s": ent["launch_s"]})

    def serve(self, title: str):
        """Return (result, wait_s, state) if this title was prefetched, else None."""
        key = norm_title(title)
        with self.lock:
            ent = self.inflight.get(key)
            if ent is None or ent["released"]:
                return None
            ent["released"] = True
        t = time.perf_counter()
        done_before = ent["future"].done()
        r = ent["future"].result()               # wait if still in flight
        wait = time.perf_counter() - t
        with self.lock:
            self.n_served += 1
        self.events.append({"event": "serve", "title": ent["title"],
                            "at_s": time.perf_counter() - self.t0, "wait_s": wait,
                            "state": "finished" if done_before else "in_flight"})
        return r, wait, ("hit_finished" if done_before else "hit_running")

    def release_unmatched(self) -> dict:
        """Called when the agent issues its next call: drop every prefetch not served."""
        cancelled = abandoned = 0
        with self.lock:
            entries = [e for e in self.inflight.values() if not e["released"]]
            for e in entries:
                e["released"] = True
        for e in entries:
            if e["future"].cancel():
                cancelled += 1
                state = "cancelled_before_start"
            else:
                abandoned += 1
                state = "abandoned_in_flight" if not e["future"].done() else "abandoned_finished"
            self.events.append({"event": "release", "title": e["title"],
                                "at_s": time.perf_counter() - self.t0, "state": state})
        with self.lock:
            self.n_cancelled += cancelled
            self.n_abandoned += abandoned
            for e in entries:
                self.inflight.pop(e["key"], None)
        return {"cancelled": cancelled, "abandoned": abandoned}

    def drain(self) -> None:
        self.release_unmatched()
        self.pool.shutdown(wait=True)


def run_episode(q: dict, cond: str, position: int, client: Client, out_dir: Path) -> dict:
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": q["question"]}]
    calls, requests, final, status = [], [], None, "ok"
    t_task = time.perf_counter()
    pf = Prefetcher(client, t_task) if cond == "prefetch" else None
    last_search = None
    served_for_check: list[dict] = []
    requests_before = client.n_requests

    while True:
        if len(calls) >= CALL_CAP:
            status = "call_cap_reached"
            break
        resp, s, e = chat(messages)
        msg = resp.get("message", {}) or {}
        tool_calls = msg.get("tool_calls") or []
        requests.append({"index": len(requests), "start_s": s - t_task, "end_s": e - t_task,
                         "wall_s": e - s, "prompt_tokens": resp.get("prompt_eval_count"),
                         "gen_tokens": resp.get("eval_count"),
                         "eval_s": (resp.get("eval_duration") or 0) / 1e9,
                         "n_tool_calls": len(tool_calls),
                         "tool_names": [c["function"]["name"] for c in tool_calls]})
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         **({"tool_calls": tool_calls} if tool_calls else {})})
        if not tool_calls:
            final = msg.get("content") or ""
            break

        for c in tool_calls:
            name = c["function"]["name"]
            args = c["function"].get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            t0 = time.perf_counter()
            rec = {"index": len(calls), "tool": name, "arguments": args,
                   "response_index": len(requests) - 1,
                   "thinking_window_s": requests[-1]["wall_s"],
                   "thinking_gen_s": requests[-1]["eval_s"], "start_s": t0 - t_task}

            if name == "wiki_search":
                if pf:                                   # the agent asked for something else
                    rec["release"] = pf.release_unmatched()
                r = client.search(str(args.get("query", "")))
                payload = {"results": [{"rank": x["rank"], "title": x["title"],
                                        "snippet": x["snippet"]} for x in r["results"]]}
                rec["search_titles"] = [x["title"] for x in r["results"]]
                last_search = {"call_index": rec["index"], "titles": rec["search_titles"]}
                rec["served_from_prefetch"] = False
                t1 = time.perf_counter()
                rec.update(end_s=t1 - t_task, fetch_s=t1 - t0, http_status=r.get("status"),
                           bytes=r.get("bytes"), response_sha256=r.get("sha256"))
                if pf:                                   # prefetch the new top 3
                    pf.launch(rec["search_titles"])
                    rec["prefetch_launched"] = rec["search_titles"][:PREFETCH_TOP]

            elif name == "wiki_open":
                title = str(args.get("title", ""))
                hit = pf.serve(title) if pf else None
                if hit is not None:
                    r, wait, state = hit
                    rec.update(served_from_prefetch=True, prefetch_state=state,
                               prefetch_wait_s=wait)
                    served_for_check.append({"title": title, "sha256": r.get("sha256")})
                else:
                    if pf:
                        rec["release"] = pf.release_unmatched()
                    r = client.open(title)
                    rec.update(served_from_prefetch=False)
                payload = {"title": r["title_resolved"], "missing": r["missing"],
                           "text": r["text"], "truncated": r["truncated"]}
                t1 = time.perf_counter()
                rec.update(end_s=t1 - t_task, fetch_s=t1 - t0, http_status=r.get("status"),
                           bytes=r.get("bytes"), response_sha256=r.get("sha256"),
                           title_requested=r["title_requested"],
                           title_resolved=r["title_resolved"], missing=r["missing"],
                           text_full_chars=r["text_full_chars"], preceding_search=last_search)
            else:
                payload = {"error": f"unknown tool {name}"}
                t1 = time.perf_counter()
                rec.update(end_s=t1 - t_task, fetch_s=t1 - t0, served_from_prefetch=False)

            calls.append(rec)
            messages.append({"role": "tool", "tool_name": name,
                             "content": json.dumps(payload)[:12000]})

    total = time.perf_counter() - t_task
    if pf:
        pf.drain()

    # byte identity of everything served from a prefetch, after the clock has stopped
    checks = []
    for sv in served_for_check:
        direct = client.open(sv["title"])
        checks.append({"title": sv["title"], "prefetch_sha256": sv["sha256"],
                       "direct_sha256": direct.get("sha256"),
                       "identical": sv["sha256"] == direct.get("sha256")})

    ep = {"id": q["id"], "draw_rank": q["draw_rank"], "question": q["question"],
          "gold_answer": q["answer"], "gold_supporting_titles": q["gold_supporting_titles"],
          "condition": cond, "position": position, "status": status,
          "total_latency_s": total, "n_calls": len(calls), "n_model_requests": len(requests),
          "final_text": final, "calls": calls, "requests": requests,
          "fetch_s_sum": sum(c["fetch_s"] for c in calls),
          "model_wall_s_sum": sum(r["wall_s"] for r in requests),
          "api_requests_in_episode": client.n_requests - requests_before - len(checks),
          "verification_requests": len(checks),
          "byte_identity_checks": checks,
          "byte_identity_all_match": all(c["identical"] for c in checks),
          "prefetch": ({"launched": pf.n_launched, "served": pf.n_served,
                        "cancelled_before_start": pf.n_cancelled,
                        "abandoned_in_flight_or_done": pf.n_abandoned,
                        "events": pf.events} if pf else None),
          "wall_clock_start": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    (out_dir / f"q{q['draw_rank']:02d}_{cond}.json").write_text(json.dumps(ep, indent=1))
    return ep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)

    qs = json.loads(SAMPLE.read_text())["questions"][:a.n]
    out_dir = Path(a.out)
    log = out_dir / "episodes.jsonl"
    if log.exists():
        raise SystemExit(f"{log} exists; this run happens once")
    out_dir.mkdir(parents=True, exist_ok=True)

    rnd = random.Random(ORDER_SEED)
    orders = {q["draw_rank"]: rnd.sample(["none", "prefetch"], 2) for q in qs}
    client = Client()
    (out_dir / "environment.json").write_text(json.dumps({
        "plan": "config/wiki/prefetch_rules.json", "model": MODEL, "call_cap": CALL_CAP,
        "user_agent": client.ua, "extract_chars": EXTRACT_CHARS, "search_limit": SEARCH_LIMIT,
        "prefetch_top": PREFETCH_TOP, "order_seed": ORDER_SEED,
        "orders": {str(k): v for k, v in orders.items()},
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, indent=2))

    for q in qs:
        for pos, cond in enumerate(orders[q["draw_rank"]], start=1):
            try:
                ep = run_episode(q, cond, pos, client, out_dir)
                slim = {k: v for k, v in ep.items()
                        if k not in ("calls", "requests", "byte_identity_checks")}
                if slim.get("prefetch"):
                    slim["prefetch"] = {k: v for k, v in slim["prefetch"].items()
                                        if k != "events"}
            except Exception as e:                       # preserved, never retried
                slim = {"id": q["id"], "draw_rank": q["draw_rank"], "condition": cond,
                        "position": pos, "status": "exception", "exception": repr(e)}
            with open(log, "a") as f:
                f.write(json.dumps(slim, default=str) + "\n")
            pfx = slim.get("prefetch") or {}
            print(f"q{q['draw_rank']:02d} {cond:8s} pos{pos} {slim.get('status'):>18s} "
                  f"calls={slim.get('n_calls')} total={slim.get('total_latency_s', 0):6.1f}s "
                  f"fetch={slim.get('fetch_s_sum', 0):5.1f}s "
                  f"pf={pfx.get('served', 0)}/{pfx.get('launched', 0)} "
                  f"identical={slim.get('byte_identity_all_match')}", flush=True)
    print(f"\ntotal requests to Wikimedia: {client.n_requests}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
