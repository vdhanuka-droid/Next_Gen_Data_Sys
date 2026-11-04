# Trace-guided execution replay of the audited OPPORTUNITY_A pairs

Status 2026-11-03: **3 coding pairs replayed; the research pair was not replayed (blocked).**

**What this connects:** the revised audit (`docs/natural_opportunity_phase.md` §2–3) found 4 OPPORTUNITY_A pairs in published traces (3 coding, 1 research). This replay executes those exact calls, sequentially vs concurrently, to measure how much time concurrent execution saves **for opportunities that occurred naturally**.

**Caveats:**
- **The labels are machine-generated** (Claude Opus 5.5, revised audit) and **not human-validated**. Every pair is MEDIUM uncertainty.
- **No model is involved.** The replay measures tool-execution overlap only. It does **not** measure the other potential saving, the avoided model round: if B were issued in A's response, the agent would make one fewer LLM request. The traces record no timing, so that saving cannot be estimated from them.

## Method

- **Code and plans:** `pilot/trace_replay.py`; plans in `config/replay_plans/`. The plans were committed in 94b15a7 before any measured trial.
- **Raw data:** `external/replay/<pair>/` (gitignored), holding `prepare.json`, setup checks and `runs/trials.jsonl`.
- **Pre-A state:**
  - each repo was cloned at the SWE-rebench base commit;
  - every editor write that precedes A in the trace was re-applied with verbatim arguments;
  - each re-applied write was checked to succeed or fail exactly as in the trace;
  - the result was committed locally, and each trial resets the repo to it.
  - For URLExtract this means 11 writes: 5 debug scripts created and 6 `str_replace` edits, 2 of which fail as they did in the trace. The other two pairs have no edits before A.
- **Calls:** A and B are the trace's exact arguments. Only `/workspace/<dir>` is replaced by the replay path, and no flags were added.
- **Executor:** the natural-task executor (`execute_response`):
  - bash runs as a fresh `sandbox-exec` process per call;
  - the editor is the same tool as in the natural phase;
  - sequential = concurrency 1 (A then B); concurrent = concurrency 2.
- **Network** is allowed in both conditions; the filesystem sandbox is unchanged. The setup check showed why: with network denied, URLExtract B fails 3 DNS tests (`tests/unit/test_dns.py`); with it allowed, all 149 pass, as in the trace.
- **Environment:** adapted. It runs on macOS arm64 (Python 3.9.21) rather than the SWE-rebench x86_64 containers. dask runs no Python (both calls are editor calls), so no dask environment was built.
- **Schedule:** 2 warm-ups plus 15 blocks per pair, with seeded random order inside each block. Run once under `caffeinate -i`, with no reruns.

## Results (15 measured blocks per pair; 96/96 trials passed all outcome checks)

**Original calls:**

| Pair (task) | A | B | Original results (pytest-reported) |
|---|---|---|---|
| `coding-o20894-p009` (aws-cli-7413) | `pytest tests/unit/test_help.py -v` | `pytest tests/functional/docs/test_help_output.py -v` | 21 passed in 0.63 s; 48 passed in 1.66 s |
| `coding-o5858-p046` (URLExtract-134) | `python -c "…find_urls('another-url.com')"` | `pytest tests/ -v` | `['another-url.com']`; 149 passed in 2.56 s |
| `coding-o61194-p010` (dask-4304) | editor `view` test_routines.py [250, 290] | editor `create` reproduce_issue.py | view shown; file created |

**Replay timings:**

| Pair | A / B duration (seq. median) | Sequential total (median) | Concurrent total (median) | **Paired median saving** | Blocks favoring concurrent |
|---|---|---|---|---|---|
| aws-cli p009 | 0.29 s / 1.69 s | 1.98 s | 1.68 s | **−0.31 s (−15.4 %)** | 15/15 |
| URLExtract p046 | 0.12 s / 6.80 s | 6.92 s | 6.78 s | **−0.13 s (−1.9 %)** | 13/15 |
| dask p010 | 0.4 ms / 2.4 ms | 3.3 ms | 1.4 ms | **−2.0 ms** | 11/15 |

- **Differences of condition medians:** −0.31 s, −0.14 s and −1.9 ms, close to the paired values.
- **Outcomes** were identical across conditions and matched the trace's results: 21 and 48 passed; `['another-url.com']` and 149 passed; view and create succeeded.
- **No interference:** no concurrent run changed an outcome, and every reset left the tree clean.
- **URLExtract B is slower here than in the trace** (about 6.8 s vs 2.56 s). Its DNS tests make real lookups over the network.

## Interpretation

- **The saving is bounded by the shorter call.** Overlap can save at most min(A, B), and in these naturally occurring pairs the shorter call ran for 0.12–0.29 s, or milliseconds for the editor pair. The observed savings (0.31 s, 0.13 s, 2 ms) are close to that bound.
- **The tool-execution benefit of these real opportunities is small in absolute terms:** at most about 0.3 s per pair. By contrast, the constructed long pair in the controlled experiment saved about 22.9 s because both calls ran for 20–30 s.
- **The larger potential benefit is likely the avoided model round, which this replay does not measure.** For scale, a single Qwen3-8B request in our local runs took several seconds. The original agent's request latency is unknown because the traces carry no timing.
- **This separates opportunity frequency from opportunity value.** The audit found few clear opportunities (with many UNCERTAIN), and the clear ones it found are worth little in tool time.

## Research pair (`research-l634-q180-p009`): not replayed

Replaying the exact search calls would need:
- the BrowseComp-Plus corpus (~100K documents);
- the original Qwen3-Embedding-8B dense index, or a rebuild of it;
- the 8B query encoder running locally.

A substitute retriever such as BM25 would not replay the actual calls. The judge also flagged this pair as a near-duplicate reformulation. This remains blocked until a retrieval setup is built.
