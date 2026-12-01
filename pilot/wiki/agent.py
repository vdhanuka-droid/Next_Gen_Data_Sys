"""Step 1 of the Wikipedia prefetch experiment: BASELINE ONLY, no speculation.

Runs the first ten questions of the committed sample with a local qwen3:8b and two read-only
tools, and logs every call with wall-clock timestamps, the thinking window before it and the
fetch duration. Nothing is prefetched; step 2 does not exist yet.

Plan: config/wiki/prefetch_rules.json (82a1ef0). Sample: config/wiki/question_sample40.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pilot.wiki.client import Client, EXTRACT_CHARS, SEARCH_LIMIT  # noqa: E402

RULES = PROJECT_ROOT / "config/wiki/prefetch_rules.json"
SAMPLE = PROJECT_ROOT / "config/wiki/question_sample40.json"
OUT = PROJECT_ROOT / "external/wiki/runs"

MODEL = {"model": "qwen3:8b", "think": False, "keep_alive": "30m",
         "options": {"temperature": 0.0, "seed": 300, "num_ctx": 24576, "num_predict": 2048}}
OLLAMA = "http://127.0.0.1:11434/api/chat"
CALL_CAP = 15

SYSTEM = (
    "You are a research assistant answering a question using Wikipedia. "
    "Use wiki_search to find relevant article titles, then wiki_open to read an article. "
    "Open an article by its exact title as it appeared in the search results. "
    "Work in as few steps as you can. When you know the answer, reply with no tool call and "
    "a single final line of the form:\nANSWER: <the short answer>\n"
    "The answer should be as short as possible - a name, a date, a number or a few words."
)

TOOLS = [
    {"type": "function", "function": {
        "name": "wiki_search",
        "description": f"Search English Wikipedia. Returns the top {SEARCH_LIMIT} article titles "
                       f"with snippets.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "the search query"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "wiki_open",
        "description": f"Open an English Wikipedia article by exact title and return its plain "
                       f"text (first {EXTRACT_CHARS} characters).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "the exact article title"}},
            "required": ["title"]}}},
]


def chat(messages: list) -> tuple[dict, float, float]:
    body = {"model": MODEL["model"], "messages": messages, "tools": TOOLS, "stream": False,
            "think": MODEL["think"], "keep_alive": MODEL["keep_alive"],
            "options": MODEL["options"]}
    req = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    r = json.loads(urllib.request.urlopen(req, timeout=600).read())
    return r, t0, time.perf_counter()


def run_question(q: dict, client: Client, out_dir: Path) -> dict:
    """One baseline episode. The thinking window before a call is the wall time of the model
    request that produced it: a prefetcher could start the moment the previous result arrived."""
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": q["question"]}]
    calls, requests, final, status = [], [], None, "ok"
    t_task = time.perf_counter()
    last_search: dict | None = None

    while True:
        if len(calls) >= CALL_CAP:
            status = "call_cap_reached"
            break
        resp, s, e = chat(messages)
        msg = resp.get("message", {}) or {}
        tool_calls = msg.get("tool_calls") or []
        requests.append({
            "index": len(requests), "start_s": s - t_task, "end_s": e - t_task, "wall_s": e - s,
            "prompt_tokens": resp.get("prompt_eval_count"),
            "prompt_eval_s": (resp.get("prompt_eval_duration") or 0) / 1e9,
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
                   # the window a prefetcher could have used: this model request, end to end
                   "thinking_window_s": requests[-1]["wall_s"],
                   "thinking_gen_s": requests[-1]["eval_s"],
                   "start_s": t0 - t_task}
            if name == "wiki_search":
                r = client.search(str(args.get("query", "")))
                payload = {"results": [{"rank": x["rank"], "title": x["title"],
                                        "snippet": x["snippet"]} for x in r["results"]]}
                rec["search_titles"] = [x["title"] for x in r["results"]]
                last_search = {"call_index": rec["index"], "titles": rec["search_titles"]}
            elif name == "wiki_open":
                r = client.open(str(args.get("title", "")))
                payload = {"title": r["title_resolved"], "missing": r["missing"],
                           "text": r["text"], "truncated": r["truncated"]}
                rec.update(title_requested=r["title_requested"], title_resolved=r["title_resolved"],
                           missing=r["missing"], text_full_chars=r["text_full_chars"],
                           preceding_search=last_search)
            else:
                r = {"status": None, "bytes": 0, "sha256": None, "from_cache": False}
                payload = {"error": f"unknown tool {name}"}
            t1 = time.perf_counter()
            rec.update(end_s=t1 - t_task, fetch_s=t1 - t0, api_wall_s=r.get("wall_s"),
                       http_status=r.get("status"), bytes=r.get("bytes"),
                       response_sha256=r.get("sha256"), from_cache=r.get("from_cache"))
            calls.append(rec)
            messages.append({"role": "tool", "tool_name": name,
                             "content": json.dumps(payload)[:12000]})

    total = time.perf_counter() - t_task
    ep = {"id": q["id"], "draw_rank": q["draw_rank"], "question": q["question"],
          "gold_answer": q["answer"], "gold_supporting_titles": q["gold_supporting_titles"],
          "condition": "none", "status": status, "total_latency_s": total,
          "n_calls": len(calls), "n_model_requests": len(requests),
          "final_text": final, "calls": calls, "requests": requests,
          "fetch_s_sum": sum(c["fetch_s"] for c in calls),
          "model_wall_s_sum": sum(r["wall_s"] for r in requests),
          "wall_clock_start": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    (out_dir / f"q{q['draw_rank']:02d}.json").write_text(json.dumps(ep, indent=1))
    return ep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n", type=int, default=10, help="how many of the step-1 subset to run")
    ap.add_argument("--out", default=str(OUT / "step1_baseline"))
    a = ap.parse_args(argv)

    sample = json.loads(SAMPLE.read_text())
    qs = [q for q in sample["questions"] if q["step1"]][:a.n]
    out_dir = Path(a.out)
    if (out_dir / "episodes.jsonl").exists():
        raise SystemExit(f"{out_dir}/episodes.jsonl exists; this run happens once")
    out_dir.mkdir(parents=True, exist_ok=True)

    client = Client()
    (out_dir / "environment.json").write_text(json.dumps({
        "plan": "config/wiki/prefetch_rules.json", "sample": "config/wiki/question_sample40.json",
        "model": MODEL, "call_cap": CALL_CAP, "user_agent": client.ua,
        "extract_chars": EXTRACT_CHARS, "search_limit": SEARCH_LIMIT,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "ollama_version": json.loads(urllib.request.urlopen(
            "http://127.0.0.1:11434/api/version", timeout=10).read())["version"]}, indent=2))

    for q in qs:
        try:
            ep = run_question(q, client, out_dir)
            slim = {k: v for k, v in ep.items() if k not in ("calls", "requests")}
        except Exception as e:                       # preserved, never retried
            slim = {"id": q["id"], "draw_rank": q["draw_rank"], "status": "exception",
                    "exception": repr(e)}
        with open(out_dir / "episodes.jsonl", "a") as f:
            f.write(json.dumps(slim, default=str) + "\n")
        print(f"q{q['draw_rank']:02d} {slim.get('status'):>18s} "
              f"calls={slim.get('n_calls')} total={slim.get('total_latency_s', 0):.1f}s "
              f"fetch={slim.get('fetch_s_sum', 0):.1f}s "
              f"answer={(slim.get('final_text') or '')[-60:].strip()!r}", flush=True)
    print(f"\nrequests made: {client.n_requests}, cache hits: {client.n_cache_hits}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
