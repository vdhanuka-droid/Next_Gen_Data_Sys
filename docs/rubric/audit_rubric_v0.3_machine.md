# Opportunity audit rubric, audit-v0.3-machine

Status: FROZEN-MACHINE (2026-11-02). Frozen for the machine-only exploratory audit of the 80 main pairs; not edited after labeling starts.

This version is for machine labels only. It is **not** the human-stage `audit_rubric_v1.0.md`. Human annotation and human validation are deferred, and the human-stage checks still require that file.

The calibration pairs (and the judge runs on them) are development data.

## Machine-audit amendments (these take precedence over the v0.2 text below)

M1. **OPPORTUNITY_A:** justified, required calls that were independently launchable at a common launch point. Requires:
- available = Y;
- information and state dependency = N;
- justified = Y and required = Y;
- conditional = N;
- duplicate_or_erroneous = NONE.

M2. **OPPORTUNITY_B:** a **justified speculative** call whose actual arguments and prerequisites were available at the launch point, but whose necessity was conditional. "Conditional" covers both of these:
- a call needed only for some outcomes of A;
- a speculative alternative (e.g. a competing search hypothesis) whose usefulness depends on what other calls find.

Requires:
- available = Y;
- information and state dependency = N;
- **justified = Y**;
- conditional = Y;
- duplicate_or_erroneous = NONE.

M3. **Information from A blocks A and B.** If information first learned from A's result is needed for B (its arguments or the decision to make it), then information_dependency = Y and the pair is neither A nor B, whether or not B's literal argument text appeared earlier. In that case launch_event_assessed = NONE.

M4. **Unsuccessful is not erroneous.** A call that fails, returns nothing useful, or matches nothing is **not automatically** erroneous or redundant. Mark `duplicate_or_erroneous` only for a real repeat without new purpose, wrong or malformed arguments, or a failure caused by an agent mistake that was foreseeable from the context. A reasonable search that simply found nothing is not erroneous.

M5. **Environment support is separate.** Unknown environment support (`env_concurrency_support = UNCERTAIN`) never makes structural independence, availability or the classification uncertain. Judge the structure first, then environment support on its own.

M6. **Missing context means uncertainty.** If the context needed to decide a field is missing or truncated, mark it UNCERTAIN and say what is missing. Do not invent an explanation or assume unseen events.

M7. **Required evidence fields** (free text, citing event numbers):
- availability_evidence;
- dependency_evidence (information dependencies);
- state_interactions (relevant state reads and writes between A and B, or "none");
- justification_evidence;
- env_evidence;
- rationale (overall).

---


Changes from v0.1:
- explicit rules for information dependency from search results;
- opportunity B requires that the actual arguments were available;
- missing evidence means UNCERTAIN;
- independence, justification and environment support are judged separately;
- inferred research batching is never a verified observation;
- sampled-pair packages with pair cards.

## 1. Unit and materials

One row is a sampled adjacent pair (A, B) of work calls. `think` and `finish` are excluded from pairs and shown as intervening events. For each row:

- **Pair card** (`card_file`, under `external/audit/annotation_packages/cards/`, local only, never publish): stable trace and call IDs, the proposed launch point, full arguments and results of A and B, every event between A's issue and B's issue, a state-change list, and the path to the full preceding context.
- **Full context:** `external/audit/<workload>/context/<trace_id>.md`, events `[0]` through B's issue.
- **Do not open:** anything named `*NOT_HUMAN*` or `ADJUDICATION_ONLY/` before adjudication, and do not open the other rater's sheet.

## 2. Proposed launch point

`proposed_launch_event` is the model response that issued A. It is a **proposal to assess**, not a given. In `launch_event_assessed`, enter the earliest event index at which B, *with its actual arguments*, could have been issued together with A. Enter `NONE` if there is no such point.

## 3. Fields (judge each on its own evidence; do not let one field decide another)

**Independence** (is B independent of A?)

- `args_prereqs_available_at_launch` (Y/N/UNCERTAIN): at the launch point, were B's **actual** arguments and all prerequisites available from what the agent had seen? The test is the arguments B actually used, not some other call the agent might have made.
- `information_dependency` (Y/N/UNCERTAIN): **Y if B's arguments, or the decision to make B, use new information that first appeared in A's result.** This includes new information from earlier search results: a query that adds a name, ID, date, phrase or document ID first seen in A's results, or a reformulation the reasoning attributes to what A returned (e.g. "those results weren't useful, so try…"), is information-dependent.
- `state_dependency` (Y/N/UNCERTAIN): A changes state that B reads or writes (files, shell state, working directory, processes, installed packages), or the order of A and B would change either outcome.
- `conditional_necessity` (Y/N/UNCERTAIN): B is needed only for some outcomes of A, for example a fallback query run only because A failed.

**Task justification** (judged separately from independence)

- `calls_justified` (Y/N/UNCERTAIN): both calls are reasonable steps given what the agent knew.
- `calls_required` (Y/N/UNCERTAIN): a competent agent on this path needs both, regardless of the other's result.
- `duplicate_or_erroneous` (NONE/A/B/BOTH/UNCERTAIN): a repeat without new purpose, wrong or malformed arguments, or a failure caused by agent error.

**Environment support** (judged separately; never changes the classification)

- `env_permission` (PERMITTED/PROHIBITED/UNCERTAIN): do the scaffold's instructions or tool descriptions permit issuing A and B together?
- `env_concurrency_support` (SUPPORTED/BATCH_ONLY/BLOCKED/UNCERTAIN): could they actually run concurrently? BATCH_ONLY means accepted in one response but executed sequentially.
- **Defaults:**
  - coding: bash/bash = BLOCKED (one persistent shell, "One command at a time"); otherwise UNCERTAIN unless evidence is cited;
  - research: BATCH_ONLY (the client executes calls in a sequential loop).

**Batching**

- `already_batched_assessment` (Y/N/NOT_VERIFIABLE/UNCERTAIN):
  - **coding:** response boundaries are recorded, so answer Y or N from the card.
  - **research:** boundaries are **inferred** from reasoning items, never recorded. Answer `NOT_VERIFIABLE` (or UNCERTAIN). Y and N are rejected by the validator. Inferred research boundaries must never be reported as verified batching observations.

**Overall**

- `uncertainty` (LOW/MEDIUM/HIGH): your confidence in the row.
- `classification`: see §4.
- `rationale`: required. Cite event indices.
- `notes`: optional.

## 4. Classification (enforced by `pilot.audit_stage validate`)

- **Missing evidence means UNCERTAIN.** If the card and context do not let you decide a field, mark it UNCERTAIN. If any deciding field (availability, information dependency, state dependency, conditional necessity, duplicate/erroneous) is UNCERTAIN, the classification must be UNCERTAIN.
- **OPPORTUNITY_A** (justified, required, dependency-safe work that could launch together):
  - available = Y and launch_event_assessed ≤ A's event;
  - information and state dependency = N;
  - justified = Y and required = Y;
  - conditional = N;
  - duplicate_or_erroneous = NONE.
- **OPPORTUNITY_B** (speculative): conditional necessity = Y **and** B's actual arguments and prerequisites were available at the launch point (available = Y), with:
  - information and state dependency = N;
  - duplicate_or_erroneous = NONE.

  A conditional call whose arguments were *not* available earlier is NOT_OPPORTUNITY. A fallback query built from A's results is information-dependent, not B.
- **NOT_OPPORTUNITY:** everything else decided, including all duplicates and erroneous calls.

## 5. Procedure

1. **Calibration** (20 pairs: 2 traces × 5 pairs × 2 workloads): label independently under audit-v0.2, validate, compute agreement (`agreement --stage calibration`) **before** discussion.
2. **Discussion:** resolve disagreements, record the rubric changes, and freeze `audit_rubric_v1.0.md` (`Status: FROZEN`). Calibration consensus is optional and is not used in estimates.
3. **Main** (80 pairs: 8 traces × 5 pairs × 2 workloads): label independently under audit-v1.0, validate, compute agreement **before** adjudication, then adjudicate into `consensus.csv`.
4. **Estimates:** produced only from the main `consensus.csv`, as trace-weighted and pair-weighted rates using the inclusion probabilities in `config/audit/annotation_sample_manifest.json`. An unweighted proportion of sampled pairs is not a corpus pair rate. Neither source has timing, so no latency or savings are reported.
