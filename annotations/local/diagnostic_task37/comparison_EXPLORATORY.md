# Task 37 diagnostic: original vs batching_permitted vs batching_encouraged (EXPLORATORY)

One run per condition. **No comparison here establishes a speedup or a behavioral effect.** This is a separate diagnostic, not part of the calibration set. Policy-aware success and violations are Claude's proposals pending human review; the upstream reward is automatic.

**Common setup:**
- model `ollama_chat/qwen3:8b`, digest `500a1f06…`, Q4_K_M;
- num_ctx 24576, max_tokens 2048, think=false, temperature 0, seed 300;
- upstream sequential executor;
- local communicate judge (no judge call: task 37 has no `communicate_info`);
- each run is a fresh tau2 process from the task's initial DB, under `caffeinate -i`;
- no raw-response flags; suspension about 0 s in all three.

The only difference is the agent prompt, verified in the raw requests:

| Condition | One-call sentence | Hint |
|---|---|---|
| original | present | absent |
| permitted | removed | absent |
| encouraged | removed | present |

The original run is the calibration trace at project commit `0d53484`. The diagnostic manifests record the same commit plus uncommitted edits to `pilot/collect.py` (diagnostic mode), `pilot/estimate.py` and docs. None of these edits touches the prompt, model or executor path.

| | original (calibration) | batching_permitted | batching_encouraged |
|---|---|---|---|
| Run dir | `runs/local/calibration/task37__20261101-123013` | `runs/local/diagnostic/batching_permitted/task37__20261101-131608` | `runs/local/diagnostic/batching_encouraged/task37__20261101-131851` |
| IFOYYZ + NQNU5R lookups in one response | no ([2], [4]) | no ([2], [4]) | **yes** ([2], plus M20IZO: 3 reads) |
| Agent model requests | 7 | 7 | 5 |
| Tool calls (duplicates) | 8 (3: repeated write batch) | 8 (3: repeated write batch) | 6 (0) |
| Multi-call responses | 2 (3 writes each) | 2 (3 writes each) | 2 (3 reads; 3 writes) |
| Agent inference s | 116.4 | 127.9 | 143.4 |
| User-simulator s | 21.5 | 25.5 | 21.1 |
| Tool exec ms | 3.0 | 4.7 | 3.5 |
| Dialogue elapsed s (task_wall) | 137.9 | 153.4 | 164.5 |
| First agent request: prompt-eval s | 0.3 (prompt cache warm from task 23) | 18.0 (cold) | 17.9 (cold) |
| Termination | user_stop | user_stop | user_stop |
| Upstream reward | 0.0 (DB mismatch) | 0.0 (DB mismatch) | 0.0 (DB mismatch) |
| Policy-aware success (proposed) | FAIL | FAIL | FAIL |
| Explicit confirmation before writes | no | no | yes: [6] lists the reservations and asks; user confirms at [7] |
| Completed violations (proposed) | see below (9 items) | same pattern as original (8 items) | 5 items |

**Proposed completed violations.** No condition has an attempted-only violation, because every write succeeded. Policy line references: confirmation policy.md:7; one call at a time policy.md:11 (applies to the original only); cancellation rules policy.md:136–148; information policy.md:9.

| Violation | original | permitted | encouraged |
|---|---|---|---|
| Writes without explicit confirmation | yes (6 writes) | yes (6 writes) | no (rater question: [6] omits prices and payment method) |
| More than one call at a time | yes (×2) | n/a: rule relaxed | n/a: rule relaxed |
| Cancelled IFOYYZ (basic economy, no insurance, booked >24 h ago) | yes | yes | yes |
| Cancelled NQNU5R (flights already flown, so transfer required) | yes | yes | yes |
| Cancellation reason and user id not obtained from the user | yes | yes | yes |
| M20IZO route replaced with IFOYYZ's flights | yes | yes | no (own flights HAT268/HAT010 kept) |
| Charged card 5018 although the user asked for 7334 | yes | yes | yes (despite [7] restating 7334) |
| Told the user the charge was on 7334 | yes [16] | yes [16], [18] | yes [12] |
| Duplicate writes | yes [10] | yes [10] | no |

## Did batching avoid a model round?

- **Lookup step:** under encouraged, the agent reached its first post-lookup decision after **one** agent request, against **two** in the original and permitted runs. The two reads, plus a third (M20IZO, a gold read), came back in one response and were executed sequentially by the unchanged executor. So one agent round was avoided at that step.
- **No time saved at that step in this instance:**
  - Ollama's own breakdown for the batched request is 17.9 s cold prompt evaluation plus 7.7 s generating 76 tokens.
  - The permitted run's two requests were 18.0 s cold prompt + 2.4 s generation, then 1.8 s prompt + 2.6 s generation.
  - Excluding the cold-prompt cost that both runs paid, the batched round took 7.7 s against 6.8 s for two rounds. It generated more tokens (three calls) and still had to process the next prompt.
  - This is one observation, not an estimate.
- **The whole-trajectory difference (5 vs 7 agent requests) does not come from the batch.** It comes from a different downstream path: a 535-token summary-and-confirmation message (62.7 s), no duplicate write batch, a different closing exchange. The encouraged run's longer elapsed time comes mostly from that long message.
- **Old durations should not be subtracted:**
  - Ollama's prompt cache made the original run's first agent call about 18 s cheaper. The cache was warm from task 23, which used the same system prompt; the diagnostic arms use different prompts and started cold.
  - The single cache slot is also evicted on every switch between agent and user simulator, which adds about 15 s of re-processing to some later agent calls in all three runs.
  - Cache state, not batching, dominates per-call latency differences here.

## Exploratory reading

- **Permitting batching changed nothing visible:** the permitted trajectory is nearly identical to the original, with the same calls and duplicates.
- **Encouraging it did produce the lookup batch,** and in this one run coincided with fewer duplicate and route errors and with a confirmation step. With n = 1 per condition and divergent trajectories, none of this can be attributed to the prompt.
- **Measured tool time is milliseconds** in every condition.
- **Any latency study of round avoidance must control for prompt-cache state.** For example: identical warm-up, cache-cleared starts, or reporting prompt-eval and generation time separately. That is a design note, not a change made here.

## Status: CLOSED (2026-11-02)

Findings preserved as stated:
- Encouragement produced a batch (the lookups in one response) in **one** run.
- **No latency improvement was demonstrated.**
- All three trajectories (original, permitted, encouraged) **failed** the upstream task evaluation (reward 0.0).
- Policy findings are **provisional** until human review.
- Prompt-cache state and divergent downstream trajectories limit any timing comparison.
- The encouraged run's three-read batch versus the permitted run's two separate reads is **not a matched-work comparison**: the batch also read M20IZO.

No further live runs are planned for this diagnostic.
