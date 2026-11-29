# Next-call prediction: follow-up predictors

**Machine-generated and unvalidated. No human has checked any prediction.**

These predictors were designed **after** the first round's results were seen
(`docs/next_call_prediction.md`) and are labelled *follow-up* everywhere. They were developed on
the **train split only**; the rules and code were committed (`bb34791`) and the LLM sample was
committed (`23afb9a`) before the test split was scored, and the test split was scored once.

This is a prediction-accuracy study. There is no live agent, no execution and no agent latency
anywhere in it. **Nothing here is a measured speed-up.** The LLM timings below are the cost of
producing a prediction, not a saving.

Inherited unchanged from `config/audit/prediction_rules.json`: the population and trace selection,
the decision points, the 64/28 train/test split, the argument normalization (nothing is ignored),
the `usable` rule, the cheap/expensive tags, and the metric definitions.

Test split: **28 traces, 1771 decision points** (520 cheap, 244 expensive, 1007 other).

## 1. Repeat-last-command (follow-up)

After a write/edit completes, predict the most recent earlier `execute_bash` command in the trace,
verbatim. Abstains elsewhere, and when no earlier bash call exists.

| | all | cheap | expensive | other |
|---|---|---|---|---|
| points | 1771 | 520 | 244 | 1007 |
| predictions | 290 | 24 | 10 | 256 |
| coverage | 0.164 | 0.046 | 0.041 | 0.254 |
| tool-type accuracy | 0.721 | 0.000 | **1.000** | 0.777 |
| exact-call accuracy | **0.128** (37) | 0.000 | **0.200** (2) | 0.137 (35) |
| usable accuracy | 0.000 | 0.000 | 0.000 | 0.000 |
| p (usable ∧ exact, over all points) | 0.000 | 0.000 | 0.000 | 0.000 |

Where it fires, its exact-call accuracy is **0.128 — about eight times** either first-round
predictor (transition 0.017, output-copy 0.016). It is the first rule in this study that gets an
expensive call exactly right at all (2 of 10).

Its usable accuracy is **0 by construction, not by measurement**: the commands it repeats are test
and build commands, and the committed `read_only` allowlist excludes those. This was written into
the commit message before the test split was scored. Exact-call accuracy is its informative number.

## 2. LLM predictor — local qwen3:8b (follow-up)

think off, temperature 0, seed 300, `num_ctx` 24576, `num_predict` 512. Input: the original task
plus the history up to the latest completed tool result; the assistant message that accompanies the
next call is never included. Output contract: one JSON object with tool, exact arguments and
confidence, or `{"abstain": true}`.

Run on the committed sample: **all 244 expensive test points + 100 seeded cheap ones = 344**.
All denominators below are that sample, which is 71 % expensive by construction, so its "all"
column is **not** comparable to the first round's "all" columns. The by-cost columns are.

| | all (sample) | cheap | expensive |
|---|---|---|---|
| points | 344 | 100 | 244 |
| predictions | 331 | 90 | 241 |
| coverage | 0.962 | 0.900 | 0.988 |
| tool-type accuracy | 0.218 | 0.333 | 0.174 |
| exact-call accuracy | 0.039 (13) | 0.056 (5) | 0.033 (8) |
| usable accuracy | 0.015 | 0.056 | **0.000** |
| p (usable ∧ exact) | 0.015 | 0.050 | **0.000** |

**Prediction time** (wall clock around one `/api/chat` call, sequential, model resident):

| | median | p90 | min | max | total |
|---|---|---|---|---|---|
| all 344 | **66.5 s** | **87.3 s** | 4.8 s | 144.6 s | 18 470 s ≈ 5.1 h |
| cheap | 34.2 s | | | | |
| expensive | 71.0 s | | | | |

Median prompt: 39 064 characters / 9 622 prompt tokens. Prompt processing dominates; the replies are
tens of tokens.

Three things about its behaviour:

- **It never abstained.** Zero replies used the abstention option, and the median stated confidence
  was 1.0. Its "coverage" of 0.962 is really the fraction of replies that parsed.
- **The 13 non-predictions are parse failures**, not abstentions: 8 hit the 512-token output cap
  mid-JSON (the model had begun writing a whole file into a `create` call), 5 were malformed
  earlier. Per the committed rule they count as abstentions and were not re-run.
- **On expensive points it predicted `finish` 152 times out of 241.** Every one of those targets
  was `execute_bash`. Given a history that ends with a successful edit or a clean tool result, the
  model concludes the task is over. That single error accounts for most of the gap between its
  0.174 tool-type accuracy and the 0.975 the trivial transition rule achieves on the same points.

Comparing like with like, by cost tag, against the first round (whose numbers are over the full
test split):

| p, cheap targets | p, expensive targets |
|---|---|
| transition 0.039 · output-copy 0.048 · **LLM 0.050** | transition 0.000 · output-copy 0.000 · **LLM 0.000** |

The LLM matches a one-line string-copy rule on cheap targets, at 34–71 s per prediction, and like
everything else in this study it is exactly zero on expensive ones.

## 3. Exploratory, post-hoc, cheap targets only

Reported separately; these are not headline accuracies.

**(a) `view_range` from a preceding grep match.** First `path:line:` match in the last tool result,
range `[line − 4, line + 16]`, offsets fitted on train.

| points | predictions | coverage | tool-type | exact-call |
|---|---|---|---|---|
| 520 cheap | 32 | 0.062 | 0.938 (30) | **0.000 (0)** |

The fit itself is worthless and was reported as such before scoring: only 13 train points supported
it and every candidate offset pair occurred exactly once, so `[−4, +16]` is a tie-break. It scored
0 of 32 on test, against 1 of 62 on train. The real signal is the one the first round already
found — the file is predictable, the line boundaries are not.

**(b) Semantic reuse.** At a cheap decision point where the output-copy predictor predicts a
whole-file read of path P, count a hit when the actual call views the same P, with the file
verified unchanged in between (the speculative read is launched at the decision point and the
target is the first call of the next response, so nothing executes in between; checked, not
assumed, for all hits).

| cheap test points | hits | rate | already an exact match | range requested, would be contained |
|---|---|---|---|---|
| 520 | **117** | **0.225** | 25 | 92 |

A conservative forward variant — one whole-file read allowed to serve later views of the same file
until the first write to it or the first bash call of any kind — serves **33** further points.

So under an assumed read-through cache, a whole-file read would cover the bytes needed at 22.5 % of
cheap decision points, against the 4.8 % at which the same predictor is exactly right. That gap is
the `view_range` problem restated, and it is a containment count, not a measured saving.

## What the follow-up round changes

- Expensive calls remain at **p = 0** for every predictor tried, rule-based or model-based. The
  transition rule knows the agent is about to run bash (0.975 type accuracy); nobody can supply the
  command.
- Repeat-last-command is the first predictor to get expensive commands exactly right (2 of 10), but
  a test command is not read-only, so the committed usability rule scores it 0. Whether speculating
  a test run is acceptable is a question about side effects, not about prediction accuracy.
- An 8B model with the full task and history is **no better than string-copying the last tool
  output** on cheap targets, is worse on tool type, and costs ~66 s per prediction.

## Sensitivity: per-launch rates against break-even

*Sensitivity only. The committed metric stays the headline everywhere above:
`p = (exact ∧ usable) / all decision points = coverage × per-launch accuracy`, as frozen in
`config/audit/prediction_rules.json`. Nothing below changes a committed rule or any number above.*

`p` spreads a predictor's hits over every decision point, including the ones where it abstained.
For a break-even argument the relevant quantity is the **per-launch** rate: of the speculations you
actually fired, how many were right. For transition and output-copy the two are nearly the same,
because they almost always guess. For repeat-last-command they differ by a factor of 24: it is
right on **2 of the 10** expensive calls it fires on (0.200), not on 2 of 244 (0.008).

| predictor | scope | launches / points | coverage | **exact per launch** (95 % Wilson) | usable per launch | p over all points |
|---|---|---|---|---|---|---|
| (a) transition | cheap | 520 / 520 | 1.000 | 0.039 [0.025, 0.059] | 0.039 | 0.039 |
| (a) transition | expensive | 244 / 244 | 1.000 | 0.000 [0.000, 0.016] | 0.000 | 0.000 |
| (b) output-copy | cheap | 454 / 520 | 0.873 | 0.055 [0.038, 0.080] | 0.055 | 0.048 |
| (b) output-copy | expensive | 225 / 244 | 0.922 | 0.000 [0.000, 0.017] | 0.000 | 0.000 |
| (c) repeat-last-command | all | 290 / 1771 | 0.164 | 0.128 [0.094, 0.171] | 0.000 | 0.000 |
| (c) repeat-last-command | expensive | 10 / 244 | 0.041 | **0.200 [0.057, 0.510]** | 0.000 | 0.000 |
| (d) qwen3:8b | cheap | 90 / 100 | 0.900 | 0.056 [0.024, 0.124] | 0.056 | 0.050 |
| (d) qwen3:8b | expensive | 241 / 244 | 0.988 | 0.033 [0.017, 0.064] | 0.000 | 0.000 |

Break-even per launch, from the speculation phase's own paired medians
(`docs/speculation_D_results.md`), with `r* = cost_wrong / (saving_right + cost_wrong)`:

| task | saving when right | cost when wrong | **break-even hit rate** |
|---|---|---|---|
| checkov (tools ≈ 0.6 s) | 0.43 s | 0.03 s | **6.5 %** |
| aws-cli (tools ≈ 28 s) | 4.34 s | 2.79 s | **39.1 %** |
| aws-cli, wrong call **cancelled on mismatch** | 4.34 s | ≈ 0 s (median; bootstrap ≤ 0.50 s) | **≈ 0 – 10 %** |

The last row was measured afterwards — `docs/speculation_D_cancel_results.md`. Killing the wrong
call at the agent's first request drops the miss cost from 2.79 s to indistinguishable from zero,
which moves break-even below the 0.132 hit rate instead of far above it.

Read against those lines:

- **Under the committed usable rule, nothing clears either threshold on expensive calls**, because
  no predictor has a non-zero usable per-launch rate there at all.
- **If the read-only requirement were dropped** — i.e. test runs may be speculated — the comparison
  is the exact-per-launch column on expensive targets: repeat-last-command 0.200 and qwen3:8b
  0.033, against the 39.1 % the aws-cli task needs. The LLM is clearly short. Repeat-last-command's
  interval, [0.057, 0.510] on ten launches, straddles the threshold here. That arm was settled
  afterwards on 300 held-out traces and 151 launches: 0.132 [0.087, 0.196], **below break-even**.
  See the section below.
- The cheap-target rates (0.055, 0.056) sit just under the checkov figure of 6.5 %, but that
  threshold was measured for a ~0.6 s test suite, not for a file read. The saving and cost of the
  calls predicted here were never measured, so this row is a reference line, not a verdict.

## The open arm, settled: repeat-last-command on 300 held-out traces

The follow-up round left exactly one question open — repeat-last-command was right on 2 of the 10
expensive calls it fired on, against a 39.1 % break-even, which ten launches cannot call either
way. The rule has no fitted parameter and needs no model, so fresh traces are a clean held-out
test. Rules, the pre-registered decision rule and the 300 drawn offsets were committed before any
row was read (`1590ad9`); the set was scored once.

Held-out set: the next **300 unused draws** of the frozen generator, no overlap with the 92-trace
population (asserted), fetched through amendment 1's parquet path with the same three
offset-mapping controls. 37 replacements, all "missing tool result(s)" — trajectories truncated at
the OpenHands 100-iteration cap, the unchanged rule. **18 136 decision points** (4 710 cheap,
2 420 expensive, 11 006 other), five times the original study.

| | held-out (300 traces) | follow-up test split (28 traces) |
|---|---|---|
| coverage, all points | 0.163 | 0.164 |
| tool-type accuracy | 0.795 | 0.721 |
| exact-call per launch, all | 0.133 (392 / 2955) | 0.128 (37 / 290) |
| **expensive: launches** | **151** | 10 |
| **expensive: exact per launch** | **0.132 [0.087, 0.196]** | 0.200 [0.057, 0.510] |
| expensive: tool-type accuracy | 1.000 | 1.000 |
| expensive: usable per launch | 0.000 | 0.000 |

**Verdict, by the committed rule: below break-even.** The 95 % Wilson upper bound is 0.196, well
under the 0.391 the aws-cli task needs. The decision rule was fixed in advance — below if the upper
bound clears the threshold, above if the lower bound does, otherwise still unsettled — and scored
once with no interim look. The follow-up round's 0.200 sat inside this interval; it was the small
sample, not a different population.

At 0.132 per launch, the expected value of a launch on the aws-cli cost structure is
`0.132 × 4.34 s − 0.868 × 2.79 s = −1.85 s`. Each speculation loses time on average.

Two caveats survive the test and belong in any summary of it:

- The rule fires on only **6.2 %** of expensive points (151 of 2 420), so even above break-even its
  effect on a whole task would be small.
- The saving and cost behind the threshold were measured on the two controlled tasks, not on these
  traces, so the expected-value figure stays an estimate.

And the tool-type result is worth stating plainly, because it is the whole finding in miniature:
when this rule fires on an expensive point it names the tool correctly **151 times out of 151**,
and the exact command 20 times. Knowing that a test run is coming has never been the hard part.

## Limitations

- The LLM sample is deliberately expensive-heavy; only its by-cost columns compare to round one.
- Histories were truncated to a 40 000-character budget (committed before running) because the
  median visible history is 89 000 characters. A model with the untruncated history might do
  better; this measures the truncated condition.
- One model, one prompt, one temperature, one seed. No prompt iteration was done after scoring.
- The sample bias of the first round carries over: 10 of the 60 newly drawn traces were replaced
  because they were truncated at the OpenHands 100-iteration cap, so the population is biased
  toward runs that finished.
- Machine-computed throughout; no human validated any prediction, and no second rater exists.
