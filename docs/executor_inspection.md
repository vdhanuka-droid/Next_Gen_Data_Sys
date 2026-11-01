# Executor inspection: tau2-bench v2.0.0 (989d3285), text half-duplex, airline

All paths are relative to `vendor/tau2-bench/`. This inspection was made by reading the source and running an offline scripted check (`tests/test_pipeline.py`). Three concepts are kept separate:

| # | Concept | Supported? | Evidence |
|---|---|---|---|
| 1 | Multiple tool calls requested in **one model response** | **Yes, at the API/agent level. Discouraged by the prompt** | below |
| 2 | **Overlapping tool execution** within one task | **No. Sequential `for` loop** | below |
| 3 | Multiple **independent tasks** running concurrently | Yes (`--max-concurrency`, default 3; pilot uses 1) | below |

## 1. Multiple calls in one model response

- `src/tau2/utils/llm_utils.py:650` sets `tool_choice="auto"` whenever tools are passed. No `parallel_tool_calls` argument is sent anywhere in the text path. `parallel_tool_calls` appears only in `data_model/cascaded.py` (voice). The provider default therefore applies; OpenAI chat completions allows parallel calls by default.
- `llm_utils.py:703-711` converts **every** returned `tool_call` into a `ToolCall`, and `AssistantMessage.tool_calls` is a list. Multi-call responses are preserved in the trajectory.
- `orchestrator.py:338` executes all of them, and `_wrap_tool_results` returns a `MultiToolMessage` whose results go back to the model as separate tool messages.
- **Prompt and policy discourage it:**
  - `agent/llm_agent.py:26-29` (agent instruction): "In each turn you can either: Send a message to the user. **Make a tool call.** You cannot do both at the same time." This uses the singular, and it is ambiguous.
  - `data/tau2/domains/airline/policy.md:11` (inside the system prompt): "**You should only make one tool call at a time**, and if you make a tool call, you should not respond to the user simultaneously." The same sentence appears in `retail/policy.md:20` and `telecom/main_policy.md:9`.
  - So under the baseline prompt, issuing calls one at a time is **policy-compliant behavior**. A sequential trace is not evidence that the agent "failed" to exploit concurrency. It is evidence of a *missed opportunity relative to a policy and executor that permitted it*.
- **Restriction:** `orchestrator.py:891-911`. If an agent with domain-configured stop tools (`additional_stop_tool_names`, set only for `intake`'s `end_call`, `runner/build.py:156`) bundles a stop tool with other calls, **all** calls are rejected (`execution_status="rejected"`). This is inactive for airline.

## 2. Actual execution of a batch: sequential

```python
# src/tau2/orchestrator/orchestrator.py:327-343
def _execute_tool_calls(self, tool_calls):
    tool_results = []
    for tool_call in tool_calls:
        tool_result = self.environment.get_response(tool_call)
        ...
```

- `Environment.get_response` (`environment/environment.py:473`) calls the tool synchronously and then `sync_tools()`. It has no locks, threads or async code. The airline DB is an in-memory Pydantic model mutated in place, so the environment makes **no thread-safety guarantees**. A concurrent executor would have to restrict itself to calls validated as safe, e.g. reads with no intervening write.
- The scripted offline run confirms this: a 3-call model response executed with each call starting after the previous one ended (`tests/test_pipeline.py::test_model_batching_is_not_concurrency`).
- **Environment limitation:** every pair is `BLOCKED` for real overlap in this configuration (policy + executor). Opportunity estimates are therefore *hindsight / counterfactual*: what an executor and policy that allowed overlap could save.
- Tool cost: airline tools are local Python functions over the in-memory DB. The offline run measured about 0.1 ms per successful call and about 4 ms for a call that raised (`NOPE00`). Model calls take seconds over the network. Tool time is therefore expected to be a tiny share of task time. The live traces must confirm this, but it is a structural property of this benchmark, not a tuning artifact.

## 3. Task-level concurrency

- `runner/batch.py:1138`: `ThreadPoolExecutor(max_workers=config.max_concurrency)`. Each worker runs a **separate simulation** with its own environment instance. This is concurrency *between conversations*, not *within* one. The default is 3 (`config.py:9`).
- `--workers N` would spawn subprocesses (`runner/controller.py`). The pilot never sets it, so everything runs in-process and the runtime instrumentation applies.
- The pilot fixes `--max-concurrency 1` so that sibling simulations do not distort per-task timing (rate limits, CPU).

## 4. What upstream records about time (and what it does not)

| Quantity | Upstream | Pilot instrumentation |
|---|---|---|
| Model call duration | `AssistantMessage.generation_time_seconds` (`llm_utils.py:675-687`, perf_counter around `completion`). It is **not** copied to `UserMessage` for the user simulator | `model_request_start/end` for agent and user simulator, monotonic |
| Tool execution start/end | **None.** `ToolMessage.timestamp` is `default_factory=get_now` (`message.py:576`), set when the result object is built *after* the call returns | `tool_exec_start/end` per call, `batch_submit/end` per batch |
| Message timestamps | Wall-clock ISO strings, used only for sorting | Not used for durations |
| Task duration | `SimulationRun.duration` (perf_counter, `orchestrator.py:288,809`) | `task_start/end` around `Orchestrator.run` (the denominator) |
| Evaluation | not timed | `evaluation_start/end` |

## 5. How the instrumentation hooks in (`pilot/instrument.py`)

It is runtime wrapping only, and each wrapper calls the original unchanged. `vendor/` is not edited (`git status` is clean):

- `Orchestrator.run` → `task_start` / `task_end`
- `Orchestrator._execute_tool_calls` → `batch_submit` (with call ids and model response id) / `batch_end`
- `Environment.get_response` → `tool_exec_start` / `tool_exec_end`, only while inside a dialogue batch (initialization and evaluator replays are ignored)
- `llm_utils._generate_once` → `model_request_start` / `model_request_end` (role from `call_name`: `agent_response` / `user_simulator_response`)
- `runner.simulation.evaluate_simulation` → `evaluation_start` / `evaluation_end`

Behavior preservation is checked by: upstream `tests/test_orchestrator.py`, `test_agent.py` and `test_environment.py` pass (22 passed, 6 live-API skipped), and the scripted run reproduces the expected trajectory with reward 1.0.
