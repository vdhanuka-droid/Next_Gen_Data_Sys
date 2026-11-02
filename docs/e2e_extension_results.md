# End-to-end batching and executor experiment across three pairs

Status 2026-11-02: complete. 54 trials in total: 9 warm-ups and 45 measured; all preserved and all successful.

**Pairs and provenance:**
- **checkov `coding-o54347-p054`:** `docs/e2e_agent_experiment_o54347_p054.md`, protocol commit `9bbea1b`.
- **The two extension pairs:**
  - selection and rationale recorded before setup and measurement: `config/execution_plans/extension_pair_selection.json`, commit `4bf8f5b`;
  - protocols: `config/execution_plans/e2e_aws-cli-p009.json` and `e2e_aws-cli-unit-vs-functional-docs.json`, commit `cb107b1`.
- **Data:** `external/audit/execution_experiment/aws-cli-7413/runs_e2e/{pair2_p009,pair3_unit_vs_docs}/`.

**Common setup:**
- **Model:** local `qwen3:8b` with fixed settings (thinking off, temperature 0, seed 300).
- **Task and tools:** a fixed user request, two no-argument tools returning structured test results, and the same correctness checks and per-trial cache flush in every pair.
- **Conditions:** A = single-call prompt with a sequential executor; B = batching prompt with a sequential executor; C = B's prompt and tools with a concurrent executor (limit 2).
- **Order:** warm-ups A, B, C, then 5 blocks in seeded random order.

## The pairs

| Pair | Kind | Tool A | Tool B | Typical tool durations |
|---|---|---|---|---|
| checkov p054 | observed trace pair (forced-both) | CloudFormation AWS checks (14 tests) | Terraform AWS checks (113 tests) | 0.57 s / 0.33 s |
| aws-cli p009 | observed trace pair (forced-both; opportunity A STOP_UNCERTAIN) | `tests/unit/test_help.py` (21) | `tests/functional/docs/test_help_output.py` (48) | 0.46 s / 1.83 s |
| aws-cli unit vs functional docs | **constructed** longer real workload widened from p009 (not an observed agent pair) | `tests/unit/` (2,523: 2,522 passed, 1 skipped) | `tests/functional/docs/` (10,139) | 28 s / 22 s |

**Environment:** all three use an adapted environment (macOS arm64; checkov on Python 3.8.20, aws-cli on Python 3.9.21). For aws-cli, `venv/bin` is on PATH in every condition, because one unit test needs a `python` executable, which the original container provided.

## Behavior and correctness

- **Batching:** in every trial of every pair the model requested one tool per response under A, and both tools in one response under B and C. C's trajectories matched B's: same calls, same order, same answer template.
- **Execution:** both tools ran exactly once in every trial. Every tool result matched the expected counts, and per-test outcomes were identical across trials.
- **Final answers:** all 54 match their own trial's tool outputs exactly (collected, passed, failed, errors, skipped and duration per suite), including pair 3's 1 skipped test.
- **Failures:** none, so no latency figure comes from a fast incorrect answer.

## Latency (total task time; medians of 5 measured trials, plus within-block paired differences)

| Pair | A | B | C | B−A (paired median) | C−B (paired median) | C−B tool span (paired) |
|---|---|---|---|---|---|---|
| checkov p054 | 16.96 s | 17.12 s | 16.82 s | **+0.17 s** (5/5 blocks > 0) | **−0.26 s** (5/5 < 0) | −0.34 s |
| aws-cli p009 | 20.38 s | 22.90 s | 21.53 s | **+1.41 s** (4/5 > 0; noisy) | **−0.60 s** (4/5 < 0) | −0.35 s |
| aws-cli unit vs docs | 75.24 s | 68.42 s | 46.28 s | **−4.14 s** (3/5 < 0; noisy) | **−22.88 s** (5/5 < 0) | −22.50 s |

### Executor effect (C vs B, identical prompt and trajectories)

- **Consistent across all three pairs** (14 of 15 blocks favor C). The size tracks the shorter tool's duration, which is what overlapping two calls can save at most:
  - ≈0.3 s (≈1.5 %) on checkov;
  - ≈0.35–0.6 s (≈2.6 %) on short aws-cli;
  - ≈22.9 s (≈33 %) on the long aws-cli suites.
- **Not confined to one small example,** and meaningful end to end once tools run for tens of seconds.

### Contention

No case where concurrency made the task slower in median. Median per-tool durations, sequential (B) → concurrent (C):
- **Long aws-cli:** unit 28.08 → 27.72 s, docs 21.82 → 22.20 s (≈ +2 %). Negligible on 10 cores.
- **Short pairs:** small relative slowdowns of the shorter process (Terraform 0.33 → 0.39 s; functional help output 1.83 → 1.90 s), outweighed by the overlap.

### Batching-prompt effect (B vs A)

**No consistent benefit.**
- **Short pairs:** B was slightly *slower* (+0.17 s, +1.41 s).
  - The batched first response generates as many tokens as A's two separate ones (38 vs 18 + 20); the avoided round's overhead is under 1 s locally.
  - On aws-cli p009, B's final answers were also ~7–11 tokens longer.
- **Long pair:** B's median is 4.1 s faster than A's, but only 3 of 5 blocks agree. The difference comes mostly from slower A tool runs in the first blocks (unit suite 30–37 s vs ~27–28 s), i.e. machine noise rather than batching. Structurally, B removes one ~2–3 s model request from the critical path but makes the first response ~1.5 s longer.
- **On its own,** encouraging batching changes how calls are grouped, not how long they take. The large saving requires B's batching **and** C's concurrent executor: C vs A was −24.0 s on the long pair.

## Noise and limitations

- **Machine variability.** Generation speed varied from 8.3 to 11.7 tokens/s between trials during the aws-cli runs (steady ≈11 during checkov), and some tool runs were slow outliers. That is likely thermal or background load, since the long suites are CPU-heavy. Paired within-block differences are reported for that reason. Differences of a second or two on the short pairs are within noise.
- **Scope.** One deterministic local 8B model, one machine, adapted environments, and three pairs (one constructed). Only two calls are ever overlapped, with a limit of two.
- **Not shown.** None of this shows effects for hosted APIs (larger per-request latency), more than two calls, or the original OpenHands agent. It also does not validate the audit's opportunity rates.
- **Sensitivity analysis.** Not run; no artificial delays were used.
