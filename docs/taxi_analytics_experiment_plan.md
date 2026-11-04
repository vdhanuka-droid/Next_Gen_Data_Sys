# Taxi analytics agent: batching versus query concurrency

Status: IMPLEMENTATION PLAN; no taxi-agent experiment has been run. Prepared November 4, 2026 for the November 5 presentation. Existing AWS results and synthetic conflict-demo results are separate experiments and must never be reported as taxi results.

## 1. Team message

We propose testing a data-analysis agent on real NYC taxi data using DuckDB. We will keep Qwen3-8B and the existing A/B/C setup: one call at a time, batched calls executed sequentially, and batched calls executed concurrently. The agent will write its own SQL to answer fixed analytical questions; we will check the answers against reference SQL and measure correctness, total latency, model rounds, and actual query overlap. Replaying identical queries will distinguish execution savings from changes in the agent's plan. No artificial delays; a slowdown from database contention is also a valid result.

## 2. Objective and boundaries

Research question: Does encouraging an analytical agent to batch independent SQL calls reduce complete-task latency, and does executing those calls concurrently provide additional benefit when they share database resources?

This extends Opportunity A only. The database is static, all tools are read-only, no results are predicted, and model generation waits for the entire tool batch. No Opportunity B, background model generation, write-conflict scheduler, or artificial sleeps.

A successful result is not guaranteed. Small database queries may be negligible beside local model inference. DuckDB may already use its CPU budget efficiently, leaving nothing to gain from inter-query concurrency. Measure and report both possibilities.

The contribution is a focused agent-workload measurement, not a new parallel-query algorithm. The questions deliberately request multiple analytical outputs, but do not specify SQL, call counts, batching, or a call graph. This is more natural than naming two test tools, while remaining a designed evaluation rather than an unbiased sample of business tasks.

## 3. Minimum deliverable for tomorrow

1. Prepare the fixed dataset and verify all reference queries.
2. Run one ordinary-condition capability screen on task T01.
3. If it passes, run T01 under A/B/C: three warm-ups and five measured blocks = 18 trials, 15 measured.
4. Replay one predeclared captured batch sequentially/concurrently, if an eligible batch exists.
5. Present correctness and timing together, with one concrete tool trace.

T02/T03 and a database-thread sensitivity sweep are optional extensions, in that order. Do not sacrifice correctness verification to finish more runs. If T01 fails its capability screen, stop the primary agent comparison; tool-only reference-query replay remains a valid, explicitly narrower fallback. No repeated attempts until one succeeds.

## 4. Reuse the existing repository

Repository root on this machine:

```text
/Users/naveenk2k/Documents/UW-Madison/Fall 2026/CS 839 Next Generation Data Systems/Project/Next_Gen_Data_Sys
```

| Existing component | Reuse | Important adaptation |
|---|---|---|
| `pilot/e2e_agent.py:Ollama` | Exact HTTP client, native calls, raw response capture | Pass the same model/settings object; do not modify global tools or SUITE |
| `pilot/e2e_agent.py:FLUSH` | Same pretrial request | Treat as prefix-cache conditioning, not a verified complete cache flush |
| `pilot/exec_bench.py:plan_meta` | Committed-unchanged protocol check | Apply before smoke and measurement |
| `pilot/natural_task.py:union_s` | Union of tool intervals | Prefer a small local copy if importing unrelated natural-task modules becomes awkward |
| Existing trial loop | `messages`, `requests`, tool-call order, token/timing fields | New SQL tool and exact numerical evaluator |
| Existing A/B/C conditions | Preserve condition tags and prompt wording | C has concurrency limit 2 |
| Existing warm-up/block analysis | Same paired statistics | Add correctness and identical-query replay |

Do not reuse `check_answer` from e2e_agent.py: testing that a number appears in text is insufficient for analytical correctness. Do not change the old AWS protocols, reports, or results.

New files to implement (these do NOT exist merely because this document describes them):

```text
config/execution_plans/e2e_taxi_q1_2024.json
config/analytics_tasks/taxi_q1_2024.json
config/analytics_sql/build.sql
config/analytics_sql/reference_t01_weekday.sql
config/analytics_sql/reference_t01_zones.sql
config/analytics_sql/reference_t02_borough.sql
config/analytics_sql/reference_t02_payment.sql
config/analytics_sql/reference_t03_peak.sql
config/analytics_sql/reference_t03_zones.sql
pilot/sql_agent.py                 # prepare, reference, screen, smoke, measure, replay, report
tests/test_sql_agent.py            # standard-library unittest
```

Raw data and trials go under the already ignored `external/` directory:

```text
external/analytics/taxi_q1_2024/raw/
external/analytics/taxi_q1_2024/taxi.duckdb
external/analytics/taxi_q1_2024/data_manifest.json
external/analytics/taxi_q1_2024/reference/  # evaluator only; never provided to model
external/analytics/taxi_q1_2024/runs_e2e/<run_id>/<task_id>/
external/analytics/taxi_q1_2024/replay/<run_id>/
reports/analytics/taxi_q1_2024/<run_id>/
```

Commit code, plan, task prompts, SQL, dependency versions and a concise final report. Large source data and raw model histories stay local; preserve them for reproduction. Reference answers may be committed after measurement, but are never exposed to the agent.

## 5. Dataset: exact files, no selection by speedup

Use official NYC TLC **yellow taxi trips for January, February and March 2024**. Use Q1 2024 rather than 2025 to avoid the new 2025 congestion-fee column. No green taxi, Uber/Lyft, synthetic replication, or random sampling.

Download these four files once before running the model:

```text
https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-01.parquet
https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-02.parquet
https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-03.parquet
https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv
```

Source: [NYC TLC Trip Record Data](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page). TLC warns that the supplied records are not guaranteed accurate. Our results describe a stated filtered subset, not all actual NYC taxi activity.

Record each URL, download UTC time, byte count and SHA-256. Do not invent row counts or checksums: compute them from the actual downloads. Never silently overwrite an existing download with changed bytes. Record failed downloads; resume setup only, not model trials.

### Environment

Keep the old tau2 environment untouched. Use an isolated Python 3.11 environment and DuckDB 1.4.1, a fixed reproducibility choice rather than a claim about the latest release:

```sh
cd '/Users/naveenk2k/Documents/UW-Madison/Fall 2026/CS 839 Next Generation Data Systems/Project/Next_Gen_Data_Sys'
uv venv --python 3.11 .venv-analytics
uv pip install --python .venv-analytics/bin/python 'duckdb==1.4.1'
uv pip freeze --python .venv-analytics/bin/python
```

Use standard-library unittest, concurrent.futures, urllib, json, hashlib and statistics. No pandas, pyarrow, framework, hosted model, simulated user, or LLM judge is required.

Record Python, DuckDB, Ollama, OS/architecture, machine RAM/cores, git commit and actual model digest. If the pinned DuckDB build cannot be installed, fix and document the environment before the first trial; do not silently substitute a version.

### One-time download procedure

Implement in `sql_agent prepare` using urllib.request, streamed to a `.part` file, then rename only when complete. Do not load whole files into Python memory. Hash incrementally. Reject HTTP errors and validate that DuckDB can read the Parquet footers. Setup runs outside timed trials; runtime tools never fetch remote data.

### Fixed preprocessing (build.sql)

Execute against a new file-backed database during preparation only. Paths below are repository-relative and executed from the repository root. Build once, close the writable connection, then open only read-only connections during trials.

```sql
SET threads = 2;
SET memory_limit = '2GiB';

CREATE TABLE zones AS
SELECT CAST(LocationID AS INTEGER) AS location_id,
       CAST(Borough AS VARCHAR) AS borough,
       CAST(Zone AS VARCHAR) AS zone
FROM read_csv_auto('external/analytics/taxi_q1_2024/raw/taxi_zone_lookup.csv');

CREATE TABLE trips AS
SELECT
    CAST(tpep_pickup_datetime AS TIMESTAMP) AS pickup_time,
    CAST(tpep_dropoff_datetime AS TIMESTAMP) AS dropoff_time,
    CAST(PULocationID AS INTEGER) AS pickup_zone_id,
    CAST(DOLocationID AS INTEGER) AS dropoff_zone_id,
    CAST(trip_distance AS DOUBLE) AS distance_miles,
    CAST(fare_amount AS DOUBLE) AS fare_amount,
    CAST(total_amount AS DOUBLE) AS total_amount,
    CAST(payment_type AS INTEGER) AS payment_type
FROM read_parquet([
 'external/analytics/taxi_q1_2024/raw/yellow_tripdata_2024-01.parquet',
 'external/analytics/taxi_q1_2024/raw/yellow_tripdata_2024-02.parquet',
 'external/analytics/taxi_q1_2024/raw/yellow_tripdata_2024-03.parquet'
], union_by_name = true)
WHERE tpep_pickup_datetime >= TIMESTAMP '2024-01-01'
  AND tpep_pickup_datetime <  TIMESTAMP '2024-04-01'
  AND tpep_dropoff_datetime > tpep_pickup_datetime
  AND date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) <= 14400
  AND trip_distance > 0 AND trip_distance <= 100
  AND fare_amount > 0 AND fare_amount <= 500
  AND total_amount > 0 AND total_amount <= 1000
  AND payment_type IN (1, 2)
  AND PULocationID BETWEEN 1 AND 263
  AND DOLocationID BETWEEN 1 AND 263;

CREATE TABLE calendar AS
SELECT CAST(d AS DATE) AS trip_date,
       CASE WHEN isodow(d) IN (6, 7) THEN 'weekend' ELSE 'weekday' END AS day_type
FROM generate_series(DATE '2024-01-01', DATE '2024-03-31', INTERVAL 1 DAY) AS g(d);
CHECKPOINT;
```

These thresholds are fixed data-cleaning choices, not a validated anomaly classifier. Credit card (1) and cash (2) only. Weekends are Saturday/Sunday; holidays remain weekdays. Fares are recorded base `fare_amount`, not total charges, profit or driver earnings. No tip comparison: cash tips are not comparably recorded.

Preparation assertions: zones has no duplicate location IDs and contains every ID from 1 through 263 (the official lookup can also contain IDs 264/265 for unknown/outside-NYC locations; record them rather than asserting exactly 263 lookup rows); calendar has 91 rows, 65 weekday and 26 weekend dates; trips is nonempty; every pickup ID joins zones; required fields exist. Save raw rows per file, filtered rows, date bounds, database size and its hash after closing the writer. Stop on assertion failure. No experimental tables contain reference answers.

## 6. Model, prompts and tags

Use exactly the earlier controlled-experiment profile:

```json
{
  "model": "qwen3:8b",
  "settings": {
    "think": false,
    "keep_alive": "30m",
    "options": {
      "temperature": 0.0,
      "seed": 300,
      "num_ctx": 24576,
      "num_predict": 2048
    }
  }
}
```

Use the actual installed Ollama version and full digest; the old protocol records a digest prefix `500a1f067a9f`, which must be verified rather than assumed. Same options in every arm. Do not enable thinking or switch models after seeing an outcome without creating a separate development protocol.

### Condition table

| condition | prompt suffix | executor | limit |
|---|---|---|---:|
| A | `Make only one tool call at a time.` | sequential | 1 |
| B | existing batching sentence below | sequential | 1 |
| C | identical to B | concurrent | 2 |

Exact B/C suffix from the existing AWS experiment:

```text
When you need several tool calls whose inputs do not depend on each other's results, request them together in a single response.
```

Exact base prompt (append schema and task-specific output specification identically in all arms):

```text
You are a data-analysis assistant working with a read-only DuckDB database of NYC yellow taxi trips for January through March 2024. Use the provided run_sql tool to obtain evidence; never guess query results. The trips table is already filtered to the stated valid-trip population. Do not apply additional filters unless the user asks for them. You may request several tool calls in one response; results are returned together after all calls in that response finish, so no call in a response may depend on another call's result. Write SQL yourself using only the provided tables. You may combine calculations in one SQL query when useful. After completing the analysis, return one JSON object matching the task's output specification, without Markdown fences. Round reported averages and percentages to six decimal places. Include a short interpretation supported by the returned numbers; describe associations, not causal explanations.
```

Include all three table schemas and the filtering definitions from section 5. This reduces schema-discovery failures. Disclose this as a schema-informed analysis task; do not claim discovery of an unknown database. No reference SQL, answer values or proposed launch groups enter the model prompt.

Reuse native tool-call/message conventions, not textual XML or invented action markup:

```json
{"type":"function","function":{
 "name":"run_sql",
 "description":"Execute one read-only SQL SELECT or WITH query over trips, zones and calendar. Returns column names and up to 100 rows. No writes or external files are allowed.",
 "parameters":{"type":"object","properties":{"sql":{"type":"string"}},"required":["sql"]}
}}
```

Results: `role=tool`, `tool_name=run_sql`, JSON content, returned in request order. Preserve raw call IDs in logs. If adapting to a client requiring tool_call_id, include the matching ID; keep the Ollama representation compatible with the existing tested client.

Tool result fields: `columns`, `rows`, `row_count`, `truncated`, `error`. Do not add reference answers. If >100 rows, return the first 100, `truncated=true`, and total fetched count or `row_count=null` if not fully fetched. A truncated result cannot serve as complete evidence without a further aggregation. No automatic model-output repair, forced batching, query splitting, semantic SQL rewriting or retries. Preserve duplicate and erroneous calls.

## 7. Exact analytical tasks

Task IDs: `taxi_q1_2024_t01`, `_t02`, `_t03`. T01 is the primary task; T02/T03 are fixed optional extensions. The following user text and output keys are part of the protocol. Schemas/definitions come from the common prompt. The reference SQL below is evaluator-only; alternative correct SQL is allowed.

### T01: weekday/weekend demand and busiest pickup zones

User message:

> For the filtered Q1 2024 yellow-taxi trips, compare weekday and weekend demand. For each day type report trip count, average trips per calendar day, average distance in miles, and average base fare. Also identify the five busiest pickup zones across the whole quarter, with location ID, zone name, trip count, average distance and average base fare. Rank zones by trip count descending, breaking ties by location ID ascending. Summarize what the numbers show. Do not interpret raw weekday/weekend totals as daily demand.

Final JSON: `day_type_stats` (rows with `day_type,trips,avg_daily_trips,avg_distance,avg_fare`); `top_pickup_zones` (rows with `location_id,zone,trips,avg_distance,avg_fare`); `interpretation` (string).

Reference T01a:

```sql
WITH counts AS (
 SELECT CASE WHEN isodow(pickup_time) IN (6,7) THEN 'weekend' ELSE 'weekday' END AS day_type,
        count(*) AS trips, avg(distance_miles) AS avg_distance, avg(fare_amount) AS avg_fare
 FROM trips GROUP BY 1
), days AS (
 SELECT day_type, count(*) AS n_days FROM calendar GROUP BY 1
)
SELECT c.day_type, c.trips,
       round(c.trips * 1.0 / d.n_days, 6) AS avg_daily_trips,
       round(c.avg_distance, 6) AS avg_distance,
       round(c.avg_fare, 6) AS avg_fare
FROM counts c JOIN days d USING (day_type)
ORDER BY c.day_type;
```

Reference T01b:

```sql
SELECT z.location_id, z.zone, count(*) AS trips,
       round(avg(t.distance_miles), 6) AS avg_distance,
       round(avg(t.fare_amount), 6) AS avg_fare
FROM trips t JOIN zones z ON t.pickup_zone_id = z.location_id
GROUP BY z.location_id, z.zone
ORDER BY trips DESC, z.location_id ASC LIMIT 5;
```

These two reference computations are independent, but a model can validly combine them. Do not require exactly two calls or penalize a one-query solution.

### T02: geographic composition and payment mix

User message:

> For the filtered Q1 2024 trips, report trip count, average distance and average base fare for each pickup borough, including every borough represented in the filtered trips; do not drop a represented category just because it is named Unknown. Separately report trip count, percentage of all filtered trips, and average base fare for credit-card versus cash payments across the full quarter. Summarize the differences without making causal claims.

Final JSON: `borough_stats` (rows `borough,trips,avg_distance,avg_fare`); `payment_stats` (rows `payment_type,trips,pct_trips,avg_fare`); `interpretation`.

Reference T02a:

```sql
SELECT z.borough, count(*) AS trips,
       round(avg(t.distance_miles), 6) AS avg_distance,
       round(avg(t.fare_amount), 6) AS avg_fare
FROM trips t JOIN zones z ON t.pickup_zone_id = z.location_id
GROUP BY z.borough ORDER BY z.borough;
```

Reference T02b:

```sql
SELECT payment_type, count(*) AS trips,
       round(100.0 * count(*) / sum(count(*)) OVER (), 6) AS pct_trips,
       round(avg(fare_amount), 6) AS avg_fare
FROM trips GROUP BY payment_type ORDER BY payment_type;
```

### T03: result-dependent drill-down

User message:

> Find the pickup hour of day with the most filtered Q1 2024 trips, pooling all dates. Break ties by the smaller hour (0–23). Report that hour and its trip count. For that hour only, identify the five busiest pickup zones, with location ID, zone name, trip count and average base fare; break zone ties by location ID. Briefly summarize the result.

Final JSON: `peak_hour` (object `hour,trips`); `top_zones_at_peak` (rows `location_id,zone,trips,avg_fare`); `interpretation`.

Reference T03a:

```sql
SELECT CAST(hour(pickup_time) AS INTEGER) AS hour, count(*) AS trips
FROM trips GROUP BY 1 ORDER BY trips DESC, hour ASC LIMIT 1;
```

Reference T03b (self-contained evaluator SQL):

```sql
WITH peak AS (
 SELECT CAST(hour(pickup_time) AS INTEGER) AS pickup_hour, count(*) AS trips
 FROM trips GROUP BY 1 ORDER BY trips DESC, pickup_hour ASC LIMIT 1
)
SELECT z.location_id, z.zone, count(*) AS trips,
       round(avg(t.fare_amount), 6) AS avg_fare
FROM trips t JOIN zones z ON t.pickup_zone_id = z.location_id
WHERE hour(t.pickup_time) = (SELECT pickup_hour FROM peak)
GROUP BY z.location_id, z.zone
ORDER BY trips DESC, z.location_id ASC LIMIT 5;
```

T03 has a semantic drill-down dependency. A model may implement it in separate dependent calls, or use a CTE/subquery to resolve the dependency within SQL. Both are valid. Do not label all T03 calls sequential by definition, and do not penalize SQL fusion. It is a dependency-sensitive comparison, not a guaranteed zero-parallelism control.

## 8. Query execution: avoid accidentally serializing the concurrent arm

Primary database configuration: `threads=2`, `memory_limit=2GiB`, concurrency limit 2. These are experiment settings, not production recommendations. The engine thread budget is shared; do not describe two concurrent queries as each receiving two dedicated cores.

Open a root read-only connection once per trial; each executing worker creates and closes its own `root.cursor()` connection. Never execute simultaneous calls on the same connection. All sessions must share the same database instance/settings. The DuckDB documentation demonstrates thread-local cursor connections; verify this behavior on the pinned release.

```python
root = duckdb.connect(str(db_path), read_only=True, config={
    "threads": "2", "memory_limit": "2GiB",
    "enable_external_access": "false"
})
# Within each worker, after any queue wait:
con = root.cursor()
try:
    result = con.execute(sql)
    columns = [d[0] for d in result.description]
    rows = result.fetchmany(101)
finally:
    con.close()
```

Validate exactly one SELECT/WITH statement using DuckDB's statement parser, not `startswith('SELECT')`. Reject non-SELECT types, multiple statements, DDL/DML/PRAGMA/SET/ATTACH/COPY/INSTALL/LOAD and external file/URL scans. Read-only mode plus disabled external access is a backstop, not a general SQL sandbox. Verify normal SELECT/CTEs work while CREATE, file reads, extension loading and multi-statement requests fail. The SQL tool must not expose the filesystem, Python execution, reference answers, or configurable database settings. On any guard ambiguity, restrict the SQL surface before measurement; document the exact validator.

Limits: 20 model requests per trial; 600 s HTTP timeout (same client); 60 s per SQL call; context stop at 24576−64 tokens; output cap 100 rows. A query timeout must interrupt the query using its own cursor connection and join the worker before closing the trial. A future timeout alone does not cancel DuckDB computation. Return an error to the model, log it, and permit correction within the existing request budget. Never launch a new trial while timed-out work is still running.

A/B: execute every requested SQL call sequentially in issue order. C: ThreadPoolExecutor(max_workers=2), all calls in the same model response submitted together, results returned in issue order after the batch completes. Calls in later model responses never start early. If A emits multiple calls anyway, preserve and execute all of them sequentially; flag the instruction violation rather than deleting or splitting them.

Warm the database identically before EVERY trial, outside timing: execute all six reference queries (T01a/b, T02a/b, T03a/b) once on the shared root instance and discard results. Never add these warm-up rows to model history. This is a declared warm-cache workload; do not claim cold I/O behavior. Start with Q1 regardless of query duration. Do not enlarge data or disable caches after observing a weak result.

Send the existing FLUSH request before each trial, then record request-level Ollama load/prompt/eval timings. It changes prefix-cache state but is not proof that all model caches are cleared. Do not unload the model between arms or include the FLUSH request in total task time. Keep model and DB loaded and avoid concurrent unrelated experiments.

## 9. Capability screen, smoke gate and measurement schedule

Freeze plan, prompts, reference SQL and implementation in git before screen. Reuse plan_meta to require committed, unchanged protocol. Code fixes discovered during smoke get a new commit and a documented reason; preserve old attempts. No unrecorded retries.

### Stage 0: preflight

- Dataset assertions and reference outputs pass; save evaluator JSON and sorted-row hashes.
- One single-tool-call probe and continuation round work through the exact Ollama client.
- Schema-only SELECT and CTE work; no mutation/external reads; SQL timeout actually interrupts.
- A known two-query response overlaps in C and not in B. This is a scripted harness check, not agent data. Measure intervals; do not insert sleeps to make it pass.
- For numerical comparisons, verify the same query yields equivalent rows serially and concurrently.

### Stage 1: screen

Run exactly one A attempt for T01, not measured. It must terminate with a complete, correct final JSON answer and tool evidence. If it fails: preserve failure, do not run five blocks hoping it improves. Either stop with an executor-replay fallback, or explicitly declare a new model/prompt development experiment. Never mix a stronger model into old blocks.

If successful, run one B and one C smoke attempt for T01. If these fail semantically, preserve/report them; capability success is not a license to exclude a bad condition. Resolve only implementation defects before measurement. If there is no batching, do not keep changing hints until it batches; zero batching is a result. For tomorrow the full comparison may still be run after a successful A and technically functional B/C, with failures retained.

T02/T03, if attempted, each receive their own one-A capability screen. Report the screened task set and any exclusion. Success-conditioned task selection is a feasibility restriction, not a representative success-rate estimate.

### Stage 2: measured agent runs

T01: warm-ups A,B,C (excluded), then five blocks. Predeclare the block orders generated by:

```python
rng = random.Random(20261105)
blocks = []
for _ in range(5):
    order = ["A", "B", "C"]
    rng.shuffle(order)
    blocks.append(order)
```

Save the resulting array in the plan before launching. Trial IDs: `w1_A`, `w2_B`, `w3_C`, then `b1_A`, `b1_B`, etc. File/directory order follows the actual randomized execution order. One task at a time, one trial at a time; only its SQL calls overlap. Run under `caffeinate -i`, reuse the existing checked assertion where available.

For optional tasks, generate per-task blocks with seeds 20261106 (T02), 20261107 (T03), before those screens. Three full tasks produce 45 measured trials + 9 warm-ups, plus separately counted screen/smoke attempts. Screen/smoke/warm-up latency never enters measured tables.

No p95 or statistical-significance claims from five blocks. Repeats at temperature 0 primarily characterize timing variability; they are not five independent reasoning samples. Report distinct trajectories.

## 10. Correctness: evaluate the answer, not a keyword

Generate all reference JSON from the frozen SQL before model runs. Do not hard-code expected taxi statistics from memory.

1. Parse final text as exactly one JSON object. Reject malformed/truncated output; no automatic repair. Extra explanatory text outside JSON fails the structured-output check.
2. Require every specified section, every row and every required numeric field; compare to the task's reference rows. Strings must match after stripping surrounding whitespace only. IDs, trip counts, hour and array lengths must match exactly.
3. Numeric averages/percentages: compare with absolute tolerance 1e-6 after rounding both sides to six decimals. Do not compare raw floating-point hashes. Keep the unrounded reference and raw tool output for investigation.
4. Row order is irrelevant for day types, borough and payment groups (canonicalize by group key); the zone top-five order must follow the specified ranking and tie-break. Reject duplicate/missing groups.
5. Require at least one successful relevant SQL call. Manually verify the full tool trace supports each final section; unknown or unsupported results fail `evidence_ok`. A different correct query or single fused query is valid.
6. Review `interpretation` for numeric contradictions and unsupported causal claims. Keep `numeric_correct`, `evidence_ok`, `interpretation_ok` and final `success` separate. A failed interpretation does not erase a correct numerical result.
7. `success = complete final answer AND numeric_correct AND evidence_ok AND interpretation_ok AND terminated within limits`. All measured failures remain in the denominator and timing table.

Review each trial on its own before calculating condition comparisons. Human reviewers may see raw evidence but should not see per-condition timing summaries before judging correctness. No local-model self-grading or LLM judge required.

## 11. Logging: preserve familiar fields and add SQL details

Per trial save `trial.json`, `messages.json`, `requests.json`, `tools.json`; append a slim record to `trials.jsonl`, including failures. Preserve full raw Ollama responses as the existing runner does. Use these top-level fields:

```text
trial_id, task_id, condition, executor, measured, phase, status
plan_sha256, git_commit, dataset_sha256, model_digest, db_threads, memory_limit
system_prompt, final_answer, n_model_requests, gen_tokens, prompt_tokens
model_wall_s, model_breakdown_s, tool_calls_per_response
batched_both_in_one_response, n_multi_call_responses
n_tool_calls, duplicate_tool_calls, failed_tool_calls
both_sections_answered, numeric_correct, evidence_ok, interpretation_ok, success
accuracy_auto, success_auto, success_reviewed
total_latency_s, tools, tool_wall_s_sum, tool_wall_union_s, tool_overlap_s
```

Keep old fields where useful but document changed semantics: `batched_both_in_one_response` means at least two successful run_sql calls in one response, not proof of complete task coverage; `success_auto` only covers the automated structural/numeric checks. `success_reviewed` is the final criterion. Do not use `both_suites_ran` for analytics.

Per call: call_id, response_index, SQL verbatim and hash, query tag `q001` etc., submission/worker-start/end times, queue wait, columns, all capped rows, error/timeout, and canonical result representation. Keep model-provided arguments unmodified.

Per model request reuse `wall_s`, `total_s`, `load_s`, `prompt_tokens`, `prompt_eval_s`, `gen_tokens`, `eval_s`, `done_reason`, `n_tool_calls`, `raw`.

### Timing definitions

- `total_latency_s`: first timed model request start through final answer or terminal failure; includes queries, serialization, and harness overhead; excludes setup, DB warming, FLUSH, offline evaluation and report writing.
- `model_wall_s`: sum of actual HTTP request durations.
- Tool start: worker entry before opening its cursor; end: after fetching and serializing bounded results and closing cursor. Queue wait recorded separately. Also record database execute/fetch time separately where feasible.
- `tool_wall_s_sum`: sum of all tool durations.
- `tool_wall_union_s`: duration of the union of tool intervals, not first-start to last-end across the whole conversation.
- `tool_overlap_s = tool_wall_s_sum - tool_wall_union_s`. This is hidden tool-seconds, not causal task-time saving. With limit 2 it equals total overlap duration.
- Residual overhead: total − model wall − tool union; investigate unexpected negative values.
- Use perf_counter or perf_counter_ns; wall-clock timestamps only identify runs. Check sleep prevention. Record DB file unchanged by size/hash before and after the entire run, outside timing.

Exact duplicate SQL text/hashes are a lower bound on repeated work, not proof of waste; correction/verification may be justified. Record used/unused/unclear per batched call in a small manual review CSV. Do not call different SQL independent merely because its text differs.

## 12. Identical-query replay: isolate executor effects

Natural B and C trajectories may differ because concurrency changes tool duration values or model behavior. Therefore C−B is the executor-arm effect including downstream behavioral differences, not necessarily a pure scheduling effect.

Predeclare selection: choose the FIRST measured B trial of T01 that is numerically correct and has a response containing at least two successful independent SQL calls contributing to distinct required outputs. Verify independence manually from the prefix and SQL. No selection by duration or speedup. If none qualifies, record `NO_ELIGIBLE_BATCH`; do not invent an agent batch.

Replay that one response's exact SQL statements with the same dataset, DB settings, output handling and two executors. No model calls. Preserve all statements and duplicates in the chosen response; no cherry-picked subset. One warm-up per executor, then 10 randomized paired blocks using seed 20261108. Same pretrial warm-cache procedure, 22 trials total, 20 measured. Query outputs must match the captured results within the same tolerance. No delays or altered SQL. Report total batch span and query durations, serial versus concurrent, with paired savings.

Fallback if there is no eligible batch or the model screen fails: replay reference T01a/T01b as a **HAND-VALIDATED REFERENCE SCHEDULE**, clearly separate from captured-agent replay. It measures a feasible execution opportunity, not whether the model found it.

Optional resource sweep: repeat the same captured/reference batch with engine `threads=1` and then `threads=4`, each in its own frozen subprotocol, keeping concurrency limit 2 and memory 2GiB. Primary uses 2 threads. Include all sweep settings even if some slow down. Do not give each arm a different thread budget.

## 13. Analysis and presentation

For every task, show all five measured latencies, success counts, condition medians, request counts, token counts, SQL calls, and overlap. Keep failures visible.

For each block b:

```text
batching_diff_b = T_B,b − T_A,b
executor_diff_b = T_C,b − T_B,b
combined_diff_b = T_C,b − T_A,b
reduction_b(X→Y) = 100 × (T_X,b − T_Y,b) / T_X,b
```

Report the median of within-block differences and reductions separately from differences between condition medians. Negative treatment-minus-baseline means faster; positive reduction means faster. No cost-in-dollars claim for local inference. Tokens and request counts are compute proxies, not money or energy measurements.

Show both all-attempt timing summaries and a clearly identified matched-success summary when both compared arms in a block succeed. State the number of matched-success blocks. Never quietly discard a failure. If there are no matched successful blocks, no successful-task speedup claim.

Tables:

| Task | Arm | Correct / 5 | Median total s | Median requests | Median SQL calls | Median overlap s |
|---|---|---:|---:|---:|---:|---:|
| T01 | A | measured | measured | measured | measured | measured |
| T01 | B | measured | measured | measured | measured | measured |
| T01 | C | measured | measured | measured | measured | measured |

| Task | Contrast | Paired median difference s | Paired median reduction % | Faster blocks | Matched-success blocks |
|---|---|---:|---:|---:|---:|
| T01 | B−A | measured | measured | measured | measured |
| T01 | C−B | measured | measured | measured | measured |

Present one actual call timeline and its final checked answer. A chart is optional; a table is sufficient for tomorrow. Do not display anticipated or illustrative numbers as results.

Interpretation rules:

- B saves time but C adds nothing: batching/model-round reduction helped; concurrent DB execution did not.
- C improves query span but total task time barely changes: inference dominates; quantify both.
- C slows queries: shared resources or already-effective internal parallelism may explain it; verify using the fixed-query replay rather than asserting causation.
- C never overlaps: inspect worker connections and submissions; a multi-call response alone is not execution overlap.
- Agent uses one fused SQL query: valid planning; no cross-call opportunity for that response.
- No batching despite successful answers: a negative elicitation finding for this model/prompt.
- Failed answers: report model capability/output failures, not performance wins.

Claim template, only after measurements: “On [task] using local Qwen3-8B and Q1 2024 TLC data, [arm] completed [x/5] correctly. Relative to [baseline], paired median task latency changed by [seconds, percent]. Identical-query replay [did/did not] show an execution benefit. This is a small, schema-informed analytical workload study.”

## 14. Implementation checklist and command contract

The following CLI is a **proposed interface to implement**, not an assertion that commands already work:

```sh
.venv-analytics/bin/python -m pilot.sql_agent prepare --plan config/execution_plans/e2e_taxi_q1_2024.json
.venv-analytics/bin/python -m pilot.sql_agent reference --plan config/execution_plans/e2e_taxi_q1_2024.json
.venv-analytics/bin/python -m unittest discover -s tests -p test_sql_agent.py -v
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent screen --plan config/execution_plans/e2e_taxi_q1_2024.json --task taxi_q1_2024_t01
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent smoke --plan config/execution_plans/e2e_taxi_q1_2024.json --task taxi_q1_2024_t01
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent measure --plan config/execution_plans/e2e_taxi_q1_2024.json --task taxi_q1_2024_t01
caffeinate -i .venv-analytics/bin/python -m pilot.sql_agent replay --plan config/execution_plans/e2e_taxi_q1_2024.json --task taxi_q1_2024_t01
.venv-analytics/bin/python -m pilot.sql_agent report --plan config/execution_plans/e2e_taxi_q1_2024.json
```

Every phase creates a fresh run directory; refuses overwrite; stores plan/hash/commit and phase; failures are append-only. Screen/smoke cannot automatically launch measure. Report never launches model calls. Replay must record whether selection is CAPTURED_AGENT_BATCH or HAND_VALIDATED_REFERENCE.

Minimal plan fields:

```json
{
 "name":"e2e_taxi_q1_2024_agent_batching",
 "status":"PLAN_NOT_RUN",
 "experiment_dir":"external/analytics/taxi_q1_2024",
 "dataset_id":"nyc_tlc_yellow_q1_2024_filtered_v1",
 "model":{"model":"qwen3:8b","settings":{"think":false,"keep_alive":"30m","options":{"temperature":0.0,"seed":300,"num_ctx":24576,"num_predict":2048}}},
 "database":{"threads":2,"memory_limit":"2GiB","read_only":true,"concurrency_limit":2},
 "conditions":{"A":{"executor":"sequential","prompt":"single_call"},"B":{"executor":"sequential","prompt":"batching"},"C":{"executor":"concurrent","prompt":"batching"}},
 "limits":{"max_model_requests_per_trial":20,"model_request_timeout_s":600,"tool_timeout_s":60,"max_result_rows":100},
 "tasks":{"primary":["taxi_q1_2024_t01"],"optional":["taxi_q1_2024_t02","taxi_q1_2024_t03"]},
 "schedule":{"warmups":["A","B","C"],"blocks":5,"seed":20261105},
 "retries":0
}
```

Expand this skeleton with the exact prompts, task/SQL hashes, generated block arrays, actual software versions, dataset manifest hash and replay selection rule before freezing. Record runtime facts in a separate environment manifest rather than editing the frozen plan during measurement.

Tests needed before model calls:

- Tiny handcrafted fixture covering weekday/weekend normalization, count ties, borough/payment groups, peak-hour tie break, and all six reference SQL queries. Verify expected answers by hand.
- Validator accepts SELECT and CTE, rejects multi-statement/write/external-access requests.
- Per-worker connections and request-order tool results; serial arm has no overlapping execution.
- Timeout interrupts and drains work; output caps flagged; query errors preserved.
- Exact integer/group matching, numeric tolerances, duplicate/missing groups, malformed final JSON fail appropriately.
- Paired stats exclude warm-ups and retain failures. Same-query replay labels provenance correctly.

## 15. Time budget and stopping rules

Suggested working budget, not a runtime guarantee:

| Phase | Budget | Stop/decision |
|---|---:|---|
| Minimal harness + download/build | 2–3 hours | Verify DB/reference before model |
| Tests + integration + T01 screen | 45–60 min | Stop primary agent study if A fails |
| T01 smoke + 18 scheduled trials | Allow 1–3 hours | Actual local inference may take longer |
| Replay + report + presentation table | 45–60 min | Deliver verified narrow result |

For tomorrow, prioritize one complete, verifiable task over three unfinished tasks. Do not add a hosted model, real-time APIs, huge dataset, tool planner framework or speculative scheduling tonight. If SQL is too fast to matter, present that result and its latency breakdown rather than adding sleeps. Full-year 2024 is a later separately declared size-sensitivity study, not an outcome-dependent replacement for Q1.

## 16. Familiar annotation tags and status names

Keep condition IDs `A`, `B`, `C`, workload `analytics`, tool `run_sql`, and native message roles `system`, `user`, `assistant`, `tool`. Do not introduce textual `<tool_call>` markup: the existing local integration explicitly treats markup in free text as a failure to make a structured call.

For manual batch review, reuse the public-audit classification vocabulary: `OPPORTUNITY_A`, `OPPORTUNITY_B`, `NOT_OPPORTUNITY`, `UNCERTAIN`; `label_source=human`, `uncertainty=LOW|MEDIUM|HIGH`, and `Y|N|UNCERTAIN` for evidence fields. Use `OPPORTUNITY_A` only when calls are necessary, launchable and independent at the actual launch point. Read-only SQL is not sufficient proof that a second call was necessary. `OPPORTUNITY_B` is only a descriptive flag for a conditional call found in a trace, not authorization to add speculation to this experiment.

Review CSV columns: `task_id,trial_id,response_index,call_a_id,call_b_id,launch_event_assessed,args_prereqs_available_at_launch,information_dependency,conditional_necessity,state_dependency,calls_required,duplicate_or_erroneous,classification,uncertainty,label_source,rationale`. Do not write these rows into the older coding/research annotation sheets. This is a new workload with separate evidence.

Terminal `status` values: `final_text`, `max_model_requests`, `context_limit`, `model_timeout`, `exception`. Per-tool status `ok`, `sql_error`, `timeout`, `rejected_sql`. A query error can be corrected in a later model turn; it does not automatically end the task. Record `phase=screen|smoke|warmup|measure|replay`, with `measured=true` only for the planned measured blocks. Reuse existing raw labels where possible and document any mapping rather than relabeling old records.

## 17. Validation completed for this plan

The plan's six reference SQL statements were executed using DuckDB 1.4.1 on a four-row handcrafted fixture. The fixture had equal pickup-hour counts to exercise the smaller-hour tie break, two zones, two boroughs, credit/cash payments and weekday/weekend dates. All results matched hand-calculated expectations. The same six queries returned matching outputs through separate worker cursors using two workers. The read-only connection with `threads=2`, `memory_limit=2GiB` and disabled external access opened successfully; CREATE TABLE was rejected. The calendar contained 91 dates.

This validates reference-query syntax and those basic connection behaviors only. It does not validate the full download/build pipeline, SQL security validator, actual cancellation mechanism, Ollama integration, or the real dataset's expected values. Those are explicit preflight requirements, not completed work. No taxi dataset was downloaded and no agent trial was run while preparing this document.

## 18. Sources and related-work positioning

- [NYC TLC source and download index](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page): authoritative files, field families and data-quality caveat.
- [Yellow trip data dictionary](https://www.nyc.gov/assets/tlc/downloads/pdf/data_dictionary_trip_records_yellow.pdf): field/payment definitions. Confirm the downloaded dictionary version and record it; 2024 files need not contain newer columns.
- [DuckDB multiple Python threads](https://duckdb.org/docs/stable/guides/python/multiple_threads): per-thread cursor guidance. Pin behavior to the installed version; the documentation URL may redirect to a newer release.
- [DuckDB configuration](https://duckdb.org/docs/stable/configuration/overview): thread/memory configuration. A memory setting is not a total process-RSS guarantee; model and database share machine memory.
- [LLMCompiler](https://arxiv.org/abs/2312.04511): prior parallel function-call planning/execution. This experiment does not claim that batching independent calls is novel.
- Existing repository protocols: `config/execution_plans/e2e_aws-cli-p009.json`, `pilot/e2e_agent.py`, and `docs/e2e_extension_results.md` supply the A/B/C labels, local model profile, batching suffix and paired-statistic conventions.
