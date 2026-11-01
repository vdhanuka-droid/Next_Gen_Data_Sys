# Local profile (no API key): Qwen3 via Ollama

Status 2026-11-01: Ollama upgraded to 0.40.13 and `qwen3:8b` pulled (digest `500a1f06…`, Q4_K_M, 100% GPU, 8.7 GB loaded at num_ctx 24576). The probe passed integration, and the model put both independent calls in one response. One smoke task (34) has been collected; see §8.

The OpenAI profile (`config/baseline.json`, outputs under `runs/`) is unchanged. The local profile is `config/baseline_local.json`, with outputs under `runs/local/`, `annotations/local/` and `reports/local/`, so local traces never mix with baseline traces.

## 1. Hardware and software inspected

| Item | Value |
|---|---|
| Machine | Apple M5, 10 CPU cores, 8-core GPU (Metal 4), **16 GB unified memory** (no discrete VRAM; the GPU shares RAM, Metal working set ≈ 2/3 of RAM ≈ 10.7 GB) |
| Disk free | ~175 GB |
| Ollama found | **0.1.38** (`/Applications/Ollama.app`, May 2024): models `llama3:8b-instruct-q4_K_M`, `nomic-embed-text` |
| tau2-bench | v2.0.0 `989d3285` (pinned, unmodified) |
| LiteLLM | 1.81.11 (pinned by tau2's `uv.lock`) |

## 2. Model and integration choice

- **Qwen3-8B** (`qwen3:8b`, 8.19B params, Q4_K_M, 5.2 GB, 40K context window; ollama.com/library/qwen3:8b). It fits fully in the GPU working set with the context below, so the 4B fallback is not needed. If `ollama ps` ever shows partial CPU offload, switch to `qwen3:4b`, record it here, and re-probe.
- **Ollama must be upgraded.** 0.1.38 cannot load the `qwen3` architecture and its `/api/chat` ignores `tools`. A plumbing check against 0.1.38 with llama3 confirmed this: text worked, and no structured tool call was produced. Official latest release: **v0.40.13** (github.com/ollama/ollama/releases). Ollama documents parallel tool calling ("Request multiple tool calls in parallel, then send all tool responses back to the model", docs.ollama.com/capabilities/tool-calling).
- **Route: LiteLLM `ollama_chat/`** (`/api/chat`), which is LiteLLM's recommended Ollama prefix and the one with native tool calling (docs.litellm.ai/docs/providers/ollama). Verified in the pinned LiteLLM source (`litellm/llms/ollama/chat/transformation.py`):
  - `num_ctx` → `options.num_ctx`; `max_tokens` → `options.num_predict`; `temperature` and `seed` go in options;
  - `think` and `keep_alive` are top-level request fields;
  - `tool_choice` is dropped (tau2 sends `auto` anyway);
  - **tool results are sent without `tool_call_id`/`tool_name`**, so Ollama pairs results with calls by order. This is checked by the probe's continuation step;
  - `finish_reason` is always `stop`/`tool_calls`, so output truncation is visible only in the raw `done_reason`. The raw capture flags it.

## 3. Fixed settings (identical for agent, user simulator, judge and every experimental condition)

| Setting | Value | Why |
|---|---|---|
| model | `ollama_chat/qwen3:8b` (Q4_K_M; digest recorded per run) | §2 |
| `num_ctx` | 24576 | Agent prompt ≈ 4.7k tokens (cl100k estimate: system prompt 1.7k + tool schemas 3.0k). One-stop flight searches add ~1.6k each. KV cache at 24576 ≈ 3.4 GiB fp16 + 5.2 GB weights ≈ 9 GB, inside the ~10.7 GB working set. Identical across roles because Ollama reloads the model when `num_ctx` changes. |
| `max_tokens` (`num_predict`) | 2048 | Ample with thinking off; a `length` stop is flagged. |
| `think` | `false` | Qwen3 hybrid thinking off for every role and arm (latency on this hardware). Never varied between conditions. |
| `temperature` / `seed` | 0.0 / 300 (tau2 `--seed` sets the LLM seed) | Same as the baseline. Bitwise determinism on Metal is not guaranteed. |
| `num_retries` | 0 | A failed request surfaces instead of being silently retried. |
| `keep_alive` | 30m | Avoids reloads between turns. |
| task concurrency | 1 | Same as the baseline. Also avoids Ollama's parallel-slot context multiplication. |

## 4. Evaluator paths audited (where an OpenAI dependency could hide)

| Path | Upstream default | Reached for airline? | Local profile |
|---|---|---|---|
| DB check (`evaluator_env.py`) | none (deterministic replay) | yes | unchanged |
| Communicate check (`evaluator_communicate.py`) | semantic judge **gpt-5.5** (`config.py:53`) | yes. Tasks with empty `communicate_info` (34, 37) make **no** judge call; task 23 makes 3 | explicit `--communicate-judge {"model":"ollama_chat/qwen3:8b",...}`, labeled `scored_local_judge_unvalidated` |
| NL assertions (`evaluator_nl_assertions.py:118`) | **gpt-5.4-mini**, hard-coded, no CLI override | no (not in airline `reward_basis`; default evaluation type `all`) | blocked by the guard if ever reached |
| Env interface agent (`interface_agent.py`) | gpt-4.1 | no (interactive tool only) | blocked by the guard |
| Auto-review / hallucination / auth classifiers | claude-opus-4-5 | no (`--auto-review` is off by default) | not enabled; blocked by the guard |

Every tau2 LLM call goes through `tau2.utils.llm_utils.completion`. The local guard (`pilot/local_llm.py`) wraps it and raises `LocalOnlyViolation` for any model without the `ollama_chat/` prefix or any non-local `api_base`. A hidden OpenAI call fails loudly instead of needing a key.

**Task success:** the DB part is deterministic. The communicate part, when present, is judged by the local model, which is **not** the leaderboard judge and is unvalidated. `normalized/*.json` carries `scoring.status`: `scored_no_judge_call`, `scored_local_judge_unvalidated`, or `unscored`. `annotate manual-eval` writes a human task-success sheet. An unscored or locally judged task is never reported as a pass.

## 5. Raw capture and integrity checks

`runs/local/**/pilot_raw_llm.jsonl` holds one record per model response (agent, user simulator, judge). Each record contains:
- the exact Ollama request body;
- the raw HTTP response text;
- `done_reason`, `prompt_eval_count` and `eval_count`;
- the LiteLLM response id, which equals `raw_data.id` in `results.json` and `model_response_id` in the timing events.

Flags:
- `output_truncated_num_predict`;
- `context_full_possible_truncation`;
- `tool_call_markup_in_text_not_structured`, where the model wrote a `<tool_call>` as text. It is kept as text and never repaired.

Before each request, the guard refuses (`ContextOverflowRisk`) when the estimated prompt × 1.25 exceeds `num_ctx − max_tokens`, so Ollama cannot silently drop the start of the conversation. The estimate is a cl100k approximation of Qwen's tokenizer, which is why it uses a margin.

## 6. Probe (`python -m pilot.probe_local`), required before any local tau2 run

Runs through tau2's own `generate()`. There are four checks, each exactly one model request, with no retries and no repair. **Integration** results gate collection; **behavior** is recorded and never gated or retried.

| Check | Integration (gates) | Behavior (recorded only) |
|---|---|---|
| 1 text | non-empty text reply, no tool calls | — |
| 2 single tool | a structured call with schema-valid arguments | — |
| 3 independent two-call request (weather in Paris + time in Tokyo) | one model request; every returned call structured and schema-valid; no `<tool_call>` markup left in text; unique call ids | how many calls the model put in that one response |
| 4 continuation | the raw request carries both tool results in order; the reply is text that uses both | — |

Check 4 uses the model's own two calls if check 3 produced them. Otherwise it uses a **constructed** two-call history, labeled `history_source`, so the result-return path is still tested without asking the model again. A model returning one valid call where two were possible is a behavioral observation, not a failure. Re-running until it batches would bias the evidence.

Raw responses are saved under `runs/local/probe/<stamp>/`. `pilot.collect --profile local` refuses to run unless the most recent probe for the same model and args passed integration and the Ollama model digest is unchanged.

Plumbing check against Ollama 0.1.38 + llama3 (not data):
- text passed;
- single tool failed: no structured call;
- the continuation was rejected by the server ("invalid role: tool"), as an integration failure;
- check 3 recorded 0 calls as behavior.

## 7. What changing the model does not change

- The smoke run (original policy) tests the pipeline, not batching behavior. The behavioral experiment uses the three conditions in `config/prompt_comparison.json`: `original`, `batching_permitted` (one-call clause removed) and `batching_encouraged` (clause removed plus the hint). All use identical model settings.
- The airline policy in the agent prompt still says "You should only make one tool call at a time" (`policy.md:11`). The probe's multi-call example shows only that the model *can* emit several calls when told to. It says nothing about whether it will under this policy.
- The tau2 executor still runs a multi-call response in a sequential `for` loop (`orchestrator.py:338`). Batching is not concurrency (`docs/executor_inspection.md`).
- Local-model behavior (batching rate, opportunity rate, success) is not comparable to gpt-4.1. Tool execution timings remain in-process Python. Model-call timings reflect local Metal inference, not a network API.

## 8. Smoke run, task 34 (`runs/local/calibration/task34__20261101-112615/`)

**Integration: OK**
- 6 model responses (4 agent, 2 user simulator). No judge call, because task 34 has no `communicate_info`.
- 3 tool calls, each in its own response, each paired with its result.
- No raw flags. The largest prompt was 4,448 of 24,576 tokens, and no output hit the limit.
- Termination: `user_stop` (the user simulator sent `###TRANSFER###` after the agent transferred to a human).

**Behavior (the model's own; recorded, not judged here):**
1. `get_reservation_details` (read).
2. `update_reservation_flights` (write), issued **without searching flights or asking the user for explicit confirmation**, which the airline policy requires before any write. It failed with "Gift card balance is not enough".
3. `transfer_to_human_agents`.

**Reward 1.0** (`scored_no_judge_call`: DB replay only). The gold outcome for task 34 is "no changes", and the DB is unchanged only because the unconfirmed write failed. The automatic pass therefore overstates policy compliance. Rater review of this trace should note it.

**Timing caveat:** the Mac idle-slept twice during the run, on battery: 562 s and 1,540 s, both inside agent model requests. The monotonic dialogue time (114 s) excludes the suspensions. The normalizer now detects them (`timing.system_suspended_s`, per-call `model_timing.system_suspended_s`) and warns, so those two agent-call durations should be excluded from latency analysis. `pilot.collect` now runs each task under `caffeinate -i`.

**Indicative speed (awake time):** about 4–35 s per agent call with a ~4.4k-token prompt.

## 9. Calibration runs, tasks 23 and 37 (project commit `0d53484`)

- **Runs:** one attempt each under `caffeinate -i`, verified: a PreventUserIdleSystemSleep assertion was held on behalf of the `pilot.run_tau2` process. Both ran with the same model digest and settings as the smoke run.
- **Calibration cap:** reached (3 of 3).
- **Traces:**
  - `runs/local/calibration/task23__20261101-121947/`: reward 0.0, `user_stop`, latency-eligible.
  - `runs/local/calibration/task37__20261101-123013/`: reward 0.0, `user_stop`, latency-eligible.
- **Raw responses:** no raw flags in either run.
- **Task 37 batching:** the model put three write calls in one response twice, despite the original policy. Both batches executed sequentially.
- **Review materials:** separate outcome dimensions are in `annotations/local/calibration/outcome_review.csv`. Proposals for raters (not human labels) are in `annotations/local/calibration/provisional_review_NOT_HUMAN.md`.
