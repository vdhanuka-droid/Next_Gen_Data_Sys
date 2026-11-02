# Machine-only exploratory opportunity audit: 80 main pairs

> **STATUS (2026-11-02): the headline machine-assigned rates below are UNRELIABLE.** They rest on missing-context assumptions (empty o3 reasoning summaries treated as independence; B's own message excluded for coding) and on cross-pair exposure within traces. Do not use them as opportunity estimates. The audit and labels are kept unchanged for the record.

> **Superseded for candidate selection (2026-11-02)** by the revised exploratory audit of the same sample (`docs/natural_opportunity_phase.md`). The revision also found that the original judge packages showed B's result on the pair card and carried the trace outcome and, for research, the gold answer in the context header. This report and its labels are kept unchanged.

> **EXPLORATORY: machine labels only, unvalidated.** No human reference labels exist. Neither source has timing, so nothing here is a latency or savings claim.

## Configuration (recorded)

- **Judge:** Claude Opus 5.5 (`claude-opus-5-5`), run as fresh Claude Code `general-purpose` subagents with the `opus` model setting.
  - One subagent per trace (5 pairs), with an isolated package: rubric, instructions, pair cards, and each pair's context cut just before call B.
  - The judges saw no heuristic suggestions, prior judge labels, human sheets or reviews.
- **Generation settings:** temperature, seed and max tokens are not exposed for Claude Code subagents (unavailable). One attempt per pair; no retries; no repair.
- **Rubric:** `docs/rubric/audit_rubric_v0.3_machine.md` (audit-v0.3-machine, amendments M1–M7).
- **Prompt:** `config/audit/llm_judge_prompt_v0.2_machine.md`.
- **Freeze:** both were frozen in commit `c023c08` before labeling (`config/audit/machine_audit_freeze.json` records hashes). The 20 calibration pairs were development data.
- **Labels:** `external/audit/machine_labels/main/20261102-011515_claude-opus-5-5/`
  - `labels_NOT_HUMAN.csv` (`label_source = llm:claude-opus-5-5`);
  - raw per-trace JSONL;
  - `run_config.json`;
  - `judge_deviation_reports.jsonl`.

  The directory is gitignored because research rationales contain decrypted benchmark text. The human sheets in `annotations/audit/stage/` are untouched (0 labels).
- **Report path:** `python -m pilot.machine_report --labels <labels_NOT_HUMAN.csv>`, writing `reports/machine_exploratory/main_machine_audit.{md,json}`.
  - It refuses any non-`llm:` label source, and refuses files inside the human annotation directory.
  - The human `pilot.audit_stage estimate` path is unchanged: it still requires a frozen v1.0 rubric and a human `consensus.csv`.
- **Validity:** 79/80 outputs valid. `coding-o61194-p045` was invalid (its rationale did not cite events); it is kept and counted as INVALID_OUTPUT, not repaired.

## Results by workload (machine-assigned)

Rates use the sampling weights in `config/audit/annotation_sample_manifest.json` over each workload's 8 main traces. The trace-weighted rate gives each trace equal weight. The pair-weighted rate gives each eligible pair equal weight (Horvitz–Thompson).

| | Coding (40 pairs; 501 eligible) | Research (40 pairs; 203 eligible) |
|---|---|---|
| Counts: A / B / NOT / UNCERTAIN / invalid | 10 / 4 / 22 / 3 / 1 | 3 / 23 / 10 / 4 / 0 |
| A: trace-weighted / pair-weighted | 0.250 / 0.227 | 0.075 / 0.066 |
| B: trace-weighted / pair-weighted | 0.100 / 0.121 | 0.575 / 0.657 |
| Environment, all valid pairs | BLOCKED 17, UNCERTAIN 22 | BATCH_ONLY 40 |
| Environment, A/B candidates | blocked 9, unknown 5, supported 0 | batch-only 26 (requestable together, executed sequentially) |
| Flagged duplicate/erroneous | 7 | 9 |
| Uncertainty, valid pairs | LOW 15, MEDIUM 23, HIGH 1 | LOW 7, MEDIUM 31, HIGH 2 |

**Evidence tables:** every A and B candidate, with arguments, availability, dependency, state and justification evidence, is in `reports/machine_exploratory/main_machine_audit.md` (local only).

## Reading the numbers: limitations that matter more than the point estimates

1. **Unvalidated.** The labels come from one LLM judge, with no human reference labels, so accuracy, false-positive and false-negative rates are unknown.
2. **The research B rate is probably inflated.** 22 of 26 research A/B labels cite an **empty reasoning summary** before B as evidence that B was not informed by A's result. o3's reasoning exists but is not recorded in the run files, so it is missing context, not evidence of independence. Under rule M6 these should arguably have been UNCERTAIN. Treat 0.58–0.66 as an upper-end machine reading.
3. **Coding gaps.**
   - The text of the agent message that issues B is excluded from coding contexts: it is part of B's own event. This is a package design limitation that leaves B's stated motive unseen.
   - 5 of 14 coding A/B labels lean partly on that absence or on truncated context.
   - Where B's motive mattered, judges marked UNCERTAIN, which inflates coding UNCERTAIN.
4. **Leakage between pairs of the same trace.** One subagent judged all 5 pairs of a trace, and later pairs' contexts reveal events after earlier pairs' B. Three coding judges (o20894, o8695, o5858) reported seeing such events for specific pairs and said they did not use them; this cannot be verified (`judge_deviation_reports.jsonl`).
5. **Sampling.** 8 traces × 5 pairs per workload. Weighted proportions carry large sampling error, and no CIs are given. One model and one scaffold per workload; the research response boundaries are inferred.
6. **No timing.** Nothing can be said about latency or time saved.
7. **The environment usually prevents real overlap:**
   - **coding:** no A/B candidate was judged environment-supported. OpenHands bash is one shell, "one command at a time".
   - **research:** calls are batch-only. Batching would save model rounds, not tool time, unless the client were changed to execute concurrently.

## Candidates for a later execution experiment (clearest first; not run)

Selection: machine label A (or B with LOW uncertainty), LOW uncertainty, read-only state, and independence evidence that does **not** rest on empty reasoning or missing context.

| Pair | Class | Why it is clear | Execution note |
|---|---|---|---|
| `coding-o20894-p009` | A | Two pytest runs on different test files, both argument sets known at [22]; neither result feeds the other. | Needs two shells/processes (OpenHands bash is single-shell). |
| `coding-o54347-p054` | A | CloudFormation and Terraform test suites after the fix; B's stated motive at [120] does not use A's result [119]. | Same; shared `.pytest_cache` writes are the only shared state. |
| `research-l91-q254-p011` | A | Two verification searches for different candidates; all of B's terms were known at [18]. | Batch-only today; concurrent search needs a client change. |
| `research-l55-q844-p002`, `research-l55-q844-p020` | B | Searches on different facets of the question, launched while A tested another facet. | Speculative pair: measures wasted work if A succeeds. |
| `coding-o8695-p037` | A | Cleanup (`rm` temp files) and `git diff`. | **Weaker:** rm and `git diff` touch the same working tree; check untracked-file semantics first. |

Pairs that lean on empty or missing reasoning (most research B labels) should not be used as experiment candidates without human review.
