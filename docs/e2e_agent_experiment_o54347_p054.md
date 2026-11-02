# End-to-end agent experiment: batching and concurrency on the checkov two-suite task

Status 2026-11-02: completed. 3 warm-ups (excluded from statistics) and 15 measured trials, all preserved. Paired vs median-based summaries for all three pairs: `docs/e2e_extension_results.md`. The forced-both microbenchmark (`docs/execution_experiment_o54347_p054.md`) and its limitations are unchanged.

**Protocol:** `config/execution_plans/e2e_o54347_p054.json`, committed in `9bbea1b` before measurement. Harness: `pilot/e2e_agent.py`. Data: `external/audit/execution_experiment/coding-o54347-p054/runs_e2e/` (`trials.jsonl`, plus one directory per trial with the full messages, raw model responses, tool logs and junit XML).

## Setup

- **Model:** local Ollama 0.40.13 serving `qwen3:8b` (digest `500a1f06…`), with the local-profile settings: thinking off, temperature 0, seed 300, num_ctx 24576, num_predict 2048.
- **Task:** one fixed user request, no simulated user. Run both the CloudFormation and Terraform AWS check suites and report each suite's ran/passed/failed/errored/skipped; both are required regardless of results.
- **Tools:** `run_cloudformation_tests` and `run_terraform_tests`, with no arguments. They run the microbenchmark's verified commands in the reconstructed repo with the same isolation (`-p no:cacheprovider`, a per-call junit file) and return structured JSON.
- **Conditions:**

| Condition | System prompt | Executor |
|---|---|---|
| A | base + "Make only one tool call at a time." | sequential |
| B | base + "request [independent calls] together in a single response." | sequential |
| C | prompt and tools identical to B | concurrent, limit 2 |

- **Order:** warm-ups A, B, C, then 5 blocks shuffled with seed 20261105: BCA, BAC, CAB, ACB, CBA.
- **Cache:** a fixed, uncounted cache-flush request before every trial gives each trial the same cold prompt-prefix cache.
- **Fidelity:** every requested call was executed as requested. Nothing was forced, split or retried.
- **Repository:** `git status` was unchanged in every trial.

## What the model did (identical in every trial within a condition)

| | A | B | C |
|---|---|---|---|
| Tool calls per response | [1, 1, 0]: one suite per response | [2, 0]: both suites in one response | [2, 0] |
| Model requests | 3 | 2 | 2 |
| Generated tokens (total) | 173 (18 + 18 + 137) | 173 (36 + 137) | 173 (one trial 172) |
| Prompt tokens (total) | 1,213 | 833 | 833 |
| Measured tool overlap | 0 s | 0 s (sequential executor) | ≈ 0.39 s (0.381–0.393) |

C's trajectory matched B's in every trial: same calls, same order, same final-answer template. The only differences were the quoted durations and one trial generating 136 instead of 137 final-answer tokens.

## Correctness (checked automatically and by manual review of all 18 final answers)

- **Both suites ran** exactly once in every trial, with no duplicates. Every tool returned CloudFormation 14/14 passed and Terraform 113/113 passed, with 0 failed, errored or skipped and exit code 0. Per-test outcomes were identical across trials.
- **Every final answer is accurate.** Each reports both suites' ran/passed/failed/errored/skipped counts exactly as the tools returned them, and quotes each suite's duration matching its own trial's tool output (0 mismatches).
- **Failures: none.** No trial ended without a final answer, hit a limit, or misreported a result. All 15 measured trials are successful completions, so the latency comparison is not inflated by quick wrong answers.

## Latency (total task latency, first model request to final answer)

| Condition | Measured trials (s) | Median (s) |
|---|---|---|
| A | 16.75, 16.89, 16.96, 16.96, 17.11 | **16.96** |
| B | 17.22, 17.05, 17.12, 17.07, 17.42 | **17.12** |
| C | 16.78, 16.59, 16.87, 16.82, 17.21 | **16.82** |

**Medians of the measured trials, by component:**

| | A | B | C |
|---|---|---|---|
| Model time, total | 16.05 s | 16.22 s | 16.24 s |
| Generation | 15.19 s | 15.44 s | 15.35 s |
| Prompt processing | 0.77 s | 0.75 s | 0.86 s |
| Load | ≈ 0 | ≈ 0 | ≈ 0 |
| Tool span (first tool start to last tool end) | 2.72 s | 0.90 s | 0.57 s |
| Tool time summed over calls | 0.90 s | 0.90 s | 0.96 s |

A's tool span includes the model request between the two tool calls.

### B vs A: total effect of encouraging batching

**+0.17 s (B slightly slower, ≈ +1 %)** as both the paired median (0/5 blocks favor B) and the difference of condition medians, despite one fewer model request. Batching removed a round but not the work done in it:
- the batched first response generates 36 tokens (≈ 3.2 s), about the same as A's two 18-token responses (≈ 1.5 s each);
- prompt processing per request is small (≈ 0.1–0.3 s) because the long prefix is cached within a trial;
- per-request overhead on this local server is negligible.

The final-answer generation (137 tokens, ≈ 12.2 s, ≈ 72 % of every trial) is the same in all conditions.

### C vs B: added executor effect

**C faster, with identical trajectories:** paired median −0.26 s (paired median reduction 1.5 %; 5/5 blocks); difference of condition medians −0.31 s (1.8 %). That matches the tool-span reduction (0.90 → 0.57 s) and the measured overlap (≈ 0.39 s), consistent with the microbenchmark's ≈ 0.27 s saving. The model's work is unchanged.

### C vs A

Paired median −0.09 s (0.5 %; 3/5 blocks); difference of condition medians −0.14 s (0.8 %). Not distinguishable from zero.

**Ranges overlap:** A 16.75–17.11, B 17.05–17.42, C 16.59–17.21. With 5 trials per condition these are small, consistent differences; no tail-latency claims are made.

## Interpretation (narrow)

- **The model batched when told to, and only then.** Qwen3-8B followed the single-call instruction under A and the batching instruction under B and C, deterministically (temperature 0, seed fixed).
- **Batching saved no latency here.** Avoiding a model round saves time only if the round's overhead (prompt re-processing, request latency) is large relative to its generated tokens. With a local model, a cached prefix and tiny tool outputs, the work moved into the batched response instead of disappearing.
- **Concurrent execution helped by exactly the tool overlap** (~0.3 s), under 2 % of this task. Generation (~15 s) dominates.

## Limitations

- **One task, one model, one machine:** an adapted environment (Python 3.8 on arm64), a deterministic local 8B model, and trivially small tool outputs.
- **Not generalizable:** these results do not generalize to hosted APIs (where per-request latency is larger), slower tools, longer-running test suites, or the original OpenHands agent.
- **Scope:** they do not validate the audit's opportunity rates.
- **Different system prompts:** A and B/C differ in one sentence, so B-vs-A mixes the prompt change with its behavioral effect, as intended by the design.
