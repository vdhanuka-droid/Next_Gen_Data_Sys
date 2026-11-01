# Parallel tool-execution pilot (tau2-bench airline)

Measurement pilot for three questions:

1. How often does an agent issue tool calls sequentially that could safely have run concurrently? This is **opportunity A**: independent, required calls.
2. (Later) Does a simple prompt change make the agent exploit those opportunities?
3. (Later still) When does concurrency hurt?

Speculative calls (**opportunity B**, labeled `CONDITIONAL`) are recorded separately. This milestone builds no predictor, scheduler or model.

All commands below run from this directory (`~/parallel-tools-pilot`). `PY` is the pinned venv's interpreter:

```bash
PY=vendor/tau2-bench/.venv/bin/python
```

## Layout

| Path | What |
|---|---|
| `config/pinned.json` | Upstream repo, tag `v2.0.0`, commit `989d3285…` |
| `config/baseline.json` | Fixed baseline: airline, `llm_agent`, gpt-4.1-2025-04-14 agent and user, temperature 0, seed 300, task concurrency 1, no sim retries |
| `config/baseline_local.json` | Local profile: `ollama_chat/qwen3:8b` for agent, user and communicate judge (`docs/local_profile.md`) |
| `config/task_selection.json` | Fixed content-blind draw: calibration `34, 23, 37`; main 17 tasks (`pilot/select_tasks.py`) |
| `config/prompt_comparison.json` | Later A/B(/C) prompting comparison (not run) |
| `pilot/instrument.py` | Timing instrumentation (runtime wrappers, vendor untouched) |
| `pilot/run_tau2.py` | Instrumented `tau2 run` wrapper; writes manifest + timing events |
| `pilot/collect.py` | Capped, logged trace collection (smoke → calibration → main → compare) |
| `pilot/normalize.py` | results.json + timing → `normalized/<trace>.json` (validated against installed schema) |
| `pilot/annotate.py` | Rater sheets, context files, automated suggestions, validation, agreement, consensus |
| `pilot/schedule.py`, `pilot/estimate.py` | Conservative non-overlapping-group estimator and summary |
| `pilot/local_llm.py`, `pilot/probe_local.py` | Local-only guard + raw Ollama capture; pre-flight tool-calling probe |
| `pilot/agents.py` | Prompt variants (`llm_agent_parallel_hint`, `…_relaxed_policy`) |
| `docs/executor_inspection.md` | What the executor supports, with source lines |
| `docs/rubric/rubric_v0.1.md` | Draft rubric for calibration |
| `docs/pilot_report.md` | Pilot report (observations / estimates / assumptions / missing evidence) |
| `docs/example_synthetic/` | Format preview from a scripted run (**not data**) |
| `runs/` | Live run outputs and `attempts.jsonl` (created by `pilot.collect`) |
| `annotations/<phase>/` | Rater sheets, context, consensus, groups, agreement |
| `reports/` | Estimator outputs |

## Setup

```bash
scripts/setup.sh        # clones/checks out the pinned commit, uv sync --extra dev, runs tests
```

No dependencies were added beyond the tau2 `dev` extra.

## Checks (offline, no API calls)

```bash
$PY -m pytest -q -p no:cacheprovider tests
```

These run the real `tau2 run` path with `litellm.completion` replaced by a scripted responder. The suite covers:
- trace parsing and linking timing events to tasks, batches, calls and model responses;
- missing timing being marked as missing, never inferred;
- model batching kept separate from actual concurrency;
- the required A/B/C overlapping-pair example;
- launch-point and concurrency-limit handling;
- rater-sheet validation, kappa, and the end-to-end estimator.

## Live collection (requires `OPENAI_API_KEY`)

The agent, the user simulator and the evaluator's judges are all OpenAI models, so `OPENAI_API_KEY` is the only variable needed. Do not commit it.

```bash
export OPENAI_API_KEY=...            # or: set -a; source vendor/tau2-bench/.env; set +a
$PY -m pilot.collect smoke           # 1 attempt, task 34 → runs/calibration/task34__<stamp>/
# inspect runs/calibration/task34__*/normalized/*.json, then:
$PY -m pilot.collect calibration     # tasks 23, 37 (cap: 3 calibration attempts total)
```

## Live collection without an API key (local profile)

Qwen3-8B via Ollama ≥ the version in `docs/local_profile.md` (0.1.38 is too old). It uses the same tasks, agent, user simulator, seed and limits; agent, user simulator and communicate judge all run on the local model. Details, settings and the evaluator audit are in `docs/local_profile.md`.

```bash
ollama pull qwen3:8b
$PY -m pilot.probe_local                          # text, 1 tool call, 2 calls in one response, continuation
$PY -m pilot.collect smoke --profile local        # task 34 → runs/local/calibration/task34__<stamp>/
# inspect the trace and pilot_raw_llm.jsonl, then:
$PY -m pilot.collect calibration --profile local  # tasks 23, 37 (cap 3 attempts, runs/local/attempts.jsonl)
$PY -m pilot.annotate --profile local manual-eval --phase calibration runs/local/calibration
$PY -m pilot.annotate --profile local generate --phase calibration --rubric-version v0.1 runs/local/calibration
```

Local runs also write `pilot_raw_llm.jsonl` (raw Ollama requests and responses), and their reward carries `scoring.status` in the normalized trace.

Each run directory contains:
- `results.json` (upstream raw trace: task, messages, tool calls and outputs, evaluator output, run info);
- `pilot_timing_events.jsonl`;
- `pilot_manifest.json` (commits, argv, prompts and hashes, package versions, names of the credential variables present);
- `normalized/`.

Failures are kept and logged in `runs/attempts.jsonl`. There is no automatic retry.

## Annotation workflow

1. **Calibration sheets:** `$PY -m pilot.annotate generate --phase calibration --rubric-version v0.1 runs/calibration`
2. Rater A fills `annotations/calibration/rater_A.csv`, and rater B fills `rater_B.csv`. They work **independently** and read `context/<trace>.md`. Do not open `suggestions_auto_NOT_HUMAN.csv` until both sheets are done.
3. `$PY -m pilot.annotate validate --phase calibration` and `$PY -m pilot.annotate agreement --phase calibration`
4. `$PY -m pilot.annotate consensus --phase calibration` → discuss → save the adjudicated file as `annotations/calibration/consensus.csv`.
5. Revise the rubric into `docs/rubric/rubric_v1.0.md` with `Status: FROZEN`.
6. Collect the main traces (`$PY -m pilot.collect main`), then run `generate --phase main --rubric-version v1.0 runs/main`. Both raters label **all** 17 traces, then validate, run agreement and adjudicate as above.
7. Optional: write `annotations/<phase>/groups.csv` (columns `group_id,trace_id,call_ids,launch_event,all_pairs_confirmed,evidence,adjudicators`; `call_ids` separated by `;`) for groups of three or more calls.

## Estimates

```bash
$PY -m pilot.estimate --phase calibration --structural-only     # before labels exist
$PY -m pilot.estimate --phase main --limits 1,2,inf --synthetic-latency-ms 100,1000
```

## Prompting comparison (later; not run in this milestone)

```bash
$PY -m pilot.collect compare --arm original               # policy forbids batching
$PY -m pilot.collect compare --arm batching_permitted     # one-call clause removed
$PY -m pilot.collect compare --arm batching_encouraged    # clause removed + parallel hint
# add --profile local to any of these; secondary/optional: --arm hint_under_original_policy
```

See `config/prompt_comparison.json`. Under the upstream sequential executor, these arms can change only how the model **batches** calls and how many model rounds it uses. They cannot produce overlapping tool execution.

## Opportunity audit over public trajectories (coding, research)

See `docs/opportunity_audit.md` (sources, licenses, selection, gaps) and `docs/rubric/audit_rubric_v0.1.md`.

```bash
$PY -m pilot.audit fetch       # selected records -> external/audit/ (gitignored; BrowseComp-Plus decrypted locally, never publish)
$PY -m pilot.audit normalize
$PY -m pilot.audit sheets      # annotations/audit/<workload>/rater_{A,B}.csv + suggestions_auto_NOT_HUMAN.csv
$PY -m pilot.audit validate    # after raters fill their sheets
$PY -m pilot.audit counts      # descriptive counts from consensus.csv only
```

Human annotation stage (sampled pairs, calibration then main, agreement before adjudication, weighted estimates): `docs/audit_annotation_stage.md` and `python -m pilot.audit_stage`.

Diagnostic repetitions must be predeclared in a committed plan (`config/diagnostic_plans/`); see `pilot/collect.py`.
