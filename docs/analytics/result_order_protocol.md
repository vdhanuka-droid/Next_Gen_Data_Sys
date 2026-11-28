# Result-order diagnostic and deterministic tool results

## Step 1: controlled final-answer replay

Plan: `config/diagnostic_plans/taxi_result_order_v1.json`. Runner: `pilot/analytics/order_probe.py`.

The input is the committed T02 b1_C history, ending after its SQL tools return and before its final answer. Conditions preserve the same prompts, SQL, call IDs, values, columns, payment result and tool definitions. Only borough-row order varies: original, deterministic alphabetical, or historical b1_B successful order. Counter-based multiset checks preserve duplicates and reject information changes. Historical successful order is a development positive control; alphabetical order was fixed before observing its diagnostic outcome.

Preparation saves the exact histories and source/configuration snapshot before any requests. The schedule has one warm-up per condition and three randomized blocks, no retries. Qwen3-8B settings remain unchanged. All responses, including invalid JSON, are preserved. The diagnostic evaluates final-generation behavior only, not query selection, execution, or end-to-end speedup. It requires the existing committed traces, not a new taxi-data download.

```sh
.venv-analytics/bin/python -m unittest discover -s tests -p 'test_sql*.py' -v
.venv-analytics/bin/python -m pilot.analytics.order_probe prepare
caffeinate -i .venv-analytics/bin/python -m pilot.analytics.order_probe run
.venv-analytics/bin/python -m pilot.analytics.order_probe report
```

Outputs already exist. Reproductions need a new declared output directory, not overwriting or outcome-based retries. [Diagnostic results](results/order_diagnostic/results.md) include exact inputs and raw responses.

## Step 2: deterministic serialization

Plan: `config/execution_plans/e2e_taxi_q1_2024_v4_canonical_rows.json`.

The SQL tool adds `row_order=canonical_unordered`. For a complete result without a top-level SQL ORDER BY, it sorts rows by their deterministic JSON representation before returning them to the model. This is a stable presentation order, not a numeric ordering guarantee. It does not change columns, data values, SQL, or the result multiset.

Explicit top-level ORDER BY is respected. Truncated results are not resorted because sorting a capped prefix would not make the selected subset deterministic. A LIMIT without ORDER BY can still select different subsets; the policy does not claim to solve that. Raw engine rows and a rows_reordered flag remain in the trace, outside the model's tool result.

The original `engine` policy remains the default. T02 is the fixed evaluation task. The prompt, answer schema, local model, seed, thinking setting, query budget, dataset, correctness rules, warm-cache procedure, A/B/C definitions and randomized schedule are unchanged relative to v2. The dataset stays shared; outputs have a distinct experiment directory. No changes to the previous scores are made.

The complete agent protocol is frozen before capability screen, B/C smoke, and the fixed 15 measured trials. Assistant evidence/interpretation reviews remain explicitly attributed. Three new tests verify unordered-result sorting and retention of raw rows, preservation of explicit ordering, and preservation of capped outputs. Together with the diagnostic and prior tests, 30 offline checks pass.

Use the regular CLI with `--plan config/execution_plans/e2e_taxi_q1_2024_v4_canonical_rows.json` for freeze, preflight, screen, review, smoke, release-smoke, measure and report. Do not change the prompts or source midway through the frozen run. Compare arms within the new run; old versus new wall times are not paired measurements.
