# Replicating PASTE's prediction method and metrics on our traces

Status 2026-12-01: **complete, scored once per test set.** Plan and every threshold committed in
`6fd8ced` before any code existed; the predictor in `e722dec` before any test split was scored;
the Wikipedia split in `ffd715e` before anything was fitted on it. Nothing was tuned afterwards.

- **Plan:** `config/audit/paste_replication_rules.json` · **Code:** `pilot/paste_replicate.py`
  · **Output:** `reports/paste/`
- **Paper:** PASTE, arXiv:2603.18897v3, *Parallelizing Tool Execution and LLM Generation for
  Low-Latency Agent Serving*. The v3 HTML was downloaded on 2026-12-01 (HTTP 200, 223 286 bytes)
  and every quote below was taken from that copy.

> **This is not a speed-up result.** No model was run, no tool was executed, nothing was
> speculated. Every number is an offline prediction-quality number. Machine-computed and
> unvalidated: no human has checked any prediction. It is a new, follow-up experiment and
> replaces none of the earlier results.

## The citation question, settled

Both numbers are real and both are this paper. **v1** (19 Mar 2026, *Act While Thinking:
Accelerating LLM Agents via Pattern-Aware Speculative Tool Execution*, 7 authors): "PASTE reduces
average task completion time by 48.5%". **v3** (16 Jun 2026, retitled, 9 authors): "PASTE reduces
average task completion time by 43.5% and lowers observed tool latency by 1.8×". v1 also claimed
"improves tool execution throughput by 1.8×", which v3 restates as a latency reduction.

**Cite v3 with the version suffix.** The v3 body says "up to 43.5%" — a maximum across agents, not
a pooled mean — so quote it as such.

## PASTE's definitions, verbatim (Section 6.7, "Pattern Prediction Accuracy")

- **Top-1 accuracy** — "the highest-probability predicted tool matches the next tool actually
  invoked".
- **Top-3 recall** — "the next tool appears among the three most likely predictions". Relevant
  "because PASTE may speculatively execute multiple candidates within a bounded budget".
- **Overall hit rate** — "defined per tool call as the probability that *any* speculatively
  executed prediction matches the next tool actually invoked". It "can be high even when Top-1
  accuracy is low" because the candidate count grows "when the system is lightly loaded".
- **Reported:** "the predictor achieves **up to 27.8% Top-1 accuracy, 43.9% Top-3 recall, and
  93.8% overall hit rate**", "by benchmark family". No sample size and no denominator is given.

## The gap these metrics do not measure, stated before we had our numbers

All three metrics are defined over **tools**. The system's own runtime hit test is not: Section 4.2
says "PASTE compares the canonicalized tool name and arguments against speculative jobs", and only
then "a completed match is reused directly". Section 4.1 is explicit that the design aims higher
than a type — "PASTE does not only predict the next tool type; it predicts a concrete future
invocation" — and Section 5 says "only fully instantiated predictions are forwarded".

So **27.8 / 43.9 / 93.8 are an upper bound on the rate at which PASTE's own scheduler can reuse a
speculative result**, because reuse additionally requires the arguments to match. The paper
reports no argument-level accuracy. This was written into the plan before anything was scored, and
the replication reports both levels from the same predictor on the same points.

## What we built

Following Section 4.1 as closely as the paper allows. The paper states **no numeric threshold
anywhere**; every one below is ours, committed in advance.

- **Event signature** = (tool type, success/failure) — "stable metadata such as tool type and
  success/failure status", with no natural-language content. Success is derived, not assumed: bash
  from the `[Command finished with exit code N]` marker, the editor from an `ERROR`-prefixed body,
  Wikipedia from HTTP status *and* whether the response actually carried titles or page text, which
  puts step 2's rate-limited calls on the failure side instead of silently counting them as
  successes.
- **Mining:** contexts of length 1–3 over signatures, longest matching suffix wins, minimum
  support 5, minimum P(tool | context) 0.10.
- **Argument mappers**, fitted per (context, tool) on training occurrences only: copy an earlier
  call of the same tool; indexed pick from the last output with fallback (the *i*-th file path, or
  the *i*-th search title — PASTE's own worked example); field lookup from an earlier call;
  constant. Kept at support ≥ 5 and accuracy ≥ 0.10; best accuracy wins.
- **Ranking:** confidence × fitted mapper accuracy. Top 3 emitted. Candidates whose mapper cannot
  produce arguments from the live session are dropped rather than emitted as hints, per Section 5.
  We deliberately omit PASTE's resource and duration ranking terms — we schedule nothing, and a
  duration term would smuggle a timing claim into a prediction experiment.
- **Pools:** coding 79 contexts / 119 patterns from 3 638 training points (mined in 0.23 s);
  Wikipedia 8 contexts / 11 patterns from 129 training points.

## Results

Each test set scored exactly once. "all" counts an abstention as a miss; "covered" conditions on
the predictor having emitted something. PASTE does not say which it uses, so both are given.

| | **coding, 28 test traces** | **coding, 300 held-out** | **Wikipedia, 12 test questions** |
|---|---|---|---|
| decision points | 1 771 | 18 136 | 62 |
| coverage | 0.416 | 0.426 | 1.000 |
| **top-1 tool accuracy** (all) | **0.155** | **0.176** | **0.516** |
| top-1 tool accuracy (covered) | 0.372 | 0.412 | 0.516 |
| **top-3 tool recall** (all) | **0.211** | **0.232** | **0.935** |
| top-3 tool recall (covered) | 0.508 | 0.544 | 0.935 |
| **overall hit rate, tool, budget 3** | **0.211** | **0.232** | **0.935** |
| **overall hit rate, exact call, budget 3** | **0.047** | **0.047** | **0.452** |
| exact-call accuracy, top-1 | 0.0463 | 0.0461 | 0.355 |
| exact-call accuracy, top-3 | 0.0474 | 0.0472 | 0.452 |
| usable rate of emitted top-1 | 0.326 | 0.314 | 0.000 |
| usable **and** exact, top-1, over all points | 0.0198 | 0.0213 | 0.000 |
| mean prediction time | 0.0014 ms | 0.0014 ms | 0.0014 ms |

**The 28-trace test estimate held on 300 unseen traces.** Exact-call top-1 was 0.0463 on test and
0.0461 on the held-out 300 — 1 771 points against 18 136, traces verified disjoint. Tool-level
numbers drifted up by about two points; the argument-level numbers did not move.

### Split by the cost of the actual call

| set | tier | n | top-1 tool | top-3 recall | exact-call top-1 | **usable and exact, top-3** |
|---|---|---|---|---|---|---|
| coding test | cheap | 520 | 0.217 | 0.269 | 0.0673 | **0.0692** |
| coding test | **expensive** | 244 | 0.078 | 0.119 | 0.0123 | **0.0000** |
| coding test | other | 1 007 | 0.141 | 0.204 | 0.0437 | 0.0000 |
| held-out 300 | cheap | 4 710 | 0.252 | 0.296 | 0.0822 | **0.0826** |
| held-out 300 | **expensive** | 2 420 | 0.145 | 0.185 | 0.0079 | **0.0000** |
| held-out 300 | other | 11 006 | 0.149 | 0.214 | 0.0391 | 0.0000 |

**On expensive calls the method is no longer exactly zero at the argument level — 3 of 244 and 19
of 2 420 exact hits — but not one of them is launchable.** Every exact hit on an expensive call is
a test or build command, which the read-only rule refuses. The earlier finding survives the better
predictor unchanged: knowing the agent is about to run bash is worth nothing without a command you
are willing to run.

### Wikipedia, by target

| target | n | top-1 tool | top-3 recall | exact-call top-3 | any usable in top-3 | usable **and** exact, top-3 |
|---|---|---|---|---|---|---|
| `NO_CALL` (final answer) | 24 | 0.917 | 0.917 | 0.917 | 0.000 | 0.000 |
| `wiki_open` | 20 | 0.000 | 0.900 | **0.300** | 0.900 | **0.300** |
| `wiki_search` | 18 | 0.556 | 1.000 | 0.000 | 0.222 | 0.000 |

**Ranking by confidence × mapper accuracy systematically prefers predicting "no call."** Fifty of
the 62 top-1 predictions were `NO_CALL`, because an empty argument set is reproduced exactly every
time, so its mapper accuracy is 1.00 and it outranks a `wiki_open` candidate at 0.57 × 0.34. That
is a defect of this ranking rule, not of the workload. PASTE says its hit rate is "per tool call",
which may mean such points are excluded from its denominator, but the paper does not say.
**Excluding the 24 `NO_CALL` points, Wikipedia top-1 falls from 0.516 to 0.263** while top-3 recall
holds at 0.947 and exact-call top-3 falls to 0.158.

## Beside PASTE, and beside our earlier predictors

PASTE's figures are maxima across benchmark families, so our own maxima across subgroups are given
for a like-for-like reading.

| | top-1 tool | top-3 recall | overall hit rate |
|---|---|---|---|
| **PASTE, reported** ("up to", tool-level, denominator not stated) | **27.8 %** | **43.9 %** | **93.8 %** |
| ours, coding held-out 300, pooled | 17.6 % | 23.2 % | 23.2 % tool / **4.7 % exact** |
| ours, coding held-out 300, covered points | 41.2 % | 54.4 % | 54.4 % tool |
| ours, coding held-out 300, best subgroup | 25.2 % | 29.6 % | 29.6 % tool |
| ours, Wikipedia, pooled | 51.6 % | 93.5 % | 93.5 % tool / **45.2 % exact** |
| ours, Wikipedia, tool calls only | 26.3 % | 94.7 % | 94.7 % tool / **15.8 % exact** |

On the comparable metric our coding numbers land below PASTE's and our Wikipedia numbers land on
top of them — 93.5 % against 93.8 % hit rate. **At the argument level the same Wikipedia slate
falls to 45.2 %, and to 15.8 % once the free `NO_CALL` points are removed.** That is the measured
size of the gap the paper's metrics do not cross.

On the same 1 771 coding test points, against our earlier work:

| | tool type | exact call | usable **and** exact |
|---|---|---|---|
| majority class (always `execute_bash`) | 0.487 | — | — |
| transition predictor (`docs/next_call_prediction.md`) | **0.506** | 0.0169 | 0.011 |
| output-copy predictor | 0.271 | 0.0157 | 0.014 |
| **PASTE-style, this work** | 0.155 all / 0.372 covered | **0.0463** | **0.0198** |

**The PASTE-style method is worse on the metric PASTE reports and roughly three times better on
the one it does not.** Its tool-type accuracy is below our crude transition predictor and below the
majority-class baseline, because it abstains at 58 % of points rather than emit a candidate it
cannot instantiate. Exact-call accuracy nearly tripled, 0.0169 → 0.0463, and the usable-and-exact
rate nearly doubled, 0.011 → 0.0198. Mined patterns with fitted argument mappers are a real
improvement over our earlier rules; the paper's own metrics would have scored that improvement as a
regression.

**Budget spent across tools is not budget spent across arguments.** Step 2's Wikipedia prefetcher
spent all three slots on the top-3 titles of one tool and served **76.7 %** of opens
(`docs/wiki/prefetch_step2_results.md`). This predictor spends the same budget of 3 across *tools*
and has the exactly right title in its slate for **30 %** of opens. Same domain, same episodes,
same budget; the allocation rule is the difference.

**Prediction cost is negligible and not comparable to the paper's.** 0.0014 ms mean, 0.0011 ms
median, per decision point: a dict lookup against a 119-pattern pool plus one mapper call. PASTE's
"less than 100 ms of latency overhead" (Section 6.9) is a deployed system including scheduling.
The two numbers measure different things and are not compared.

## Limitations

- One run per test set, by design. No confidence intervals; points are clustered within traces and
  within episodes, and the Wikipedia test set is **62 points from 12 questions** — small enough
  that every Wikipedia figure should be read as indicative.
- `NO_CALL` is 24 of those 62 points and is trivially predictable, which inflates the pooled
  Wikipedia top-1. The tool-call-only row is the honest read, and it is a post-hoc slice of a
  pre-committed metric, not a changed rule.
- The Wikipedia pool holds 11 patterns fitted on 129 points. Two of them predict a *constant*
  search query lifted from one training episode — the same nonsense-constant failure mode the
  transition predictor showed on coding, reappearing at small n.
- Step 2's logs are contaminated by HTTP 429 rate limiting. That contamination is a **timing**
  problem and this experiment uses no timing; it affects the call sequence only in that 6 opens
  received a 274-byte rate-limit body and so carry no payload for argument mapping.
- Page body text is not stored in the episode logs, so a title that appeared only inside a page
  cannot be verified as available. The Wikipedia usable rule is conservative in that direction.
- Deviations from the paper, all recorded in the plan: no speculative execution, no scheduler, no
  isolation, no elastic budget; ranking omits PASTE's resource and duration terms; budget fixed at
  3, so our hit rate is not comparable to the 93.8 % figure, which was measured at an unstated and
  larger budget.
- Two agents, two scaffolds, two models, two tool inventories, neither of them PASTE's. Any
  difference may be a difference in workload rather than in method.
- The held-out 300 traces were read once before, by `pilot/multiturn_model.py` for the modeled
  timing estimate. No label or fitted value from that run enters this one, but they are not
  untouched.
