# Revised taxi analytics protocol

This protocol uses a schema-informed prompt, explicit evidence verification and fixed A/B/C conditions. Exact runtime sources are saved in each experiment's protocol_snapshot/files, with hashes checked before live phases. The committed results include the source hashes, runtime environment, dataset manifest and trial evidence.

## Version 2: prompt/schema and interface corrections

Plan: config/execution_plans/e2e_taxi_q1_2024_v2.json.

Data are reused unchanged from external/analytics/taxi_q1_2024/taxi.duckdb. Outputs are stored under external/analytics/taxi_q1_2024_v2. No redownload, data replication or injected delay is used.

Changes from the first implementation:

1. Accept valid DuckDB DATE(timestamp) and its date-formatting AST representation; existing read-only/external-access restrictions remain.
2. Introspect actual table columns/types from the database, rather than relying only on a hand-maintained schema string.
3. Explicitly state that trips has no trip_id column and that COUNT(*) counts rows. Explain the pickup-zone relationship and authoritative zones.zone names.
4. Require every reported field to have tool evidence; ask the model to retrieve missing fields instead of inferring them. Encourage clear column meanings and a self-check of comparisons.
5. Show a concrete final-answer shape, not internal fields/kind/rows metadata. The shape examples contain placeholders, never reference answers.
6. Restrict interpretation to a short factual comparison; no causal claims or unsupported significance claims.
7. Record assistant verification with label_source=assistant_review, distinct from human labels. Do not require the user to review routine SQL/evidence.
8. Freeze exact source/configuration snapshots without requiring a Git commit. Later source changes cause a refusal to run that snapshot.

Unchanged: Qwen3-8B weights, thinking off, temperature 0, seed 300, context 24576, output budget 2048, database thread/memory budgets, A/B/C suffixes, query concurrency limit, references, numerical tolerances, fixed block schedules and no-retry rule. No reference SQL is exposed to the agent. Single fused SQL remains a valid solution.

All 22 offline checks passed before snapshot creation. New checks cover DATE/strftime acceptance, actual schema, prompt equality for B/C, absence of schema metadata in the answer example, explicitly attributed assistant reviews, and rejection of source changes after snapshotting. Real-data preflight and the native model probe passed.

## Capability screens and task scope

All three fixed tasks were screened once in version 2. T01 and T03 failed complete-answer checks; T02 passed with complete SQL evidence and a factual interpretation. The full A/B/C schedule is run only for T02. This is capability-conditioned task selection, not a representative success-rate estimate; the failed screens must be reported alongside results.

T02 asks the agent to report pickup-borough trip counts, mean distance and mean fare, plus quarter-wide credit/cash counts, shares and mean fares. It does not prescribe SQL, tool-call count or a batch. The baseline agent wrote two separate queries. The B/C smoke agents requested both queries in one response and produced verified complete answers.

## Version 3: separate thinking-mode development check

Plan: config/execution_plans/e2e_taxi_q1_2024_v3_thinking.json. Only think=false changes to think=true relative to version 2. A single T01/A screen was run after its own source snapshot and preflight. It recovered correct zone IDs/names but rounded numbers to two decimals rather than six, and claimed airport and Midtown distances were similar despite a large difference. It failed the unchanged criterion. It is not mixed into version-2 timing results and was not retried.

## Reproduce the current protocol

From the repository root, use the isolated Python environment and explicit plan flag:

```sh
.venv-analytics/bin/python -m unittest discover -s tests -p test_sql_agent.py -v
.venv-analytics/bin/python -m pilot.sql_agent freeze --plan config/execution_plans/e2e_taxi_q1_2024_v2.json
.venv-analytics/bin/python -m pilot.sql_agent preflight --model-probe --plan config/execution_plans/e2e_taxi_q1_2024_v2.json
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent screen --plan config/execution_plans/e2e_taxi_q1_2024_v2.json --task taxi_q1_2024_t02
```

These output directories already exist from the delivered execution. For a new reproduction, declare a fresh experiment_dir in a new plan before freezing; never overwrite trial evidence to obtain a preferable result. Review commands accept --label-source assistant_review --reviewer Codex for actual assistant verification. All reviews are bound to exact trial hashes. No review may invent success when the final answer or its evidence is wrong.

Three warm-ups are excluded from latency statistics. All 15 measured trials are retained, including incorrect answers. Correctness rates come first. Matched-success paired comparisons are reported separately from all-attempt medians. Any correctness degradation disqualifies an unconditional performance-win claim.
