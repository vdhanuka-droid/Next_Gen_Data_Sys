# Opportunity audit: human annotation stage

Status 2026-11-02: packages ready; **no human labels exist; no estimates have been produced.**

## What was fixed before labeling

- **Configuration freeze:** commit `2a41824` contains the audit code, the source inventory, `config/audit/selection_rules.json` and `config/audit/selected.json`. It freezes the configuration before human labeling. It is **not** evidence of earlier preregistration: the trace selection rule was applied before that commit.
- **Sampling procedure:** `config/audit/annotation_sampling.json` (seed 20261104; 5 pairs per trace, uniform without replacement; 2 calibration traces per workload), recorded before drawing.
- **Sample manifest:** `config/audit/annotation_sample_manifest.json`, drawn once; the command refuses to redraw. For every trace it records:
  - the stage (calibration or main);
  - the total eligible pair count `n_eligible_pairs`;
  - `k_sampled`;
  - each sampled pair's inclusion probability `k/n`;
  - the sampled pair and call IDs.

  All 20 traces have at least 13 eligible pairs, so no short-trace rule applied.
- **Calibration traces:** coding `coding-o49437` and `coding-o26601`; research `research-l541-q923` and `research-l198-q471`.

## Materials

| What | Path | Notes |
|---|---|---|
| Rubric for calibration | `docs/rubric/audit_rubric_v0.2.md` | DRAFT; `rubric_version = audit-v0.2` |
| Rater A sheets | `annotations/audit/stage/calibration/rater_A.csv` (20 rows), `annotations/audit/stage/main/rater_A.csv` (80 rows) | blank; IDs and tools only |
| Rater B sheets | `annotations/audit/stage/calibration/rater_B.csv` (20), `annotations/audit/stage/main/rater_B.csv` (80) | blank, identical rows |
| Rater READMEs | `external/audit/annotation_packages/rater_A/README.md`, `.../rater_B/README.md` | |
| Pair cards (100) | `external/audit/annotation_packages/cards/<pair_id>.md` | Each card has: stable trace and call IDs; the proposed launch point (A's issuing response, to be assessed); full arguments and results of A and B; every intervening message and result; a state-change list; the path to the full preceding context. **Local only, never publish** (research content is decrypted). |
| Full contexts | `external/audit/<workload>/context/<trace_id>.md` | local only |
| Automated suggestions | `external/audit/annotation_packages/ADJUDICATION_ONLY/*NOT_HUMAN.csv` | for adjudication only; not in either rater's materials |
| Task-outcome sheets | `external/audit/<workload>/outcome_review.csv` | optional; research rows hold gold answers |

## Exact commands (run from `~/parallel-tools-pilot`; `PY=vendor/tau2-bench/.venv/bin/python`)

**Calibration**

```bash
$PY -m pilot.audit_stage validate  --stage calibration    # each rater, until 0 problems
$PY -m pilot.audit_stage agreement --stage calibration    # BEFORE discussion -> annotations/audit/stage/calibration/agreement.json
$PY -m pilot.audit_stage consensus --stage calibration    # optional discussion template
# discuss, revise the rubric, save docs/rubric/audit_rubric_v1.0.md containing "Status: FROZEN"
```

**Main**

```bash
$PY -m pilot.audit_stage validate  --stage main           # requires the frozen v1.0 rubric; rubric_version = audit-v1.0
$PY -m pilot.audit_stage agreement --stage main           # BEFORE adjudication -> annotations/audit/stage/main/agreement.json
$PY -m pilot.audit_stage consensus --stage main           # -> consensus_template.csv; adjudicate and save as consensus.csv
$PY -m pilot.audit_stage check-consensus --stage main
$PY -m pilot.audit_stage estimate  --stage main           # -> reports/audit_main_estimates.json
```

**Guards** (all verified on the blank sheets):
- agreement refuses until both sheets validate;
- consensus refuses before agreement exists;
- estimate refuses without the frozen rubric and a valid main `consensus.csv`;
- estimate never uses calibration labels.

## What the estimates will contain

Reported for each workload and for each of OPPORTUNITY_A and OPPORTUNITY_B, over the 8 main traces:

- **trace-weighted rate:** the mean over traces of the within-trace sampled proportion; each trace counts equally;
- **pair-weighted rate:** Σ n_t·p̂_t / Σ n_t, using each trace's eligible-pair count (Horvitz–Thompson weights n_t/k_t); each eligible pair counts equally;
- per-trace sampled counts and UNCERTAIN counts (UNCERTAIN stays in the denominator);
- the sampled label counts, as descriptive counts only.

The unweighted proportion of sampled pairs is **not** reported as a corpus pair rate. With only 8 traces × 5 pairs per workload there are no confidence intervals and no latency or saving figures, because the sources have no timing.

## What each human must complete

**Rater A and rater B, each independently:**

1. Read `docs/rubric/audit_rubric_v0.2.md` and your README.
2. **Calibration:** fill every rater column of `annotations/audit/stage/calibration/rater_<X>.csv` (20 rows).
   - Use the pair card in `card_file`, and the context file where needed.
   - `rater_id` = your initials (different from the other rater's), `rubric_version` = `audit-v0.2`, `label_source` = `human`.
   - Required: `launch_event_assessed` (event index or NONE), every Y/N/UNCERTAIN field, the two environment fields, `already_batched_assessment` (`NOT_VERIFIABLE` or `UNCERTAIN` for research rows), `uncertainty`, `classification`, `rationale` (cite events).
   - Run `validate --stage calibration` until it reports 0 problems.
   - Do not open the other sheet or anything in `ADJUDICATION_ONLY/`.
3. After the rubric is frozen: fill `annotations/audit/stage/main/rater_<X>.csv` (80 rows) the same way, with `rubric_version` = `audit-v1.0`, still independently. Validate.

**Both together:**

4. After both calibration sheets validate: run `agreement --stage calibration`, then discuss disagreements. Write `docs/rubric/audit_rubric_v1.0.md` (start from v0.2, record the changes, include the line `Status: FROZEN`). Commit it before main labeling.
5. After both main sheets validate: run `agreement --stage main` **before** discussing any main pair. Then run `consensus --stage main`, adjudicate every row in `consensus_template.csv`:
   - fill all `final_*` fields;
   - fill `adjudicators` and `adjudication_note`;
   - optionally consult `ADJUDICATION_ONLY/main_suggestions_auto_NOT_HUMAN.csv`.

   Save it as `consensus.csv` and run `check-consensus`.
6. Run `estimate --stage main`.

**Optional:** fill `human_task_success` in `external/audit/research/outcome_review.csv` by comparing each final answer with the gold answer, since per-query correctness is not published.

## Local LLM judge (provisional machine labels)

Code: `pilot/llm_judge.py`. Prompt: `config/audit/llm_judge_prompt_v0.1.md` (versioned; its sha256 is recorded per run).

**Model and settings:** `qwen3:8b` via local Ollama (digest recorded), thinking on, temperature 0, seed 300, num_ctx 24576, num_predict 8192.

**Input per pair:** the rubric, the preceding trace context (task head plus the most recent part when too long; truncation recorded), and the pair card. Output is constrained by a JSON schema and must cite event numbers. Invalid outputs are recorded, never repaired or retried.

**Where outputs go:** `external/audit/annotation_packages/ADJUDICATION_ONLY/llm_judge/<stage>/<run_id>/`:
- `run_config.json`;
- `raw_responses.jsonl` (including the model's thinking);
- `labels_NOT_HUMAN.csv`.

Raters must not open this directory before their own labels are final. `label_source` is `llm:qwen3:8b`. These labels never enter rater sheets, agreement statistics or `pilot.audit_stage estimate`.

**Procedure:**
1. Run the judge on the 20 calibration pairs (`run --stage calibration`). Raters do not see the output.
2. Raters label the same 20 pairs independently, then discuss and adjudicate them into `annotations/audit/stage/calibration/consensus.csv`. That file is the reference set.
3. `$PY -m pilot.llm_judge evaluate --stage calibration --run <run_dir>` reports:
   - A precision (how many predicted A are real) and A recall (how many real A are missed), with the pair IDs;
   - the same for B;
   - abstention (UNCERTAIN plus invalid outputs);
   - how well conditional necessity is separated from information dependency;
   - per-field agreement.

   Inspect the mistakes, especially false A, and revise the prompt as a new version. Calibration is a **development set**: metrics on it are not a reliability estimate.
4. Freeze the prompt. Validate it on fresh human-labeled pairs that were not used for prompt development; the 80 main pairs can serve, since they are labeled independently and adjudicated anyway.
5. Only if validation is adequate, run the judge on the remaining unsampled pairs (802). Then:
   - human-audit a random sample of its labels;
   - review every claimed opportunity A and B.

Until then, describe all judge output as provisional machine labels.

**Caveats:**
- 20 calibration pairs can expose problems but cannot establish reliability.
- Labeling all pairs by machine removes within-trace sampling uncertainty, not systematic labeling error.
- The airline-agent results say nothing directly about Qwen's ability as a judge; this test measures that.

**Mechanics check:** the first run was a one-pair check (`…/calibration/20261102-001025_MECHANICS_CHECK_schema_v0`). It exposed a schema gap: the launch event could be blank. The schema now requires an integer (-1 = NONE). That run's label is invalid and is not used.

### Judge runs on the calibration pairs (2026-11-02)

| Run (`ADJUDICATION_ONLY/llm_judge/calibration/…`) | Judge | Status |
|---|---|---|
| `20261102-001025_MECHANICS_CHECK_schema_v0` | qwen3:8b | One-pair mechanics check; found the blank-launch-event schema gap. Not used. |
| `20261102-001600_qwen_INVALID_context_leak_stopped_at_9` | qwen3:8b | **Invalid:** context leak (below); stopped at 9 of 20. Not used. |
| `20261102-005915_claude-opus-5-5_INVALID_context_leak` | Claude Opus 5.5 subagents | **Invalid:** context leak. One judge also substituted another pair's context file. Not used. |
| `20261102-010157_claude-opus-5-5` | Claude Opus 5.5 (fresh Claude Code subagents, model setting `opus`, one per trace, isolated packages) | **Current:** 20/20 valid outputs, no parse errors. Judges reported no protocol deviations, apart from paging through long files. Labels hidden from raters. |

**Context-leak bug, now fixed.** Context files gave no `### [n]` heading to agent turns that had a tool call but no text. The excerpt function cut at call B's heading and fell back to the **whole trace** when that heading was missing. That affected every research pair, coding pairs whose B turn had no text, and Qwen's truncated prompts, which kept the end of the trace. The fix:
- every event now gets a heading;
- the excerpt refuses to run if B's heading is missing or any event ≥ B is present;
- all 20 calibration excerpts were verified to run exactly from [0] to [B−1];
- context files were regenerated. Rater context files now have a heading for every event; cards and sheets are unchanged.

**Point for the calibration discussion:** one Opus judge set `launch_event_assessed = NONE` whenever B depends on information first seen in A's result, even when B's literal argument text appeared earlier. The rubric should state whether that is intended.
