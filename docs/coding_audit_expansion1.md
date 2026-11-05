# Experiment 3, coding expansion 1: 10 → 40 coding traces

Status 2026-11-04: **complete.** 30 traces selected, 24 evaluated (120 pairs judged) and 6 reserved (30 pairs). Research sample unchanged.

> **MACHINE-GENERATED, UNVALIDATED.**
> - **Labels:** every label comes from one LLM judge (Claude Opus 5.5, revised method). There are no human reference labels.
> - **Timing:** neither source records timing, so nothing here is a latency claim.
> - **Agent instructions:** the agent's scaffold ran bash as one command at a time. Sequential execution in these traces is therefore **not** evidence of a model failure.

## 1. Methodology (unchanged; deviations listed)

| Step | Rule | Where |
|---|---|---|
| Source | `nebius/SWE-rebench-openhands-trajectories`, revision `35455389…` (live revision checked equal before fetch). Agent: OpenHands v0.54.0 CodeActAgent, Qwen3-Coder-480B | `config/audit/selection_rules.json` |
| Traces | `random.Random(20261102).sample(range(67074), 40)`. `draws[0:10]` reproduce the original 10 exactly (Python 3.12.0); the expansion is `draws[10:40]` in draw order | `config/audit/selected_expansion1.json` |
| Eligibility | Unchanged replacement rule. **1 replacement:** offset 497 lacked a tool result (agent hit max iterations, 1 call without result) → next draw 64500 | same file; `external/audit/expansion1/normalize_report.json` |
| Pairs | Unchanged: per trace, `Random(derive(20261104, trace_id, "pairs")).sample(range(n), 5)` over adjacent work-call pairs | `config/audit/manifest_expansion1.json` |
| Evaluated/reserved | The original rule was defined over the original 10 IDs and can't be re-drawn without changing the original split. Used the **same proportion (20 %)**, decided by the user: `Random(derive(20261104, "coding", "calibration-expansion1")).sample(new_ids, 6)`. Reserved: o15643, o26117, o42239, o62751, o47099, o35572 | manifest |
| Judge | Unchanged frozen rubric v0.4 / prompt v0.3; one fresh Opus subagent per pair; history through B's own event; B's result, later events, outcome withheld; one attempt, no retries; frozen validator | `pilot/audit_expansion.py` |
| Packager check | The new packager was verified **byte-identical** to the original on all 40 original main pairs before use. One discrepancy was found and reproduced rather than changed: the original pipeline normalized `\r\n` to `\n` by writing cards to disk and reading them back | `external/audit/expansion1/verify_packager.json` |

**Commits, in order:**
- `c791ed2`: rules and code, committed before any fetch.
- `d033eb2`: selection and pair manifest, committed before judging.

**Labels:** `external/audit/machine_labels/expansion1_revised/20261104-200044_claude-opus-5-5/` (120 rows; 118 valid). The original labels were read only and are unchanged.

## 2. Results

Counts, with the exact denominator being all judged pairs. UNCERTAIN and INVALID stay in every denominator.

| Class | Original (8 traces, 40 pairs) | New (24 traces, 120 pairs) | Combined (32 traces, 160 pairs) |
|---|---|---|---|
| **Opportunity A** | 3 (7.5 %) | 19 (15.8 %) | **22 (13.8 %)** |
| Opportunity B | 0 (0 %) | 3 (2.5 %) | 3 (1.9 %) |
| Not parallelizable | 25 (62.5 %) | 61 (50.8 %) | 86 (53.8 %) |
| Uncertain | 11 (27.5 %) | 35 (29.2 %) | **46 (28.8 %)** |
| Invalid output | 1 (2.5 %) | 2 (1.7 %) | 3 (1.9 %) |

Design-weighted rates, as in the original reports. The 95 % CIs come from a cluster bootstrap that resamples traces (10,000 resamples, seed 20261104).

| | Original | New | Combined |
|---|---|---|---|
| A, trace-weighted | 0.075 [0.025, 0.150] | 0.158 [0.108, 0.217] | **0.138 [0.094, 0.188]** |
| A, pair-weighted | 0.055 [0.013, 0.127] | 0.147 [0.093, 0.207] | 0.122 [0.077, 0.171] |
| B, trace-weighted | 0 [0, 0] | 0.025 [0, 0.058] | 0.019 [0, 0.044] |
| Uncertain, trace-weighted | 0.275 [0.175, 0.375] | 0.292 [0.225, 0.367] | 0.288 [0.231, 0.350] |
| Invalid, trace-weighted | 0.025 [0, 0.075] | 0.017 [0, 0.042] | 0.019 [0, 0.038] |
| Traces with ≥1 A | 3/8 | 16/24 | 19/32 |

**Per trace (new sample):** A count per trace is 0 for 8 traces, 1 for 14, 2 for one (o29281) and 3 for one (o53407). UNCERTAIN appears in 21 of 24 traces. Full per-trace table: `reports/coding_expansion1/report.json`.

**Before vs after:**
- The new trace-weighted A rate is higher (0.158 vs 0.075), but the difference is **not distinguishable from sampling noise**:
  - difference +0.083, cluster-bootstrap 95 % CI [−0.008, 0.167];
  - trace-level permutation p = 0.25.
- The original estimate rested on 8 traces, and its CI already reached 0.15.
- The UNCERTAIN share is stable (≈ 0.28–0.29) across both samples.

**Other fields (valid outputs):**

| | Original | New |
|---|---|---|
| `structural_independence` INDEPENDENT | 6/39 | 26/118 |
| `task_creates_opportunity` = Y | 4/39 | 13/118 |

The judge rated the original executor (one persistent shell) BLOCKED or UNCERTAIN for every new pair. That is recorded separately and never changes a label (rule R9).

## 3. Supplementary check (separate from the classifications)

**Question:** were all of B's inputs knowable before A, using only pre-A events? The judge's rules (R4–R6) already require this. The frozen validator only checks that *at least one* availability citation is at or before A, so I added a separate citation check. Citing B's own event is expected because it holds B's arguments. Any other citation after A's issue is flagged.

**Flagged:** 6 of the 19 new A pairs, plus 1 new B and 1 of the 3 original A pairs (`coding-o61194-p010`). Every flagged pair cites A's result.
- **Judges' reasons:** in the cases I read, the judges cited A's result to argue that it is *irrelevant* to B. Examples:
  - o9146-p017: "A's result contains only the Regex docstring; B's content uses none of it";
  - o57189-p000: B's file path is in the issue's GitHub URL at [1].
- **Effect:** this is a review flag, not a relabel.
- **Sensitivity:** excluding flagged pairs leaves A at 13/120 new, 2/40 original and 15/160 combined (9.4 %).

## 4. New replay candidates (19 A, 3 B)

All rows below have availability = Y at the assessed launch event (required for A/B). None has original timing: the source records none.

| Pair | Class | Instance | A | B | Launch | Task-natural | Flag |
|---|---|---|---|---|---|---|---|
| o24406-p003 | A | smarkets__marge-bot-29 | view Makefile | `ls -la tests/` | 6 | Y | |
| o53407-p005 | A | karlicoss__promnesia-277 | `find ./tests -name "*.py"` | view pytest.ini | 14 | ? | |
| o53407-p013 | A | karlicoss__promnesia-277 | view tests/cannon.py | `grep -n "parse_qsl…" src/…/cannon.py` | 30 | Y | |
| o53407-p014 | A | karlicoss__promnesia-277 | `grep -n "parse_qsl…"` | `grep -rn "isfdb" .` | 32 | Y | |
| o57998-p043 | A | PyCQA__flake8-1726 | `rm -f test_*.py` (4 scratch files) | `git diff` | 94 | N | |
| o65677-p009 | A | genericclient-requests-14 | view `__init__.py` | view Makefile | 20 | Y | |
| o7233-p010 | A | pybboxes-10 | view coco_bounding_box.py | view its test file | 24 | Y | flag |
| o11314-p046 | A | iterative__dvc-2564 | `git diff HEAD` | `rm -f test_*.py` | 100 | N | |
| o9659-p043 | A | h2non__pook-111 | str_replace comprehensive_test.py | str_replace **same file** | 94 | N | |
| o2618-p014 | A | llama_deploy-356 | view base.py | view callable.py | 34 | N | |
| o59777-p037 | A | jedi-922 | `find test … grep -l mixed` | create test_edge_cases.py | 80 | N | flag |
| o9146-p017 | A | colander-324 | `grep -A15 "class Regex"` | create test script | 40 | ? | flag |
| o29281-p045 | A | pyatv-924 | `python test_reproduction.py` | `python test_comprehensive.py` | 98 | N | |
| o29281-p055 | A | pyatv-924 | view player_state.py [15–30] | view player_state.py [89–102] | 120 | N | |
| o12983-p007 | A | qiskit-bot-29 | view community.py | view test_community.py | 18 | Y | |
| o38518-p005 | A | cmd2-569 | view cmd2/ (dir) | `grep -r CommandResult` | 14 | Y | flag |
| o57189-p000 | A | pre-commit-hooks-175 | view /workspace | view detect_aws_credentials.py | 2 | Y | flag |
| o16296-p005 | A | sepal_ui-646 | view test_Alert.py | `grep -r update_progress` | 12 | Y | |
| o3023-p049 | A | mangum-182 | str_replace aws_api_gateway.py | str_replace aws_http_gateway.py | 104 | Y | flag |
| o42460-p004 | B | ignite-1423 | view checkpoint.py [200–300] | view [300–400] | 10 | N | flag |
| o65677-p013 | B | genericclient-requests-14 | view test_auth.py | view test_endpoint.py | 28 | Y | |
| o65843-p009 | B | ZnTrack-271 | `python -c "import pandas…"` | `pytest …test_zn_plots.py::…` | 22 | N | |

**Why the judge called them independent:**
- Most pairs are read-only file views or greps whose paths come from the task text or earlier listings.
- The judge found no write that either call reads.
- The full per-pair evidence (availability, information dependency, state interactions, missing context) is in `reports/coding_expansion1/candidates.json`.

**Replay feasibility (assessment only; nothing was executed and no command was constructed):**
- **14 read-only pairs** (views, greps, find/ls; 2 also create a new scratch file). Feasible with the repo at the base commit plus the pre-A edits re-applied (the `trace_replay.py` method), and no Python environment. The expected saving is bounded by the shorter call, likely milliseconds, as in dask-p010.
- **2 git/rm pairs** (o57998-p043, o11314-p046). Feasible once the pre-A scratch files are reconstructed. Milliseconds.
- **1 different-file edit pair** (o3023-p049). Feasible. Milliseconds.
- **1 same-file edit pair** (o9659-p043). The judge found the edited regions disjoint. Even so, two concurrent `str_replace` calls on one file race, and our executor orders same-path writes, so it would run sequentially and **save nothing**.
- **1 script pair** (o29281-p045, pyatv). This is the only A whose tools may take non-trivial time. It needs the pyatv environment built, and its duration is unknown.

## 5. Limitations

- **Judge:** one LLM judge with no human labels; accuracy is unknown. All 19 new A are MEDIUM uncertainty.
- **Clipped context:** context files clip long events, as noted in the original audit.
- **Independence assumption:** the CIs treat the 32 traces as independent draws. Pairs within a trace are handled as clusters. Two new traces contribute two or more A (o53407: 3, o29281: 2), so between-trace heterogeneity is large.
- **Not measured: what A is worth.** A "clear opportunity" means B was knowable and justified before A, not that running them together saves meaningful time. The replay found ≤ 0.3 s for the original three.
- **Scope:** one scaffold and model (OpenHands + Qwen3-Coder). The research workload was not expanded.

## 6. Implications for the research questions

- **Frequency (measured):**
  - About 1 in 7 sampled coding pairs is a machine-labeled clear opportunity: 13.8 % trace-weighted, CI 9–19 %.
  - Another ~29 % are uncertain, so a real but bounded share of adjacent calls could have been issued together.
  - The original 10-trace estimate (7.5 %) was likely on the low side, but within noise.
- **Value (hypothesis, not measured):**
  - 18 of 19 new A pairs are read-only lookups or small edits whose tool time is milliseconds.
  - The tool-overlap saving is therefore negligible, consistent with the replay of the original three.
  - Any meaningful benefit would come from the avoided model round, which this audit cannot measure.
- **Next step, if wanted:**
  - human-validate a sample of the 22 candidates and the 46 UNCERTAIN pairs;
  - replay o29281-p045, the only candidate with possibly non-trivial tool time.

### Presentation table

| Coding audit (machine labels, unvalidated) | Original | Expanded (combined) |
|---|---|---|
| Traces / judged pairs | 8 / 40 | 32 / 160 |
| Clear opportunity (A) | 3 (7.5 %) | 22 (13.8 %) |
| A rate, trace-weighted [95 % cluster CI] | 0.075 [0.03, 0.15] | 0.138 [0.09, 0.19] |
| Uncertain | 27.5 % | 28.8 % |
| Speculative (B) / invalid | 0 / 1 | 3 / 3 |
| Traces with ≥1 A | 3/8 | 19/32 |
