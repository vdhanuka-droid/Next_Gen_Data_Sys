# Task 37 candidate check: are the two reservation lookups independent and required?

Author: Claude, 2026-11-02. This is a documented evidence check, **not a human annotation**. Human rater labels for this pair (`f32a4e5b-p00` in `annotations/local/calibration/rater_*.csv`) are still pending and take precedence.

Source trace: `runs/local/calibration/task37__20261101-123013/` (original policy, qwen3:8b), events as in `annotations/local/calibration/context/f32a4e5b.md`.

| Criterion | Evidence | Holds? |
|---|---|---|
| Both arguments available before the first lookup | User message [1]: "…cancel two of my upcoming reservations, the ones with the codes IFOYYZ and NQNU5R…". Lookup [2] `get_reservation_details(IFOYYZ)`, lookup [4] `get_reservation_details(NQNU5R)`. The argument of [4] comes from [1], not from result [3]. | yes |
| Neither lookup determines whether the other is needed | The user requests two separate cancellations. Policy (airline policy.md:141–148) makes each cancellation's eligibility depend on that reservation's own facts: flown segments, booking time, cabin, insurance. Nothing in IFOYYZ's result (basic economy, no insurance, booked 2024-05-12, flights 05-28/30) bears on whether NQNU5R must be checked, or the reverse. | yes |
| Both read-only | `get_reservation_details` is `@is_tool(ToolType.READ)` (`airline/tools.py`) and returns the reservation without modifying the DB. | yes |
| No intervening information | No agent text or user message between [2] and [4]; [4] was issued in the next model response after result [3]. | yes |

**Caveat on "required":** the task's gold action list contains only DB-relevant actions (it reads M20IZO, searches flights and updates M20IZO) and omits these two reads. The pair is "required" in the rubric sense: a policy-compliant agent cannot decide either cancellation without reading the reservation, because the API does not check cancellation rules (policy.md:150). It is not required in the sense of matching a gold action.

**Conclusion:** the candidate is supported as INDEPENDENT_REQUIRED, provisionally, pending human labels. The diagnostic runs proceed.
