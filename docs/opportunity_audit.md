# Opportunity audit over public agent trajectories (coding, research)

Status 2026-11-02: annotation stage prepared (sampled pairs, two raters); see `docs/audit_annotation_stage.md`. The full-pair sheets described in section 3 were replaced by sampled-pair sheets before any labeling.
- 10 + 10 traces selected by the fixed rule, retrieved, normalized and turned into independent rater sheets.
- **No human annotations yet.** All counts below are structural facts or *provisional* heuristic candidates.
- **No timing exists in either source**, so no latency or saving is reported.
- No live experiments were run.

## 1. Source inventory

| | Coding | Research |
|---|---|---|
| Source | huggingface.co/datasets/nebius/SWE-rebench-openhands-trajectories (Nebius, dataset authors) | huggingface.co/datasets/Tevatron/browsecomp-plus-runs, file `qwen3-embed-8b/o3.jsonl` (BrowseComp-Plus authors); questions and gold answers from huggingface.co/datasets/Tevatron/browsecomp-plus |
| Revision | `35455389ab51bf5e2306bfd436ef72d0f98bf882` (live sha checked equal at fetch) | runs `3c2b136c6382d2f7d43587bbc0a77f68b024c339` (pinned in the download URL; file sha256 `5ed53be4…`); questions `144cff8e35b5eaef7e526346aa60774a9deb941f` |
| License | CC-BY-4.0 (LICENSE file in the dataset) | MIT (github.com/texttron/BrowseComp-Plus). The runs and questions datasets: questions dataset tagged MIT; the runs dataset has no card or license tag, so MIT is inferred from the official repo that distributes it. |
| Agent / model | OpenHands v0.54.0 CodeActAgent, native tool calling; Qwen3-Coder-480B-A35B-Instruct (card; `config.toml` temperature 0.7, top_p 0.8) | BrowseComp-Plus `search_agent/openai_client.py` (OpenAI Responses API); model o3 (file name), retriever Qwen3-Embedding-8B; tools `search`, `get_document` |
| Population | 67,074 trajectories, 32,161 successful (card); failures included | 830 queries, one run each; all statuses kept. The authors publish only aggregate accuracy (o3 + Qwen3-Embed-8B: 65.90%), not per-query results. |
| Completeness (verified on one sample, then on all 20) | system prompt, task (issue text), every assistant message with `tool_calls` (name, JSON arguments, id), every tool result linked by `tool_call_id`, final patch, `resolved`, `exit_status`. Only the terminal `finish` call has no result, by design. | After local decryption: reasoning summaries, every tool call with arguments, every tool result (docids, scores, snippets), final answer. The question comes from the separate questions dataset. **Response boundaries are not recorded.** They are inferred: the client concatenates response outputs, and each o3 response starts with a reasoning item. |
| Timing | none | none |
| Execution restrictions | `execute_bash` says "One command at a time" and runs in one persistent shell. Multiple `tool_calls` per message are possible with native tool calling; whether this scaffold runs them concurrently is unverified. | The client sends no `parallel_tool_calls: false`, so several calls per response are allowed by the API. The client executes them sequentially (a `for` loop): batch-only. |
| Use restrictions | Attribution (CC-BY-4.0) | The BrowseComp canary says the data "should never appear as plain text online". Outputs, questions and answers are decrypted locally with the authors' published scheme and stored only under `external/` (gitignored). Rater sheets contain arguments (queries) only, which the authors publish unencrypted. |

Sources considered and not used:
- `nebius/SWE-agent-trajectories`: no native function calling; text actions.
- `SWE-Gym/OpenHands-Sampled-Trajectories`: no license tag.
- `smolagents/gaia-traces`: no card, license or outcome fields.
- The other BrowseComp-Plus run files: one file was fixed in advance.

## 2. Selection (rule recorded before inspection)

The rule is in `config/audit/selection_rules.json` (sha256 `676e7bde…`); it was written after inspecting one suitability sample per source and before fetching any selected trace. The resolved IDs are in `config/audit/selected.json`.

- **Coding:** `random.Random(20261102).sample(range(67074), 10)`, giving row offsets 8695, 49437, 20894, 15941, 54347, 5858, 26601, 53118, 61194, 25267.
- **Research:** `random.Random(20261103).sample(range(830), 10)` over lines of `qwen3-embed-8b/o3.jsonl`, giving lines 91, 147, 166, 198, 634, 630, 136, 55, 541, 260 (query ids 254, 1046, 1063, 471, 180, 190, 981, 844, 923, 544).
- **Replacements: none needed.** All 20 were retrievable, parseable and complete. Two issues arose during processing, neither from a defective record:
  - An initial usability check wrongly counted the terminal `finish` call as a missing result. The code was fixed; no record was replaced.
  - Four questions (q981, q471, q844, q254) failed on the dataset-server `/filter` endpoint with persistent HTTP 500 errors (six attempts each). They were read instead from the pinned parquet, columns `query_id`, `query` and `answer` only, using pyarrow in a scratch venv; nothing was added to project dependencies. Provenance is recorded in each raw record (`_question_source`) and in `external/audit/fetch_log.json`.

## 3. Normalization and sheets

`python -m pilot.audit normalize|sheets` writes:
- normalized traces: `external/audit/<w>/normalized/<trace_id>.json` (schema `pilot.audit_trace.v1`);
- readable traces: `external/audit/<w>/context/<trace_id>.md`;
- rater sheets: `annotations/audit/<w>/rater_A.csv` and `rater_B.csv`, blank and identical (coding 620 pairs, research 282 pairs);
- automated suggestions: `annotations/audit/<w>/suggestions_auto_NOT_HUMAN.csv`;
- structural summary: `annotations/audit/<w>/phase_manifest.json`;
- task-outcome review sheets: `external/audit/<w>/outcome_review.csv`. These stay local because the research rows hold decrypted gold answers.

The rubric is `docs/rubric/audit_rubric_v0.1.md` (DRAFT). These fields are kept separate:
- availability at a common launch point;
- information dependency and state dependency;
- justified, required, and duplicate or erroneous;
- conditional necessity;
- environment permission and concurrency support;
- already batched;
- uncertainty.

`pilot.audit validate` enforces the definitions of opportunity A and B; duplicates and erroneous calls can never be A. `pilot.audit counts` reports only from `consensus.csv`.

## 4. Structural facts (from the data, no judgment)

| | Coding (10) | Research (10) |
|---|---|---|
| Outcome | 4 resolved, 6 not resolved; all `exit_status=submit` | all `status=completed`; correctness unscored (no per-query judgement published) |
| Tool calls | 670 (work calls 630; `think` 30, `finish` 10) | 292 (all `search`; `get_document` never used) |
| Calls per trace | 43–93 | 14–48 |
| Multi-call responses | **0** (recorded) | **0** (inferred) |
| Adjacent work-call pairs | 620 | 282 |
| Exact repeats (same tool and arguments as an earlier call) | 51 | 1 |

## 5. Provisional candidates (heuristic, NOT human, NOT counts)

| | OPPORTUNITY_A? | NOT_OPPORTUNITY | UNCERTAIN |
|---|---|---|---|
| Coding | 53 | 149 | 418 |
| Research | 259 | 23 | 0 |

- **These numbers are not estimates.** The heuristic labels a pair OPPORTUNITY_A? when both calls are read-only and no argument token of B first appears in A's result. It cannot see dependencies carried by reasoning or paraphrase, nor conditional necessity.
- **Research is over-inclusive.** A spot check of `research-l634-q180` shows successive queries reformulated after the previous search failed ("…calls him captain…", then "…calls him tiny…", then "…calls him tiger…"). Those are at best conditional (opportunity B), not independent required work.
- **Coding** is dominated by `execute_bash`, whose effect the heuristic cannot classify, hence UNCERTAIN.

## 6. Evidence gaps

- All human labels, agreement and adjudication (902 pairs × 2 raters), and a frozen audit rubric.
- Task success for the research traces (human comparison of final and gold answers in `external/audit/research/outcome_review.csv`). For coding, `resolved` is the upstream result.
- Any timing. Neither source has timestamps, so neither supports latency or saving claims.
- Whether OpenHands v0.54 executes multiple tool calls from one message concurrently (environment support for coding). Not verified from source.
- Recorded response boundaries for research (inferred only).
- One model per workload, one scaffold, 10 traces each: descriptive only.
