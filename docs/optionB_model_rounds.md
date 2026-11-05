# Option B: does encouraging batching reduce model requests and time? (tau2 airline, Qwen3-8B local)

Status 2026-11-04: plan `config/diagnostic_plans/optionB_model_rounds_main17.json` (commit b338922) ran once, 34/34 attempts, no reruns.
Report: `python -m pilot.optionB_report` -> `runs/local/optionB_report.json`.

## Setup
17 main tasks x {batching_permitted (P), batching_encouraged (E)}, 1 trial each, temperature 0, seed 300, arm order shuffled per task.
Qwen3-8B plays agent, user simulator and communicate judge. Upstream sequential executor (tool time is ms; irrelevant here).

## Attempt outcomes
- 6 infrastructure errors (no normalized trace): E tasks 5 (empty assistant message), 21, 25, 41 (ContextOverflowRisk); P tasks 13, 33 (ContextOverflowRisk).
- 2 runs hit max_steps (P9, E14); 1 too_many_errors (P20).
- Reward 1.0: P2, P5, E2. All other completed runs scored 0.
- Mac slept 03:12-11:37 (lid closed); P5 and P8 are latency-ineligible (suspended), their request counts are still valid.

## Paired results (11 tasks where both arms produced a trace; E minus P)
| Metric | Median diff | E lower / equal / higher | Total P | Total E |
|---|---|---|---|---|
| Agent model requests | -2 | 7 / 1 / 3 | 227 | 181 |
| Agent tool calls | 0 | 4 / 4 / 3 | 62 | 52 |
| Multi-call responses | 0 | 0 / 9 / 2 | 1 | 3 |
| Agent model time (s) | -8.3 | 8 / 0 / 3 | 1943 | 2178 |
| Task wall time (s) | -28.3 | 9 / 0 / 2 | 2873 | 3906 |
| Reward | 0 | 0 / 11 / 0 | 1 | 1 |

Restricted to the 7 pairs where both runs ended normally (user_stop) and were latency-eligible: median -2 agent requests (E lower in 5/7), median -7 s wall (E lower in 6/7).

## Interpretation
- **E rarely batched:** 3 multi-call responses in E (task 7 once, task 9 twice; max batch 3; unpaired E33 also batched once) vs 1 in P (task 9), out of 47 E and 60 P tool-calling responses in the paired runs.
- **The request differences are mostly not caused by batching.** In most pairs E made no multi-call response at all; the dialogues simply diverged (different turns, different numbers of tool calls, different endings). Large differences come from runaway dialogues (P9 hit max_steps at 100 agent requests; E14 likewise), which dominate the means and totals (that is why totals favor P on time while medians favor E).
- Direct effect of batching where it did occur: E7 batched 2 lookups and finished in 4 agent requests vs 9 in P7; E9 batched (max 3) and ended in 8 requests vs P9's 100 (max_steps) - but these are also different dialogues, so the batch is not the only difference.
- **Conclusion (n=11, 1 trial each, one 8B model):** the median shows ~2 fewer agent requests and ~8-28 s less time under E, but the evidence does not attribute this to batching. With Qwen3-8B the encouragement prompt produces few batches; dialogue variance swamps any round-saving signal. Task success is near zero in both arms, so these are mostly failed dialogues.
