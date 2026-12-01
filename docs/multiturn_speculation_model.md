# Modeled multi-turn speculation over 392 offline traces

**Every number in this document is MODELED, not measured.** No tool was executed, no agent was
run and no latency was measured. Each second here is an arithmetic product of a trace's text and
the duration table in `config/audit/multiturn_model_rules.json`, committed before any trace was
scored (`8e7265e`). The traces carry no timing of their own — every normalized trace records
`timing.available: false`, "source records no timestamps or durations" — which is why this is a
model and not a measurement. Machine-generated and unvalidated.

## What was modeled

392 traces: the 92-trace prediction population plus the 300 held-out open-arm traces, no overlap.
23 936 tool calls, 23 544 decision-point windows.

At every decision point of the frozen rule, the thinking window before a call is that assistant
turn's output tokens divided by the generation rate, and the call's tool time is its duration
class. A speculative launch starts at the beginning of that window, so it saves
`min(thinking, tool)`.

**Inputs, measured not assumed:** generation rate 10.73 tokens/s (median of 90 measured
speculation trials; min 6.65, max 11.42); 3.7541 chars per token (exact qwen3:8b counts on 300
seeded turns drawn from all 23 937 turns); duration classes from this project's own runs, with
`other` carrying a stated default and no measurement.

## Result at the headline grid point (middle table, 10.73 tokens/s)

| | seconds | share of baseline |
|---|---|---|
| **Modeled baseline** | **506 376 s** (140.7 h) | 100 % |
|  — generation | 495 257 s | **97.80 %** |
|  — tool execution | 11 119 s | **2.20 %** |
| Committed oracle (a) | 6 s | 0.00 % |
| Unconstrained oracle (amendment 1) | 8 752 s | **1.73 %** |
| Unconstrained oracle, read-only only | 3 s | 0.00 % |
| Predictors (b), repeat-last + output-copy | **0.11 s** | **0.000 %** |

Predictor detail: repeat-last-command **0 hits, 0 s**; output-copy **283 hits, 0.11 s** across all
392 traces. 151 of 392 traces have no predictor saving at all.

## The ceiling, and why it is low

**Tool execution is 2.20 % of modeled task time.** Overlapping tools with thinking cannot save
more than that, whatever predicts them. The unconstrained oracle captures 78.7 % of all tool time
— it hides nearly everything there is to hide — and that still comes to 1.73 % of the task.

The committed oracle is lower still, and degenerately so. It may launch a call only if every
string value of its arguments already appeared in the visible history. Measured on the data, that
test passes for **98.9 % of editor views and 0.0–1.3 % of every bash class**: a shell command is
composed fresh each time, so its exact text has never been seen before. The committed oracle can
therefore only launch file views, which the measured table prices at 0.4 ms. That is why
amendment 1 adds the unconstrained bound — recorded in the rules after the fact, with the
committed figure kept as the headline rather than replaced.

**Safe speculation saves nothing, for a structural reason.** Restricted to the frozen read-only
allowlist the oracle saves 3 s of 506 376 s. Read-only calls are precisely the cheap ones; the
expensive calls are test runs, which the usable rule forbids. This is the project's central
finding restated in time units rather than hit rates.

## Sensitivity grid

Saving as a share of modeled baseline. Committed oracle first, unconstrained in brackets.

| duration level | 6.65 tok/s | 10.73 tok/s | 11.42 tok/s |
|---|---|---|---|
| low | 0.00 % (0.14 %) | 0.00 % (0.22 %) | 0.00 % (0.24 %) |
| **middle** | 0.00 % (1.27 %) | **0.00 % (1.73 %)** | 0.00 % (1.78 %) |
| high | 0.01 % (5.05 %) | 0.01 % (5.43 %) | 0.01 % (5.44 %) |

The predictor saving is 0.11 s at every one of the nine grid points: its only hits are editor
views, and the view duration is a single measured value, so no grid axis moves it.

Per-trace unconstrained-oracle share at the headline point: median 1.75 %, range 0.27 %–7.25 %.

## How much rests on the `other` default

`other` is **5 747 of 23 936 calls (24.0 %)** — `python <script>.py` reproduction scripts, `git`
commands, `pip install`, `rm`, interrupts — and it has no measurement behind it.

| duration level | `other` share of modeled tool time | `other` share of unconstrained oracle saving |
|---|---|---|
| low | 4.3 % | 4.3 % |
| middle | 6.2 % | 7.9 % |
| high | 31.4 % | **66.3 %** |

At the middle table the result barely depends on the guess. **The high row is two-thirds guess**
and should not be quoted on its own.

## Generation-speed sweep

Plan committed before running: `config/audit/multiturn_speed_sweep.json` (`0d80a58`). The duration
table, token calibration, decision-point rule and predictors are unchanged; only the generation
rate varies, on the middle duration row. **Every speed above 11.42 tokens/s is extrapolation
outside the measured range** — arithmetic, not observation. This project has measured no generator
faster than 11.42 tokens/s.

![Modeled tool share and oracle saving against generation speed](multiturn_speed_sweep.svg)

| tokens/s | | baseline | tool share | oracle | oracle share | read-only oracle | predictors |
|---|---|---|---|---|---|---|---|
| **10.73** | measured | 506 376 s | **2.20 %** | 8 752 s | **1.73 %** | 3.2 s (0.001 %) | 0.11 s |
| 25 | *extrapolated* | 223 684 s | 4.97 % | 5 636 s | 2.52 % | 3.2 s (0.001 %) | 0.11 s |
| 50 | *extrapolated* | 117 401 s | 9.47 % | 4 035 s | 3.44 % | 3.2 s (0.003 %) | 0.11 s |
| 100 | *extrapolated* | 64 260 s | 17.30 % | 2 665 s | 4.15 % | 3.2 s (0.005 %) | 0.11 s |
| 200 | *extrapolated* | 37 690 s | **29.50 %** | 1 798 s | **4.77 %** | 3.2 s (0.008 %) | 0.11 s |

**A faster generator makes tool time matter more and speculation help less.** Tool execution rises
from 2.20 % of task time to 29.50 %, a thirteenfold increase. The oracle's saving does not follow
it: in seconds it *falls*, from 8 752 s to 1 798 s, and as a share it climbs only from 1.73 % to
4.77 %.

The reason is the quantity being maximised. A speculative launch saves `min(thinking, tool)`, and
the thinking window is exactly what speed shrinks. At 10.73 tokens/s the windows are long enough
to hide 78.7 % of all tool time; at 200 tokens/s they are short, so most of each tool call sticks
out past the end of the window no matter how perfectly it was predicted. Speculating during
thinking time is bounded by how long the model thinks, and the faster models get, the less room
there is to hide work inside that gap.

The read-only oracle (3.2 s) and the predictors (0.11 s) are flat across the whole sweep. Their
calls are editor views priced at 0.4 ms, so `min(thinking, tool)` is the tool term at every speed
and the generation rate never enters.

## Widened speed sweep, and where the ceiling peaks

Plan committed before running: `config/audit/multiturn_speed_sweep2.json` (`232421d`). Duration
table, calibration, decision-point rule and predictors unchanged; only the generation rate varies.
**Extrapolation here is any speed outside the measured 6.65–11.42 tokens/s in either direction**,
so 2 and 5 are extrapolation exactly as 25 and above are. Only 10.73 sits inside the measured
range.

![Modeled overlap ceiling in seconds and as a share, against generation speed](multiturn_speed_sweep2.svg)

| tokens/s | | baseline | **(1)** tool | **(2)** overlap ceiling | **(3)** read-only only | **(4)** predictors |
|---|---|---|---|---|---|---|
| 2 | *extrap. below* | 2 668 173 s | 11 119 s / 0.42 % | **11 119 s / 0.42 %** | 3.2 s / 0.000 % | 0.11 s / 0.0000 % |
| 5 | *extrap. below* | 1 073 941 s | 11 119 s / 1.04 % | 10 784 s / 1.00 % | 3.2 s / 0.000 % | 0.11 s / 0.0000 % |
| **10.73** | **measured** | 506 376 s | 11 119 s / **2.20 %** | 8 752 s / **1.73 %** | 3.2 s / 0.001 % | 0.11 s / 0.0000 % |
| 25 | *extrapolated* | 223 684 s | 11 119 s / 4.97 % | 5 636 s / 2.52 % | 3.2 s / 0.001 % | 0.11 s / 0.0001 % |
| 50 | *extrapolated* | 117 401 s | 11 119 s / 9.47 % | 4 035 s / 3.44 % | 3.2 s / 0.003 % | 0.11 s / 0.0001 % |
| 100 | *extrapolated* | 64 260 s | 11 119 s / 17.30 % | 2 665 s / 4.15 % | 3.2 s / 0.005 % | 0.11 s / 0.0002 % |
| 200 | *extrapolated* | 37 690 s | 11 119 s / **29.50 %** | 1 798 s / **4.77 %** | 3.2 s / 0.008 % | 0.11 s / 0.0003 % |

**The ceiling peaks at 257.5 tokens/s, at 4.86 % of task time** (1 543 s of 31 754 s). That is the
maximum of quantity (2) as a share over any speed, located by the dense log scan declared in the
plan; the requested grid's maximum sat on its top endpoint at 200 tok/s / 4.77 %. Past the peak
the share falls away again — 4.85 % at 301, 4.59 % at 481, 3.51 % at 1 050, 2.33 % at 2 291.

**The two optima point in opposite directions.** In *seconds*, the ceiling is largest at the
slowest speeds: at 2 tokens/s it equals the entire tool time, 11 119 s, because every thinking
window is long enough to hide its call completely. As a *share* it is largest at 257 tokens/s. A
slow agent has enormous absolute room to hide tool work and that work is a rounding error in its
task time; a fast agent has very little room and it matters more. Neither end gives a large
number: **the share never exceeds 4.86 % anywhere on the curve.**

**Quantities (3) and (4) are flat at 3.2 s and 0.11 s at every speed.** Their calls are editor
views priced at 0.4 ms, so `min(thinking, tool)` is always the tool term and the rate cannot enter.
Their shares move only because the denominator shrinks, from 0.000 % to 0.008 % and from 0.0000 %
to 0.0003 %. **No generation speed makes safe speculation, or the predictors we evaluated, matter.**

The peak sits more than twenty times faster than anything measured here. It is a property of this
arithmetic, not a fact about any real agent.

## Limitations

- Modeled, not measured. Do not present any figure here as a speed-up.
- The generation rate is qwen3:8b on one Mac. The traces' own agent was a different model on
  different hardware at an unknown rate, almost certainly faster. A faster generator shrinks both
  the baseline and the thinking windows, so the share does not simply rescale; the grid spans only
  the measured range and does not answer this.
- The chars-per-token ratio is qwen3:8b's tokenizer applied to text another model generated. Turn
  level ratios vary (p10 3.04, p90 4.20); a single pooled ratio of 3.7541 is used.
- The duration table has 7 classes with 1–7 measurements each, from two repositories.
- 24 % of calls carry a stated default, quantified above.
- The trace population is biased towards runs that finished: the frozen replacement rule drops
  trajectories truncated at the 100-iteration cap.
- No human has checked any of this.
