# Batching and concurrent SQL execution in a taxi-analysis agent

## Objective and task

Measure whether batching independent SQL calls reduces an agent's task latency, and whether concurrent query execution adds a benefit while preserving complete-answer correctness.

The agent analyzed 8,386,454 filtered NYC yellow-taxi trips from January–March 2024. Task T02 required:

- Trip count, mean distance and mean base fare for each pickup borough.
- Credit-card and cash trip counts, shares of all filtered trips and mean base fares.
- A short factual comparison supported by those results.

The agent received the actual database schema and analytical request, wrote its own SQL, and produced a structured final answer. It was not given reference SQL, a required call count or a prescribed batch. Correctness required all requested groups, fields and values, valid output structure, supporting tool evidence and an accurate interpretation. Reference calculations were independently cross-checked.

## Method

Qwen3-8B ran locally through Ollama 0.40.14, with thinking off, temperature 0, seed 300, a 24,576-token context and a 2,048-token output budget. DuckDB 1.4.1 used a shared two-thread budget and 2 GiB memory limit on an Apple M5 Pro MacBook Pro with 24 GB RAM. The database was read-only and warmed identically before each trial. No tool delays were injected.

| Arm | Instruction | Executor |
|---|---|---|
| A | Request one call at a time | Sequential |
| B | Batch independent calls | Sequential |
| C | Same instruction as B | Concurrent, limit two |

Five randomized blocks each contained A, B and C: 15 measured trials. Three initial warm-ups and the separate capability/smoke attempts were excluded from latency statistics. Every measured failure was retained. Evidence and interpretation checks were performed by the assistant and labeled `assistant_review`, not human review.

## Correctness and complete-task latency

| Arm | Verified correct | Median total latency | Median model requests |
|---|---:|---:|---:|
| A | 5/5 | 17.88 s | 3 |
| B | 5/5 | 16.48 s | 2 |
| C | 3/5 | 16.79 s | 2 |

**Batching (B versus A):** all five matched pairs were correct. B reduced model requests from three to two and saved a paired median of **0.793 seconds (4.94%)**, running faster in four of five blocks. This is a modest observed benefit on one task, model and machine.

**Concurrent execution (C versus B):** C failed two of five measured tasks, so it does not preserve the observed success rate. Across all attempts, the paired median C−B latency difference was **+0.373 seconds**. Across the three blocks where both answers were correct, it was **+0.312 seconds**. Concurrent execution did not improve the complete task in this experiment.

The table contains condition medians; paired differences are calculated within blocks and then summarized. Subtracting the condition medians gives a different statistic. All-attempt C timings include its failures and are not evidence of successful-task acceleration.

## Answer failures

In b1_C and b2_C, the model emitted malformed JSON and omitted the average-fare field for Staten Island. The SQL results contained the value, so these were answer-generation failures. The answers were not repaired or rescored. Two excluded warm-ups had the same failure.

B/C generated the same SQL and received the same values, but some unordered GROUP BY results had different row orders. Call IDs also differed. These observations do not establish the cause of the malformed answers; no controlled attribution test was run.

## Identical-query replay

The first verified correct measured B trial, b1_B, requested two independent, required read-only queries in one response. This actual agent-generated batch was selected using the first-eligible rule and replayed unchanged, with two excluded warm-ups and ten randomized sequential/concurrent pairs.

All **20/20 measured executions** returned equivalent results. Concurrent execution saved a paired median of **20.30 milliseconds (20.79%)**, running faster in nine of ten blocks. This establishes a small tool-execution saving for the captured batch, not an end-to-end agent speedup.

## Scope and limitations

All three fixed tasks received one capability screen. T01 (weekday/weekend demand and top pickup zones) and T03 (peak-hour zone analysis) failed complete-answer checks. Only T02 qualified for measurement. This capability-conditioned selection limits generalization beyond the tested task. A separate thinking-enabled T01 development check also failed and was not mixed into the timing comparison.

Five temperature-zero repetitions characterize timing and trajectory variability on one task; they do not establish statistical significance or performance across diverse tasks. Task latency varied over the run. The approximately 20 ms query-execution saving is small relative to the multi-second model computation.

The supported result is that batching reduced model requests and produced a modest latency reduction while preserving correctness on T02. Adding query concurrency did not provide a successful-task benefit.

## Evidence and reproduction

- [Exact successful agent queries and final answer](successful_agent_queries.md).
- [All trial outputs, SQL results and correctness reviews](complete_trial_evidence.json).
- [Model requests and message histories](request_traces.json).
- [Per-block statistics and trial summaries](summary.json).
- [All capability screens](capability_screens.json).
- [Captured replay selection](captured_replay_selection.json) and [raw replay trials](captured_replay_trials.jsonl).
- [Dataset manifest and source-file hashes](data_manifest.json), [measured environment](environment.json), and [executed-source hashes](source_snapshot_manifest.json).
- [Protocol and reproduction commands](../../revised_protocol.md).
