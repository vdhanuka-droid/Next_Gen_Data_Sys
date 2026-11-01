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
