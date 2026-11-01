# Dependency-annotation rubric v0.1

Status: DRAFT

This draft is for the three calibration traces. After both raters label them independently and discuss, copy this file to `rubric_v1.0.md`, apply the agreed changes, set `Status: FROZEN`, and fill in the changelog. `pilot.annotate generate --phase main` refuses any rubric that is not FROZEN.

## 1. Unit of annotation

Each ordered **adjacent pair (A, B)** of agent-issued tool calls in one trace, in execution order (agent message index, then position within that message). User-simulator tool calls are not annotated (airline has none). Event indices refer to `annotations/<phase>/context/<trace>.md`.

## 2. Eligibility (mechanical, pre-filled; do not edit)

| `eligibility` | Meaning | In the opportunity-A denominator? |
|---|---|---|
| `eligible` | A and B were issued in different model responses and both executed | yes |
| `already_batched` | A and B were issued in the same model response | no; reported separately, but still labeled |
| `excluded:rejected_call` / `excluded:no_result` | A call was rejected by the orchestrator or has no result | no; labels optional |

UNCERTAIN pairs remain in the denominator but never in the numerator.

## 3. Common launch event

`launch_event` is the event index of the **earliest agent decision point at which A and B could both have been issued**. That is the index of an agent message (tool batch or text) whose model input contained everything both calls need. It must be ≤ A's issue event (`call_a_event`). The default is A's own issue event. Choose an earlier point only if A itself could also have been issued there.

For groups of three or more calls (adjudication only, `groups.csv`), every call must be launchable from the same event, and every pair in the group must be independent, not only the adjacent pairs.

## 4. Fields, in the order you should decide them

Decide dependency safety first; savings never enter the label (rule 10).

1. `args_prereqs_available` (Y/N/UNCERTAIN): at `launch_event`, were all of B's arguments and preconditions known **to the agent**? Count only agent-visible content: the system policy, earlier messages and earlier tool outputs. The user scenario at the top of the context file is hidden from the agent (rule 5). Put the event index where each argument first became visible into `availability_evidence`, e.g. `reservation_id=8JX2WO from user at [5]`.
2. `information_dependency` (Y/N/UNCERTAIN): do B's arguments or its meaningful operation require information first obtained from A's result? A value that appears in A's output but was already known earlier is not a dependency (rule 6).
3. `conditional_necessity` (Y/N/UNCERTAIN): B's arguments were available, but would A's result plausibly change whether B is needed at all? Examples: an eligibility check before a cancellation, or a status lookup before deciding to rebook.
4. `reads_writes_state`: free text naming what A and B read and write (resource and key, e.g. `A reads reservation 8JX2WO; B writes user mia_li_3668 payment balance`), plus any state change or user message between them.
5. `classification` (one value):
   - `INFORMATION_DEPENDENCY` if (2) = Y.
   - `CONDITIONAL` if (2) = N and (3) = Y. This is opportunity B (speculative); it is recorded but not counted as opportunity A.
   - `STATE_CONFLICT` if executing them concurrently or in the other order could change a result or a permitted side effect. This requires examining the actual resource and ordering semantics (rule 4).
   - `INDEPENDENT_REQUIRED` only if (1) = Y, (2) = N, (3) = N and there is no state conflict. Both calls must be required regardless of each other's result. The validator enforces the Y/N/N combination.
   - `UNCERTAIN` whenever evidence is missing (rule 7).
6. `rationale`: one or two sentences citing event indices.
7. `env_support` (SUPPORTED/BLOCKED/UNKNOWN) and `env_evidence`: could this environment, as configured, actually execute the two calls concurrently? This is recorded separately from the dependency label. See section 6.
8. `online_identifiable` (Y/N/UNCERTAIN): could an online agent at `launch_event`, without hindsight, reasonably have known that B would be needed? This is the difference between a hindsight schedule and what an agent could act on. Example: B was requested only because of how the conversation went later, so the answer is N.

## 5. Rules

1. B is dependent if its arguments or meaningful operation require information obtained from A.
2. B is conditional if its arguments are already available but A determines whether B is needed.
3. Concurrent reads can be safe even when they access the same stable resource.
4. Writes require examining the actual resource and ordering semantics. A shared store name alone (e.g. "the airline DB") does not establish a conflict.
5. Information existing in the database does not mean it was already available to the agent.
6. A value appearing in A's output does not prove dependency if the same value was already known.
7. Missing evidence means UNCERTAIN.
8. Intervening user information and state changes must be respected. If B's arguments came from a user message between A and B, they were not available at A's launch point.
9. For larger groups, all calls must be launchable from the same point.
10. Label dependency safety before considering potential savings.

## 6. Environment support in tau2-bench v2.0.0 airline (see `docs/executor_inspection.md`)

- The agent's system prompt contains `airline/policy.md:11`: *"You should only make one tool call at a time…"*. Issuing A and B together violates the policy as given.
- `Orchestrator._execute_tool_calls` (`src/tau2/orchestrator/orchestrator.py:338`) runs a batch in a sequential `for` loop. Even a batched pair never overlaps.
- Default label: `BLOCKED`, with evidence `policy.md:11 + sequential executor`. Use `UNKNOWN` only if something specific to this pair makes support undeterminable. `SUPPORTED` should not occur for the baseline configuration.

## 7. Airline-specific calibration questions (resolve during discussion, then record answers in v1.0)

- `get_user_details(user_id)` followed by `get_reservation_details(id)`: is it INFORMATION_DEPENDENCY when the id is only in the user record, and INDEPENDENT_REQUIRED when the user already stated it?
- Several `get_reservation_details` calls in a row after `get_user_details`: all ids are known from the user record. Are later lookups *required regardless* of earlier results, or CONDITIONAL because the agent is searching for one matching reservation and could stop early?
- `search_direct_flight` / `search_onestop_flight` for the same route and date: is that independent required, or conditional (the one-stop search is only needed if no direct flight fits)?
- A read followed by a write on the same reservation, e.g. `get_reservation_details` then `update_reservation_flights`: when is the read a precondition check (CONDITIONAL / INFORMATION_DEPENDENCY) rather than an independent call?
- `calculate` (a pure function): its inputs usually come from earlier tool outputs, so check availability carefully.
- `transfer_to_human_agents`: the policy orders it before the transfer message. Should it be treated as a STATE_CONFLICT with anything after it?

## Changelog

- v0.1 (2026-10-31): initial draft for calibration.
