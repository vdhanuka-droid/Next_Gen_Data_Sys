# Conditions C and D on a smaller model: qwen3:1.7b

Measured, on one machine, 2026-11-30. Plan committed before any trial: `9705ad2`
(`config/execution_plans/speculation_qwen17.json`). The only change from the qwen3:8b runs is the
model — `think` off, temperature 0, seed 300, `num_ctx` 24576, `num_predict` 2048, `keep_alive`
30m are byte-identical, `pilot/spec_agent.py` is unmodified, and the tasks, speculative commands,
prompts and tool schemas are read from the frozen `speculation_D.json` at run time.

24 trials (12 per task: 2 warm-ups + 5 blocks of C/D). **24/24 `ok` and correct**, nothing
excluded, nothing retried.

## The smoke gate, and what it exposed

The gate — both tools called and correct counts, in both smoke trials — **passed for both tasks**.
It also surfaced the result that dominates this run.

| model | call the model actually made | cache key | decision |
|---|---|---|---|
| qwen3:8b | `run_cloudformation_tests {}` | `{}` | **hit_finished** |
| qwen3:1.7b | `run_cloudformation_tests {"test_suites":["tests/cloudformation/checks/resource/aws/"]}` | `{}` | **miss** |
| qwen3:1.7b | `run_unit_test_suite {"test_dir":"tests/unit/"}` | `{}` | **miss** |

Same tool schemas, same prompts, same speculative calls. The 1.7B fills in optional arguments that
the 8B leaves out, the frozen rule compares normalized arguments exactly, and so **every lookup
misses: 0 hits out of 42 across both tasks.** The 8B hit 40 of 120.

The matching rule was not changed in response. This is the committed rule applied as committed,
and the brittleness it reveals is the finding.

## Results next to qwen3:8b

| task | model | blocks | **D − C median** | blocks favouring D | median C | median D | tokens/s (C) | first turn (C) | tool share (C) | spec hits |
|---|---|---|---|---|---|---|---|---|---|---|
| checkov | **qwen3:1.7b** | 5 | **−0.13 s** | 4/5 | 6.63 s | 6.14 s | **35.81** | **1.76 s** | **7.8 %** | **0/22** |
| checkov | qwen3:8b | 10 | −0.43 s | 8/10 | 17.46 s | 17.16 s | 10.84 | 3.35 s | 3.3 % | 20/60 |
| aws-cli-long | **qwen3:1.7b** | 5 | **+4.79 s** | **0/5** | 32.56 s | 40.38 s | **40.35** | **1.24 s** | **84.3 %** | **0/20** |
| aws-cli-long | qwen3:8b | 10 | −4.34 s | 9/10 | 46.69 s | 42.89 s | 10.66 | 3.60 s | 59.8 % | 20/60 |

Per-block D − C, qwen3:1.7b:

- checkov: −0.49, −3.68, −0.13, +0.65, −0.03
- aws-cli-long: +3.03, +3.40, +12.52, +4.79, +9.69

## What this shows

**1. Exact-argument speculation is brittle across models.** The hit rate went from 33 % to 0 on
the same tasks, the same schemas and the same prompts, purely because a smaller model decorates
its calls with optional arguments. A speculative executor keyed on exact arguments does not
survive a model swap. This is a design result, and it did not require a latency measurement.

**2. With no hits, speculation is pure overhead, and the overhead scales with the wasted work.**
On aws-cli-long the two speculative suites run to completion and are never used: **D is slower in
5 blocks out of 5, median +4.79 s**. On checkov the wasted suites cost 0.4–0.6 s, which is lost in
noise (−0.13 s, 4/5 — not a saving, just noise around zero).

**3. The generator really is much faster, and tool time really does dominate more.** Tokens per
second rise 3.3–3.8×, the first turn halves (3.35 → 1.76 s, 3.60 → 1.24 s), and the share of task
time with a tool running rises from 3.3 % to 7.8 % on checkov and from 59.8 % to **84.3 %** on
aws-cli-long. That is the direction the modeled sweep predicted, measured rather than computed.

## What this does not show

**It does not test the sweep's mechanism.** The sweep predicted that a faster generator shrinks
the thinking window and therefore shrinks the `min(thinking, tool)` saving a *successful*
speculation can earn. Measuring that needs successful speculations, and this run had none. The
1.7B's D − C figures are the cost of unused speculation, not a smaller benefit, and they must not
be read as confirming the sweep. The prediction stated in the plan — that D − C would shrink —
came out true for checkov and false for aws-cli, and neither outcome bears on the mechanism,
because the mechanism never got to operate.

A run that did test it would need the matching rule relaxed, which would be a different
experiment with its own pre-registration.

## Limitations

- 5 blocks per task against the 8B's 10, on different days. Directional, not a significance test.
- One machine, two tasks, two models.
- The two models differ in generation speed **and** in calling behaviour at once. The comparison
  cannot separate them.
- `b2_C` on checkov took 3 model requests and ran both suites twice (10.85 s). Kept, not excluded,
  which is why that block's difference is −3.68 s.
- Machine-generated and unvalidated; no human checked any trial.
