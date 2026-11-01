# Pilot report: missed parallel tool-execution opportunities (milestone 1)

Status as of 2026-10-31: **tooling complete and verified offline; no live traces yet.** No `OPENAI_API_KEY` was configured in this environment, so no baseline trajectories exist, and this report contains no behavioral results. A local, keyless profile (Qwen3-8B via Ollama) has since been added; see `docs/local_profile.md`. Its traces are reported separately and are not comparable to the gpt-4.1 baseline.

## Setup

- Benchmark: tau2-bench **v2.0.0** (`989d3285ae669e49503324bdb9981bf14fccedeb`), cloned to `vendor/tau2-bench`. It is unmodified (`git status` clean).
- **Domain: airline.** It is a standard text domain with 50 base tasks, and it has a mix of read tools (user, reservation and flight lookups) and write tools (book, cancel, update). Lookups of several reservations or flights for one user are a natural candidate for independent required calls, and the write tools give real ordering constraints to test the rubric against. Airline has no user-side tools, which keeps the agent→environment path simple. Retail has the same policy restriction (below) and a larger task set, so it offered no advantage for a first pilot.
- Baseline (fixed, `config/baseline.json`): upstream `llm_agent`, gpt-4.1-2025-04-14 for agent and user simulator, temperature 0, seed 300, 1 trial, task concurrency 1, no simulation retries.
- Task selection (fixed before any run, content-blind, `config/task_selection.json`): `random.Random(20261031).sample(base split, 20)`. Calibration = `34, 23, 37` (smoke test = `34`). Main = `41, 5, 8, 3, 20, 45, 2, 21, 14, 9, 19, 31, 28, 25, 7, 13, 33`.

## Observations (from source inspection and offline runs; no LLM involved)

1. **The model *can* return several tool calls in one response, and tau2 keeps and executes all of them.** No `parallel_tool_calls` flag is sent, so the provider default applies. (`docs/executor_inspection.md` §1)
2. **The agent's system prompt tells it not to.** The airline policy embedded in the prompt (`policy.md:11`) says "You should only make one tool call at a time". The agent instruction says "Make a tool call" in the singular. Retail and telecom contain the same sentence. A baseline trace that issues calls one at a time is therefore policy-compliant, and the opportunity we measure is relative to a policy and executor that would allow overlap.
3. **The executor serializes every batch.** `Orchestrator._execute_tool_calls` is a `for` loop (`orchestrator.py:338`). The scripted check confirmed that a 3-call model response executed with zero overlap. Real concurrency within a task is **BLOCKED** in this environment, independent of agent behavior.
4. **Task workers are separate conversations.** `--max-concurrency` runs independent simulations in threads. It is not intra-task concurrency.
5. **Upstream does not time tool execution.** Tool-result timestamps are taken when the result object is created. The pilot adds monotonic start/end events per call, per batch, per model request (agent and user simulator separately), per task and for evaluation.
6. **Tool calls are very cheap in this benchmark.** In the offline scripted run the real airline tool functions took about 0.08–0.13 ms per successful call and about 1.4–3.7 ms for a call that raised. This is an offline measurement on synthetic call sequences; live traces will give the real distribution. It is expected because the tools are in-process Python over an in-memory DB, whereas each model call is a network round-trip that takes seconds.

## Estimates

None yet. The estimator (`pilot/estimate.py`) is implemented and tested on a scripted fixture only. Its definitions:

- **Opportunity-A rate** = consensus `INDEPENDENT_REQUIRED` eligible adjacent pairs / all eligible adjacent pairs.
  - *Eligible* means both calls executed and they were issued in different model responses.
  - Already-batched and excluded pairs are reported separately.
  - `UNCERTAIN` pairs count in the denominator only.
- **Idealized tool-time saving**: over non-overlapping, human-validated groups, Σ(sum(d) − makespan under the concurrency limit). Reported for limit 1 (the upstream executor, always 0), limit 2, and unlimited. Groups with any missing duration are left unestimated.
- **Synthetic sensitivity** (clearly labeled, not measured): the same groups with each call set to a fixed latency such as 100 ms or 1 s. This answers whether the opportunities would matter if tools were remote APIs.
- Required sanity case (tested): A, B, C each take 1 s, and C depends on A. Sequential execution takes 3 s and a valid concurrent schedule takes 2 s, so the true saving is 1 s. Summing the two individually independent adjacent pairs would claim 2 s; the estimator reports 1 s and rejects the {A, B, C} group.

**Expected caveat, to be confirmed or refuted by the traces:** given observation 6, the measured tool-time saving will almost certainly be a negligible fraction of task wall time. If so, the report should say so plainly. Any practical value would come from (a) fewer model rounds when calls are issued together, which is not counted here and needs live validation via the prompting comparison, or (b) environments with slow tools, which the synthetic sensitivity covers but does not measure.

## Assumptions

- The estimate is retrospective, from one sequential execution, and assumes unchanged durations and no contention.
- Model inference rounds are not removed from the estimate.
- Only adjudicated human labels are counted. Automated suggestions (`suggestions_auto_NOT_HUMAN.csv`) are a separate file and never enter the estimates or the agreement statistics.
- The scheduling estimate is a lower bound: greedy left-to-right grouping and greedy list scheduling.

## Missing evidence

- All live baseline traces: 0 of 3 calibration and 0 of 17 main.
- All human annotations, inter-rater agreement and the frozen rubric (v1.0).
- The tool-time share of task time from real traces.
- Whether gpt-4.1 ever batches calls despite the policy. This would show up as `already_batched` pairs.
- Any prompting comparison. It is deliberately not run. Note that arm B's hint conflicts with the policy sentence; arm C (policy sentence relaxed) is configured but needs explicit approval.

## Infrastructure failures

None so far. No live attempts were made. All future attempts, including failures, are logged in `runs/attempts.jsonl`.
