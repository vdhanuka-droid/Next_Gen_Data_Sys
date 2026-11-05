# Taxi SQL-agent experiment

This implementation follows [the detailed plan](../taxi_analytics_experiment_plan.md) and leaves prior experiments intact. It tests only known-independent tool execution (Opportunity A). No simulated tool delays, speculative calls or tool/model pipelining are used.

## Layout

- `pilot/sql_agent.py`: command-line entry point.
- `pilot/analytics/common.py`: paths, hashes, artifact writing, interval accounting.
- `data.py`: streamed downloads, database preparation, assertions and reference answers.
- `database.py`: read-only SQL validation, per-worker connections, cancellation and batch execution.
- `evaluation.py`: exact output-shape/group/integer checks and numerical tolerances.
- `agent.py`: existing Ollama client and A/B/C agent loop.
- `protocol.py`: frozen-source checks, environment capture and sleep prevention.
- `preflight.py`: real database integration and optional native-tool model probe.
- `replay.py`: identical-query execution, with explicit reference/captured provenance.
- `report.py`: warm-up exclusion, condition summaries and paired analysis.
- `config/analytics_sql/`: preprocessing and six evaluator-only reference queries.
- `config/analytics_tasks/`: exact prompts and output schemas.
- `config/execution_plans/e2e_taxi_q1_2024.json`: model, settings, randomized schedules and limits.

Run from the repository root. Use `.venv-analytics/bin/python`; dependencies are pinned in `requirements-analytics.txt`. Previous environments and experiment files are unchanged. Raw data, references and outputs are in the already ignored `external/analytics/taxi_q1_2024/`.

## Preparation and tests

```sh
uv venv --python 3.11 .venv-analytics
uv pip install --python .venv-analytics/bin/python -r requirements-analytics.txt
.venv-analytics/bin/python -m pilot.sql_agent prepare
.venv-analytics/bin/python -m pilot.sql_agent reference
.venv-analytics/bin/python -m unittest discover -s tests -p test_sql_agent.py -v
.venv-analytics/bin/python -m pilot.sql_agent preflight
.venv-analytics/bin/python -m pilot.sql_agent preflight --model-probe
```

Preparation is resumable when the complete manifest/database/source hashes agree. Existing partial builds or inconsistent manifests require investigation rather than automatic deletion. Preflight phases and trials refuse to overwrite earlier outputs. The local model server must be available at `127.0.0.1:11434`.

Live phases require the source/config files to be committed and unchanged. Obtain the user's permission before committing. Unrelated working-tree modifications do not prevent this experiment, but every input file used by the experiment must be tracked and clean.

```sh
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent screen
```

Screen runs exactly one T01/A attempt. A numerical pass is only an automatic check. Read its `messages.json`, `tools.json`, `requests.json` and final answer. A human must verify that tool evidence supports the required sections and that the interpretation is accurate. Do not label assistant or model judgments as human labels.

Record an actual human decision (substitute the real reviewer name and note):

```sh
.venv-analytics/bin/python -m pilot.sql_agent review \
 --trial external/analytics/taxi_q1_2024/runs_e2e/taxi_q1_2024_t01/screen/s1_A/trial.json \
 --reviewer 'REVIEWER_NAME' --note 'REVIEW_FINDINGS' \
 --evidence-ok yes --interpretation-ok yes
```

Use `no` for a failed dimension. If the capability screen fails, stop the agent comparison rather than rerunning until success.

After a successful reviewed screen:

```sh
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent smoke
```

Inspect both smoke trials. Semantic errors are preserved, not silently repaired; fix only harness bugs under a documented new protocol/commit. Before measured trials, record the human smoke decision:

```sh
.venv-analytics/bin/python -m pilot.sql_agent release-smoke \
 --reviewer 'REVIEWER_NAME' --note 'SMOKE_REVIEW_FINDINGS'
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent measure
```

The measured schedule includes three excluded warm-ups and five randomized A/B/C blocks (15 measured trials). Each trial uses a fresh read-only root connection, database warming, and the old FLUSH request before its timed interval. Tool results are returned in request order. Requests and tools are saved between turns; failures and invalid answers are preserved.

Review each measured trial using the same `review` command with its `trial.json`. An unreviewed trial has no successful-task status, even if its numbers match. Existing reviews refuse overwrite and are bound to the trial's SHA-256.

## Query replay and reporting

```sh
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent replay --source captured
```

The first invocation creates `replay_candidates.json` and refuses measurement until independence/requiredness have been reviewed. Select the first eligible candidate in execution order, not the largest speedup. Write `replay_selection.json` at the experiment root with:

```json
{
 "label_source":"human",
 "first_eligible_confirmed":true,
 "trial_id":"ACTUAL_TRIAL_ID",
 "response_index":0,
 "rationale":"Actual evidence for independent, required, launchable calls and exclusion of earlier candidates."
}
```

No candidate is selected automatically from SQL text alone. Repeat the replay command after the actual review. The exact statements in that response are executed unchanged, including duplicates, under sequential and concurrent execution. Ten paired blocks follow two warm-ups.

If the screen fails or no captured batch qualifies, use the predeclared fallback, explicitly labeled `HAND_VALIDATED_REFERENCE`:

```sh
.venv-analytics/bin/python -m pilot.sql_agent release-replay \
 --reviewer 'REVIEWER_NAME' --note 'ACTUAL_FALLBACK_REASON'
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent replay --source reference
```

Reference replay tests the feasible execution opportunity and does not establish that the model discovered it. Never present it as a successful agent task. Keep the fallback and captured replay in separate experiment versions if both are ever run: each output location is immutable.

```sh
.venv-analytics/bin/python -m pilot.sql_agent report
```

Reporting reads existing files only. It writes `external/analytics/taxi_q1_2024/report/summary.{json,md}`. It does not launch models, retry trials or invent missing reviews. Automatic numerical correctness, human-reviewed success and pending-review counts are separate. Failed trials stay in the timing denominator; successful-task comparisons require matched, reviewed successes. The full JSON preserves per-block differences as well as medians.

## Implementation details and limitations

The original plan's statement-type validation is strengthened with pinned `sqlglot==27.29.0`. The SQL is parsed but never rewritten. Exactly one DuckDB SELECT statement, known tables/CTEs, no qualified tables or external table functions, and an allowlist of analytical functions are permitted. DuckDB read-only mode and disabled external access add enforcement. This deliberately narrow SQL surface is documented to the agent; rejected calls are returned as errors rather than repaired behind its back.

A timer interrupts the executing cursor, then is joined before that cursor closes. The executor waits for all workers before returning or starting a new model request. The 100-row cap is explicit; truncated outputs are never represented as complete evidence. Unknown tools, bad arguments and SQL errors remain in the recorded conversation.

Floating-point comparisons use six-decimal output and a 1e-6 absolute tolerance. Integers must be JSON integers; NaN/infinity and duplicate final JSON keys are rejected. A fused query is valid. No correctness rule requires two calls.

The fixed two-thread engine budget is shared by simultaneous queries. Database warming is declared and excludes disk-cold claims. Ollama's prefix-conditioning request does not prove every internal cache was cleared. This machine and its Ollama patch version differ from the original AWS experiment; no direct cross-machine performance comparison is supported.

The SQL validator is a restricted experiment interface, not a general hostile-SQL security product. It may reject useful functions outside the declared allowlist; do not expand it in the middle of measured trials.

## Revised protocol (current work)

See [revised protocol](revised_protocol.md) for database-derived schema, clearer evidence/output instructions, valid DATE support, autonomous assistant verification, and source-snapshot freezing. Use the explicit `--plan config/execution_plans/e2e_taxi_q1_2024_v2.json` flag. Earlier human-only/Git-freeze instructions above describe the first implementation; v2 permits explicitly attributed assistant review and does not require a Git commit.
