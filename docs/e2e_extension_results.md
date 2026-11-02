# End-to-end batching and executor experiment across three pairs

Status 2026-11-02: complete (feasibility stage closed). 54 trials in total: **45 measured** (5 blocks × 3 conditions × 3 pairs) and **9 warm-ups** (one per condition per pair, run first and excluded from every latency statistic). All 54 are preserved and all were successful.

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

## Latency (total task time; 45 measured trials only)

The table gives each condition's median over its 5 measured trials, and the **paired** median of within-block differences. The two are different statistics; see the next subsection for both side by side.

| Pair | A | B | C | B−A (paired median) | C−B (paired median) | C−B tool span (paired) |
|---|---|---|---|---|---|---|
| checkov p054 | 16.96 s | 17.12 s | 16.82 s | **+0.17 s** (5/5 blocks > 0) | **−0.26 s** (5/5 < 0) | −0.34 s |
| aws-cli p009 | 20.38 s | 22.90 s | 21.53 s | **+1.41 s** (4/5 > 0; noisy) | **−0.60 s** (4/5 < 0) | −0.35 s |
| aws-cli unit vs docs | 75.24 s | 68.42 s | 46.28 s | **−4.14 s** (3/5 < 0; noisy) | **−22.88 s** (5/5 < 0) | −22.50 s |

### Paired differences vs differences between condition medians

**Paired** = per-block difference (5 blocks), then the median of those 5 values; paired % reduction = (baseline − treatment) / baseline within each block, then the median. **Median-based** = difference between the two conditions' medians over 5 measured trials each (and the % reduction of that). The paired statistic controls for block-to-block machine drift; the median-based one does not. Positive % = treatment faster.

| Pair | Contrast | Paired diffs (s), blocks 1–5 | Paired median | Paired median % reduction | Blocks favoring treatment | Difference of medians | % reduction of medians |
|---|---|---|---|---|---|---|---|
| checkov p054 | B−A | +0.47, +0.17, +0.17, +0.11, +0.30 | +0.17 s | −1.0 % | 0/5 | +0.17 s | −1.0 % |
| checkov p054 | C−B | −0.43, −0.46, −0.26, −0.25, −0.21 | −0.26 s | +1.5 % | 5/5 | −0.31 s | +1.8 % |
| checkov p054 | C−A | +0.03, −0.29, −0.09, −0.14, +0.09 | −0.09 s | +0.5 % | 3/5 | −0.14 s | +0.8 % |
| aws-cli p009 | B−A | +2.64, +0.92, −0.66, +6.73, +1.41 | +1.41 s | −6.1 % | 1/5 | +2.53 s | −12.4 % |
| aws-cli p009 | C−B | −2.15, −0.27, −0.63, −0.60, +0.19 | −0.60 s | +2.2 % | 4/5 | −1.37 s | +6.0 % |
| aws-cli p009 | C−A | +0.49, +0.65, −1.29, +6.13, +1.60 | +0.65 s | −3.3 % | 1/5 | +1.15 s | −5.7 % |
| aws-cli unit vs docs (constructed) | B−A | −4.14, −8.00, −10.46, +0.55, +0.30 | −4.14 s | +5.3 % | 3/5 | −6.82 s | +9.1 % |
| aws-cli unit vs docs (constructed) | C−B | −23.31, −16.01, −21.46, −22.88, −23.42 | −22.88 s | +31.7 % | 5/5 | −22.14 s | +32.4 % |
| aws-cli unit vs docs (constructed) | C−A | −27.44, −24.01, −31.92, −22.34, −23.13 | −24.01 s | +33.7 % | 5/5 | −28.96 s | +38.5 % |

Blocks are numbered in execution order. Where the two statistics diverge (aws-cli p009 in all contrasts; the long pair's B−A), the divergence comes from block-level drift and outliers, and the paired figure is the one to quote.

### Executor effect (C vs B, identical prompt and trajectories)

- **Consistent across all three pairs** (14 of 15 blocks favor C). The size tracks the shorter tool's duration, which is what overlapping two calls can save at most:
  - checkov: paired median −0.26 s (paired median reduction 1.5 %);
  - short aws-cli: paired median −0.60 s (2.2 %); the tool-span saving was −0.35 s;
  - long aws-cli (constructed): paired median −22.88 s (31.7 %).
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
- **Long pair:** the paired median B−A is −4.14 s (median paired reduction 5.3 %; the difference of condition medians is −6.82 s), but only 3 of 5 blocks agree. The difference comes mostly from slower A tool runs in the first blocks (unit suite 30–37 s vs ~27–28 s), i.e. machine noise rather than batching. Structurally, B removes one ~2–3 s model request from the critical path but makes the first response ~1.5 s longer.
- **On its own,** encouraging batching changes how calls are grouped, not how long they take. The large saving requires B's batching **and** C's concurrent executor: C vs A on the long pair was −24.01 s paired median (33.7 % paired median reduction; −28.96 s between condition medians).

## Noise and limitations

- **Machine variability.** Generation speed varied from 8.3 to 11.7 tokens/s between trials during the aws-cli runs (steady ≈11 during checkov), and some tool runs were slow outliers. That is likely thermal or background load, since the long suites are CPU-heavy. Paired within-block differences are reported for that reason. Differences of a second or two on the short pairs are within noise.
- **Scope.** One deterministic local 8B model, one machine, and three pairs. Only two calls are ever overlapped, with a limit of two.
- **Adapted environments, not replays.** checkov ran on Python 3.8.20 (original 3.7.16 container) and aws-cli on Python 3.9.21, both on macOS arm64 instead of the original x86_64 Linux containers; aws-cli also needed `venv/bin` on PATH. Durations and contention may differ in the original environments.
- **The long pair is constructed.** `tests/unit/` vs `tests/functional/docs/` widens the observed p009 pair; no agent issued it. Its 22.9 s executor saving is the only large effect, so the large-effect result rests on a constructed workload.
- **Prescribed tasks.** In all three pairs the user request names both suites, so the model never had to *discover* the independent calls. These experiments measure batching and executor effects given a prescribed pair, not natural opportunity discovery.
- **Not shown.** None of this shows effects for hosted APIs (larger per-request latency), more than two calls, or the original OpenHands agent. It also does not validate the audit's opportunity rates.
- **Sensitivity analysis.** Not run; no artificial delays were used.
