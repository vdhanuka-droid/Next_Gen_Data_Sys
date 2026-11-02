# Execution experiment: `coding-o54347-p054` (adapted forced-both microbenchmark)

Status 2026-11-02: completed. The p009 attempt (STOP_UNCERTAIN, nothing executed) is preserved in `docs/execution_experiment_o20894_p009.md`.

**Scope:** this measures overlapping execution of two test commands only. It makes **no model calls**. It does **not** show an end-to-end agent speedup or avoided model rounds, and it does **not** validate the machine-audit rates.

## Question 1: is the pair an opportunity A in the original trace?

A fresh isolated Claude Opus 5.5 judge was given events [0]–[120], including B's message, with no B result and no later events. Its findings:
- **available: Y.** B's directory and flags were known from [102]/[104] and from A itself.
- **justified: Y.** Both are regression runs.
- **independent: Y, with a caveat.** B uses nothing from A's output. Its message ("All existing CloudFormation tests are still passing. Now let me also run some Terraform tests") presents B as an additional check, but had A failed, the agent might have debugged first.
- **overlap_safe: UNCERTAIN,** judged from the trace alone: shared `.pytest_cache` and `.pyc` files, and no visibility of other writes.

**Verdict: STOP_UNCERTAIN.** Opportunity A is **not established** from the trace (`external/audit/execution_experiment/coding-o54347-p054/judge_package/verdict.json`).

## Question 2: is forced-both concurrent execution appropriate, and is it faster?

**Pre-call state, reconstructed exactly at the repository level:**
- checkov base commit `53d4eebf3493703c42035e9efea89fdf8050fb43`;
- the 5 files the agent created before A ([70], [90], [92], [98], [112]), applied verbatim from the trace;
- no other pre-A edits.

**Environment, adapted (not an exact replay):**

| | Original | Here |
|---|---|---|
| Platform | x86_64 Linux container | macOS arm64 (Apple M5, 10 cores) |
| Python | 3.7.16 | 3.8.20 (no container runtime installed; no uv Python 3.7 for macOS arm64) |
| pytest | 7.1.2 | 7.1.2 |
| Packages | instance requirements | the instance's pinned pure-Python packages (`workspace/env_freeze.txt`) |

**Shared-resource inspection** (test sources, fixtures, checkov package):
- no file writes, temp files, `chdir`, sockets, network or databases;
- disjoint fixture directories;
- the only shared mutable state is `.pytest_cache` and `__pycache__`.

**Isolation, applied identically to both conditions:**
- `-p no:cacheprovider`, which removes the shared `.pytest_cache` without changing which tests run;
- a per-process `--junitxml` file;
- the same venv, working directory and environment;
- a bytecode cache warmed before measurement;
- `caffeinate -i` (verified).

**Commands:**
- A: `pytest tests/cloudformation/checks/resource/aws/ --maxfail=3 -x`
- B: `pytest tests/terraform/checks/resource/aws/ --maxfail=3 -x`

Both carry the two isolation flags above. In the original trace: A collected 14 tests and B collected 113.

**Plan:** `config/execution_plans/coding-o54347-p054.json`, committed in `c8b996d` before measurement. One warm-up per condition, then 5 measured rounds with alternating order. 300 s per-command timeout. No retries. Runner: `pilot/exec_bench.py`.

**Outputs:** `external/audit/execution_experiment/coding-o54347-p054/runs/`, containing `attempts.jsonl`, `environment.json`, and per-attempt stdout, stderr and junit XML.

## Results (all 12 attempts preserved; none failed or timed out)

| Attempt | Condition | Total (s) | A (s) | B (s) | Harness overhead (ms) |
|---|---|---|---|---|---|
| warm-up | sequential | 0.794 | 0.512 | 0.281 | 0.8 |
| warm-up | concurrent | 0.415 | 0.415 | 0.257 | 0.6 |
| m1 | sequential | 0.696 | 0.427 | 0.267 | 1.1 |
| m1 | concurrent | 0.418 | 0.417 | 0.258 | 0.6 |
| m2 | concurrent | 0.417 | 0.416 | 0.257 | 0.6 |
| m2 | sequential | 0.692 | 0.427 | 0.264 | 0.9 |
| m3 | sequential | 0.683 | 0.419 | 0.263 | 1.0 |
| m3 | concurrent | 0.413 | 0.413 | 0.257 | 0.5 |
| m4 | concurrent | 0.417 | 0.416 | 0.257 | 0.6 |
| m4 | sequential | 0.686 | 0.422 | 0.263 | 0.9 |
| m5 | sequential | 0.689 | 0.425 | 0.262 | 1.1 |
| m5 | concurrent | 0.413 | 0.412 | 0.257 | 0.5 |

- **Median total time:** sequential **0.689 s**; concurrent **0.417 s**. Speedup **1.65×**, saving **≈ 0.27 s per pair**.
- **No contention slowdown:** median per-command durations were A 0.425 s vs 0.416 s and B 0.263 s vs 0.257 s (sequential vs concurrent). CPU time per command was unchanged (A ≈ 0.42 s, B ≈ 0.26 s).
- **Concurrent total ≈ the longer command:** the saving is essentially B's whole duration. The ideal limit (A+B)/max(A,B) for these durations is ≈ 1.62×; the observed 1.65× is within run-to-run variation of that bound.
- **Equivalent work:** in every attempt, both conditions ran the same tests with the same outcomes. A ran 14/14 passed; B ran 113/113 passed; per-test outcome hashes were identical across all 12 attempts. All exit codes were 0. `git status` showed no changes from any run.
- **Variability:** within a condition, totals vary by ≤ 13 ms. With 5 repetitions no tail-latency claim is made.

## Interpretation, kept narrow

- **Technically appropriate:** with the isolation above, the two test suites overlap safely and do identical work. Running them as two processes cuts this pair's tool time from ~0.69 s to ~0.42 s.
- **Small in absolute terms:** about a quarter of a second. Whether that matters end to end depends on model latency per agent turn, which this source does not record, so no agent-level speedup is claimed.
- **The adaptation is a further caveat:** in the original 3.7/x86 container, durations and contention may differ.
- **Not a test of the original agent's opportunity:** in its environment (OpenHands, one shell, "one command at a time"), running both together would have needed a second process. The opportunity-A status of this pair in the trace remains uncertain.
