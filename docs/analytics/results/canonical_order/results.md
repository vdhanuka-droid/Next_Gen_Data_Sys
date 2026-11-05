# Deterministic SQL result presentation in a taxi-analysis agent

## Objective

Test whether deterministic ordering of unordered SQL results prevents the final-answer failures observed during concurrent agent execution, while preserving analytical correctness and measuring complete-task latency.

## Task and method

The fixed task is T02: analyze 8,386,454 filtered Q1 2024 NYC yellow-taxi trips, reporting pickup-borough counts, mean distance and mean base fare; credit/cash counts, trip shares and mean base fares; and a factual comparison. The agent chooses and writes its own SQL.

The model, prompts, schema, answer requirements, references, seed, context, output budget, dataset and A/B/C schedule match the earlier schema-informed run. Qwen3-8B uses thinking off, temperature 0 and seed 300. DuckDB uses a shared two-thread budget and 2 GiB memory limit. The machine is an Apple M5 Pro MacBook Pro with 24 GB RAM. No delays are injected.

The only experimental policy change is result presentation: complete SQL results with no top-level ORDER BY are sorted by a deterministic serialized-row representation before being shown to the model. Columns and values remain unchanged. Explicit SQL ordering and truncated results are preserved. Original engine rows remain in the trace.

Five randomized A/B/C blocks yield 15 measured tasks, following three excluded warm-ups. Capability screen and smoke trials are separate. Each final answer is checked against reference results and its actual SQL evidence; interpretation is independently inspected by the assistant. Reviews are labeled assistant_review.

## Complete-task results

| Arm | Execution | Verified correct | Median total latency | Median model requests |
|---|---|---:|---:|---:|
| A | One call per response; sequential executor | 5/5 | 18.14 s | 3 |
| B | Batched requests; sequential executor | 5/5 | 16.49 s | 2 |
| C | Batched requests; concurrent executor | 5/5 | 16.97 s | 2 |

All 15 measured answers passed the unchanged complete-answer checks. Screen, smoke and warm-ups also passed. No answer repair or outcome-based retry was used.

**B versus A:** batching saved a paired median of **0.508 seconds (3.15%)**, faster in four of five blocks. All five pairs were correct.

**C versus B:** concurrent execution was slower by a paired median of **0.482 seconds (2.92%)**, faster in only one of five blocks. It did not add an end-to-end benefit on this workload. Queries are short relative to multi-second model computation; this experiment does not establish the cause of small timing differences.

Condition medians and paired medians are different statistics. Timings varied over the run; five repeats on one task do not support broad speedup or statistical-significance claims.

## Correctness mechanism and scope

The earlier engine-order run had 5/5 correct A answers, 5/5 correct B answers, and 3/5 correct C answers. The two C failures were malformed JSON despite correct SQL results. The present run has 5/5 in every arm. These are separate runs, not a paired before/after timing comparison or a statistically established change in population success rate.

A separate [controlled final-generation diagnostic](../order_diagnostic/results.md) held the complete saved C history fixed except for borough-row order. The original order produced 0/3 correct answers, while alphabetic and historical-successful ordering each produced 3/3. That intervention isolates an order effect for the tested history. The full-task rerun provides additional evidence that deterministic serialization addresses the observed failure on T02.

This is a reliability result for a specific tool interface and model configuration. It does not establish that canonical ordering prevents all malformed outputs, fixes the previously failed T01/T03 tasks, or generalizes to other datasets/models. A LIMIT without ORDER BY can still select different subsets; capped outputs are deliberately not presented as fully normalized results.

## Evidence and reproduction

- [Per-block statistics](summary.json).
- [Every trial, raw engine/tool result, final answer and verification](complete_trial_evidence.json).
- [Raw model requests and histories](request_traces.json).
- [Environment](environment.json) and [executed-source hashes](source_snapshot_manifest.json).
- [Diagnostic and policy protocol](../../result_order_protocol.md).

The source plan is config/execution_plans/e2e_taxi_q1_2024_v4_canonical_rows.json. Raw run artifacts and exact source copies remain under external/analytics/taxi_q1_2024_v4_canonical_rows/.
