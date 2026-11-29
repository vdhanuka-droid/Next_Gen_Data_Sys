# Offline next-call prediction on coding traces

Status 2026-11-28: **complete.** At every point where the agent acts after a tool result, two rule-based predictors guess its next tool call from the preceding history only. The question is how often a guess is *exactly* right and *usable*.

- **Rules:** `config/audit/prediction_rules.json`, committed with the drawn trace IDs in `c66b1a2` **before** any trace was fetched, and with the split in `6d6f5e2` **before** anything was fitted.
- **Code:** `pilot/predict_next_call.py`. **Data:** `external/audit/prediction/`. **Output:** `reports/prediction/`.

> **This is not a speed-up result.** No live agent, no model, no execution, no latency. Nothing here is human-validated. `p` below is a prediction accuracy, not a saving.

## What was measured

- **Traces:** 92 coding traces from `nebius/SWE-rebench-openhands-trajectories` — the 32 already used in the audit (8 original main + 24 expansion evaluated) plus **60 new ones** drawn with the same committed generator, continuing at `draws[41:101]` because `draws[40]` was already consumed as expansion-1's replacement. The 8 reserved calibration traces stay reserved and were not touched.
- **Decision points:** one per assistant response that follows a tool result — **5 409** in total, 3 638 train / **1 771 test**. The target is the first tool call of that response.
- **Split:** by trace, seeded, **64 train / 28 test**, committed before any fitting. Predictor (a)'s table is counted on train only; predictor (b) learns nothing.
- **Correct** means tool type *and* arguments match exactly after a normalization rule fixed in advance. No argument is ignored: a predicted `view` without `view_range` does not match an actual `view` with one.
- **Usable** means read-only, arguments available in the visible history, and nothing still in progress (asserted per point, not assumed).

**Target distribution on test:** `execute_bash` 863 (48.7 %), `view` 496 (28.0 %), `str_replace` 147, `create` 143, `think` 58, `task_tracker` 36, `finish` 28. **No decision point ends in a final answer without a call** (0 of 5 409): this agent always closes with the `finish` tool, so that case, though included by the rules, never occurs.

**Cost tags on test:** cheap 520 (29.4 %), expensive 244 (13.8 %), other 1 007 (56.9 %).

## Results (test split, 1 771 decision points)

| | **(a) Transition** | **(b) Output-copy** |
|---|---|---|
| Coverage | 1.000 (1 771) | 0.897 (1 589) |
| Tool-type accuracy | 0.506 | 0.271 |
| Exact-call accuracy | **0.0169** (30) | **0.0157** (25) |
| Usable accuracy | **0.0113** (20) | **0.0157** (25) |
| **p** = usable **and** exact, over all points | **0.011** | **0.014** |
| Predictions that are usable at all | 81 / 1 771 | 1 589 / 1 589 |

Always predicting the train-majority type (`execute_bash`) scores **0.487** on tool type, so predictor (a)'s 0.506 is barely above the baseline.

### Split by the cost of the actual call

| Predictor | Target | n | Coverage | Tool type | Exact call | **p** |
|---|---|---|---|---|---|---|
| (a) Transition | cheap | 520 | 1.000 | 0.123 | 0.0385 | **0.039** |
| (a) Transition | **expensive** | 244 | 1.000 | 0.975 | **0.000** | **0.000** |
| (a) Transition | other | 1 007 | 1.000 | 0.591 | 0.0099 | 0.000 |
| (b) Output-copy | cheap | 520 | 0.873 | 0.949 | 0.0551 | **0.048** |
| (b) Output-copy | **expensive** | 244 | 0.922 | 0.000 | **0.000** | **0.000** |
| (b) Output-copy | other | 1 007 | 0.904 | 0.000 | 0.000 | 0.000 |

## What this says

- **A usable, exactly correct guess happens at about 1 decision point in 70.** p is 1.1 % for the transition predictor and 1.4 % for output-copy. On cheap targets it rises to 3.9 % and 4.8 %; everywhere else it is zero.
- **On expensive calls — the only ones where speculation could save real time — both predictors are exactly 0** over 244 test points. The transition predictor gets their *type* right 97.5 % of the time, because almost every expensive call is `execute_bash`; knowing that the agent is about to run bash is worth nothing without the command.
- **Tool type is easy, arguments are the whole problem.** Output-copy identifies the right *file* in 117 of its 454 cheap-target predictions (25.8 %), but only 25 are exact calls. Of the 92 near misses, **all 92** differ from the actual call solely by `view_range`: the agent asked for a specific line range and the predictor guessed the whole file.
- **The transition predictor's arguments are nonsense by construction**, and the fitted table shows why: after a `view` it predicts `cd /workspace/devrimcavusoglu__pybboxes__0.1 && python tests/run_tests.py`, the train majority, which belongs to one particular repository. Its tool-type number is the only informative one.
- **Most of its predictions could not be launched anyway:** only 81 of 1 771 are usable, because the train-majority bash commands chain with `&&` and are not read-only.

## Limitations

- Two deliberately simple predictors. The 3-step-history predictor and an LLM predictor were out of scope and were not run, so this is a floor on what prediction can do, not a ceiling.
- One dataset, one agent scaffold (OpenHands v0.54.0 CodeActAgent), one model (Qwen3-Coder-480B).
- **Selection bias:** the unchanged replacement rule drops traces whose last call has no result, which here means trajectories truncated at the OpenHands 100-iteration cap. 10 of the 60 new draws were replaced for exactly that reason, so the sample leans towards runs that finished.
- The read-only test is conservative — a single simple command from a fixed allowlist, no pipes or redirection — so usable counts are undercounts.
- `n` = 28 test traces; point counts are clustered within traces and no confidence interval is computed.
- Machine-computed and unvalidated: no human has checked any prediction.

## Provenance note

The HuggingFace datasets-server rows endpoint now refuses this dataset (HTTP 422, parquet scan size limit) for offsets it served in November as well as new ones, so the rows were read from the dataset's own parquet export instead (amendment 1 in the rules). The offset mapping was verified rather than assumed: offsets 8695, 20894 and 64500, fetched earlier through the old endpoint, normalize byte-identically from the parquet, and the export has exactly the committed 67 074 rows.
