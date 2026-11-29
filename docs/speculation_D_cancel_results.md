# Cancel-on-mismatch: the cost of a wrong guess when you stop it

**Machine-generated and unvalidated.**

Protocol: `config/execution_plans/speculation_D_cancel.json`, committed with the harness branch at
`4a8f6a3` before any trial. The task entry — task text, speculative commands and the wrong call —
is read from the frozen `speculation_D.json` at run time rather than copied, so it cannot drift.
C, D and D-miss run exactly the code they ran before.

**Question.** The speculation phase measured a wrong guess at **M = +2.79 s** on the long aws-cli
task, with the wrong call left running to the end of the trial. A real speculative executor would
kill it the moment the agent asks for something else. With S = 4.34 s, the best predictor found
(repeat-last-command, 0.132 per launch, 95 % CI [0.087, 0.196]) breaks even only if M is under
roughly 0.4–0.7 s. M was the only remaining lever.

**Condition D-miss-cancel.** Identical to D-miss except that at the first model response requesting
a tool call, any speculative call not among the requested calls is terminated — SIGTERM to its
process group, SIGKILL after 5 s — **before** the model's own calls are dispatched. Fires at most
once per trial, logged whether or not the process was still alive.

10 blocks of `[C, D-miss, D-miss-cancel]` in resolved random orders, 3 warm-ups, 33 trials.

## Result

| paired, within block | median | blocks favouring |
|---|---|---|
| **D-miss-cancel − C** | **−0.06 s** | 5 / 10 cancel, 5 / 10 C |
| D-miss − C (same blocks) | **+2.53 s** | 0 / 10 D-miss |
| D-miss-cancel − D-miss | **−3.17 s** | **10 / 10 cancel** |

Bootstrap 95 % interval for the M_cancel median (20 000 resamples, seed 20261130):
**[−0.74, +0.50] s**; per-block range −1.95 to +1.00 s.

Condition medians, for reference only: C 45.34 s, D-miss 48.25 s, D-miss-cancel 45.30 s.
Model throughput 11.14 / 10.62 / 10.82 tokens per second.

**The cancellation itself:** fired in 10 of 10 trials, at a median **3.73 s** from task start. The
wrong call ran a median of **3.66 s** before being killed, against **48.24 s** when it was left
alone. SIGTERM every time, no SIGKILL, worst cancel cost **38 ms**, no leftover processes and no
pre-trial strays in any of the 33 trials.

So the miss cost collapses from +2.79 s to something **indistinguishable from zero** at this sample
size. D-miss loses to C in 10 blocks out of 10; D-miss-cancel splits 5–5.

## What it does to break-even

`r* = M / (S + M)` with S = 4.34 s, against the measured hit rate 0.132 [0.087, 0.196]:

| M | source | break-even r* | EV per launch at p = 0.132 | at p = 0.087 |
|---|---|---|---|---|
| 2.79 s | wrong call left running (frozen phase) | 0.391 | −1.85 s | −2.17 s |
| 1.00 s | most adverse block here | 0.187 | −0.30 s | −0.54 s |
| 0.50 s | bootstrap upper bound | 0.103 | **+0.14 s** | −0.08 s |
| ≈ 0 s | measured median | ≈ 0 | **+0.57 s** | **+0.38 s** |

**This is a positive design result, and it is not a clean win.** Under the measured median miss
cost the point estimate pays and so does the lower end of the hit-rate interval. Under the most
adverse single block it does not. The honest statement is that cancellation moves break-even from
39 % down to somewhere between 0 and 19 %, and the measured 13.2 % sits inside that band rather
than clearly above or below it.

## Correction to the pre-registration

The plan predicted M_cancel "cannot reach zero: the wrong call still competes with the first model
turn, which is 15–19 s on this task." That was wrong about which turn: 15–19 s is the **final**
turn, where the model writes its answer. The first turn only emits two tool calls and takes about
3.7 s, which is why the wrong call is killed after 3.66 s and why M_cancel lands at zero rather
than at a few seconds. The prediction is left as committed and corrected here.

## Integrity

33 of 33 trials `ok` and correct, every trial latency-eligible (no sleep), repository fingerprint
unchanged for all, 0 leftover processes, 0 pre-trial strays. Nothing excluded and nothing retried:
block 5's D-miss trial took 85.84 s with the wrong call running 85.8 s, at 6.84 tokens per second
and 105 s of tool wall time — a machine-wide slowdown, kept, which is why the paired median is the
quoted statistic.

### Gitignored state after a killed process

The fingerprint above is `git status --porcelain --untracked-files=all`, which does not see
gitignored paths, so a suite killed mid-run could in principle leave a damaged cache there
without the check noticing. Verified post-hoc over all 108 trials of this experiment and of
`spec_D` on both tasks, 35 of which terminated a pytest process, by attributing every gitignored
file in each workspace to the recorded wall-clock window its mtime falls in. **Zero gitignored
files were written during any trial in which a process was killed.** One was written during
`smoke_C`, an unmeasured baseline trial with no kill; the other 802 predate the experiments
(latest ignored write 2026-11-28 15:09:26, first trial 15:18:34), so the caches were already warm
before measurement. Neither workspace holds a `.pytest_cache`, coverage data, junit output, or any
zero-byte, `.tmp`, `.part` or lock file: every command in every condition runs
`-p no:cacheprovider` and writes junit to the trial directory outside the repository. All 793
`.pyc` files, re-read under the interpreter that wrote them (3.9.21 for aws-cli, 3.8.20 for
checkov), have a complete 16-byte header and a body `marshal` loads; 0 malformed. CPython writes a
`.pyc` to a temporary name and renames it, so a signal mid-import cannot leave a partial one.

This is a post-hoc reconstruction, not the paired before/after snapshot it should have been: it
would miss a file written during a killed trial and overwritten afterwards. Given that 802 of the
803 gitignored files predate the experiments and none of the suspect file classes exist at all,
the remaining exposure is small, but it is weaker evidence than snapshotting around each trial.

Rerun with `python3 pilot/check_ignored_state.py` (read-only; it reruns no trial).

## Limitations

- One task, one wrong call, one machine, 10 blocks.
- The wrong call here is large (64.5 s standalone). Cancelling a large wrong call recovers more
  than cancelling a small one, so M_cancel is not a general constant.
- M_cancel ≈ 0 because this agent asks for its tools 3.7 s in. An agent that thinks for longer
  before its first call would leave a wrong guess running longer and pay more.
- S comes from this harness and the hit rate from offline traces, so the break-even comparison
  remains an estimate joining two different measurements.
- `fingerprint()` does not pass `--ignored`, so gitignored state was reconstructed after the
  fact rather than checked prospectively. The harness is frozen; adding `--ignored` to the
  state check is future work.
- Machine-generated and unvalidated; no human checked any trial.
