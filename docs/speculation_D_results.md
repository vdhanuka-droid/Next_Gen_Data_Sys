# Speculative tool execution: conditions D and D-miss

Status 2026-11-28: **complete.** 66 trials in total per the protocol — 60 measured (10 blocks x 3 conditions x 2 tasks) and 6 warm-ups — plus 6 smoke trials run before the blocks and excluded from every statistic. All 72 are preserved; all succeeded.

- **Protocol:** `config/execution_plans/speculation_D.json`, committed in `6014225` **before** any trial; amendment 1 committed in `4431822` before the blocks.
- **Harness:** `pilot/spec_agent.py` (speculative cache only) on top of `pilot/e2e_agent.py`, unchanged.
- **Analysis:** `pilot/spec_report.py` -> `reports/speculation_D/<task>.json`.
- **Data:** `external/audit/execution_experiment/{coding-o54347-p054,aws-cli-7413}/runs_e2e/spec_D/<task>/{smoke,blocks}/`.

> **Scope.** One local 8B model (`qwen3:8b`, think off, temperature 0, seed 300), one machine, two tasks, two tool calls each. Speculation is a fixed oracle read from the task text, so **D is a ceiling, not an achievable policy**. Both task texts name both suites, so nothing has to be discovered. Adapted environments (macOS arm64), not the original containers.

## Conditions

All three share the model, settings, system prompt (base + batching instruction), tool schemas and the concurrent executor (limit 2). The only difference is what is launched before the first model request.

| | Speculation at t0 | Correct calls |
|---|---|---|
| **C** (unchanged) | none | executed when requested |
| **D** | both correct calls, concurrently | served from the cache |
| **D-miss** | only the wrong call | executed when requested |

The wrong call is the over-broad parent of one named suite — the same rule for both tasks: `tests/terraform/checks/resource/` (161 tests, 0.29 s standalone) and `tests/functional/` (11 181 tests, 64.5 s standalone). Both read-only. They were fixed before the smoke trials and **kept unchanged** afterwards; they deliberately bracket the cost of a wrong guess from cheap to expensive rather than sampling a typical one.

**C was re-measured here on Ollama 0.40.17.** The midterm A/B/C table used 0.40.13, so its C figures (16.82 s checkov, 46.28 s aws-cli, 5 blocks) are **not** the ones compared against below; this experiment's own C (17.46 s / 46.69 s, 10 blocks) is. No cross-experiment latency claim is made.

## Amendment 1 (carry-over), committed before the blocks

The smoke trials showed the aws-cli wrong call running **83.3 s** — longer than the 47.9 s trial — and still using CPU **35.5 s after the final answer**. With randomized block order that would have contaminated whichever condition ran next, unevenly.

Speculative calls now start in their own process group; any still running when the final answer arrives is terminated **after `total_latency_s` is taken** (SIGTERM, SIGKILL after 5 s), and no trial starts while a process of the task's venv python is alive. Commands, wrong calls, matching rule, state-validity rule, prompts, settings and schedules were not touched, and the wrong call still contends for the whole trial exactly as before.

### Killed-process log

| Task | Kills | Signal | Ran when killed | SIGKILL needed | Leftover before any trial |
|---|---|---|---|---|---|
| checkov | **0** | — | — | 0 | none |
| aws-cli | **11** (10 blocks + 1 warm-up; every D-miss trial) | SIGTERM, all 11 | 47.7–73.2 s, median **48.8 s** | 0 | none |

Every kill is the aws-cli wrong call, terminated within ~0.07 s of the trial's end. `pre_trial_strays` and `leftover_processes_after_cleanup` are empty for all 66 block trials, so no trial inherited CPU load from its predecessor.

## Results

Paired = within-block difference, then the median over 10 blocks. That is the statistic quoted; condition medians are given for reference.

### checkov (CloudFormation 14 tests / Terraform AWS 113 tests)

| | C | D | D-miss |
|---|---|---|---|
| Median total latency | 17.46 s | **17.16 s** | 17.71 s |
| Paired vs C | — | **−0.43 s (−2.5 %)**, 8/10 blocks | **+0.03 s (+0.2 %)**, 3/10 blocks |
| Hits / misses | 0 / 20 | **20 / 0** (all `hit_finished`) | 0 / 20 |
| Median wait on a hit | — | **21 ms** | — |
| Model tokens/s (median) | 10.84 | 10.88 | 10.70 |
| pytest processes per trial | 2 | **2** | 3 |

Per-block D − C: −1.52, −0.92, −0.01, −0.46, −0.82, +0.01, −0.40, −0.54, −0.22, +0.62 s.
Per-block D-miss − C: +0.02, −0.47, +0.37, +0.01, −0.43, +1.60, +0.04, −0.21, +0.33, +15.49 s.

### aws-cli, unit suite vs functional docs suite (constructed pair)

| | C | D | D-miss |
|---|---|---|---|
| Median total latency | 46.69 s | **42.89 s** | 50.25 s |
| Paired vs C | — | **−4.34 s (−9.2 %)**, 9/10 blocks | **+2.79 s (+6.1 %)**, 8/10 blocks favour C |
| Hits / misses | 0 / 20 | **20 / 0** (all `hit_running`) | 0 / 20 |
| Median wait on a hit | — | **23.86 s** | — |
| Model tokens/s (median) | 10.66 | 10.68 | 10.40 |
| pytest processes per trial | 2 | **2** | 3 |

Per-block D − C: −2.71, −1.26, −19.86, −4.28, −4.40, −6.39, −3.92, −9.84, −18.34, +1.29 s.
Per-block D-miss − C: +3.22, +8.94, −14.18, +2.37, +3.63, +2.21, +1.14, +22.08, −8.09, +9.24 s.

### Correctness and integrity

- **66/66 block trials successful**, plus 6/6 smoke trials. Every final answer reports the exact counts of the result that trial's model actually received (automatic check **and** a line-by-line review of all 66 answers, including the aws-cli unit suite's 1 skipped test). All 66 answers have the same 17-line shape; generated tokens are 173 (checkov) and 189 (aws-cli) in almost every trial, so the trajectories are effectively deterministic across conditions.
- **0 state mismatches** in 40 cache lookups; the repository fingerprint was unchanged before and after every trial; no trial was suspended (max 1 ms wall-minus-monotonic drift).
- **No duplicate execution:** D ran exactly 2 pytest processes per trial, the same as C; D-miss ran 3 (the two correct calls plus the wrong guess).
- **No retries, nothing excluded.** Outliers are kept: checkov b10 D-miss 32.28 s and aws-cli b3 C 62.68 s, b9 C 63.84 s, b8 D-miss 73.25 s. In each the model *and* the tools slowed together (checkov b10: tools 4.6 s instead of 0.5 s, 6.65 tokens/s instead of 10.8), i.e. machine-wide slowdown, which is why the paired median is the quoted statistic.

## What this shows

- **The ceiling of speculation is the model time it can hide, capped by the tool time.** In C the timeline is `first model turn -> tools -> final turn`; in D it is `max(first model turn, tools) -> final turn`. The first model turn is ~3.5–4 s in both tasks:
  - aws-cli (tools ~28 s): saving −4.34 s, i.e. the whole first turn. 9/10 blocks.
  - checkov (tools ~0.6 s): saving −0.43 s, i.e. the whole tool span. 8/10 blocks.
  - So the saving is roughly **min(first model turn, tool span)** and nothing more. Speculation cannot hide the final model turn, which is 15–19 s here and the largest single component of both tasks.
- **A wrong guess costs contention, and the cost scales with the wasted work.** The same rule produced a 0.29 s wrong call and a 64.5 s one, and they bracket it: **+0.03 s (+0.2 %)** on checkov versus **+2.79 s (+6.1 %)** on aws-cli, where the wrong call is larger than either correct call and competes for the whole trial. In aws-cli D-miss the correct unit suite took 31.0 s against 27.97 s in C, and model generation dropped from 10.66 to 10.40 tokens/s.
- **Speculation itself slows the calls it runs.** In D the speculative calls overlap the model's own generation, so the checkov suites took 1.16 s / 0.75 s against 0.56 s / 0.40 s in C, and the aws-cli docs suite 24.42 s against 22.77 s. The saving survives this, but it means the overlap is not free on a loaded machine.
- **Hit mechanics worked as designed:** 40/40 hits, no duplicate runs, no state mismatches, 21 ms median wait when the result was already there, 23.86 s when the model caught up with an in-flight run.

## Limitations

- D is an oracle ceiling: a real speculator must guess, and the two tasks here give it the answer in the user request.
- One model, one machine, two tasks, two calls, concurrency limit 2. Nothing here speaks to hosted APIs, larger models, more calls, or the original OpenHands agent.
- The aws-cli pair is **constructed** (`docs/e2e_extension_results.md`), not an observed agent pair.
- Both wrong calls are extreme in opposite directions by design; neither is a typical miss, and no interpolation between them is claimed.
- `n = 10` blocks per contrast, medians only, no tail claims, no significance test.
