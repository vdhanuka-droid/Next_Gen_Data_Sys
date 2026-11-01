"""Offline checks of the local (Ollama) profile: guard, raw capture, scoring status."""

import json

import httpx
import pytest

from pilot import PROJECT_ROOT, collect, local_llm
from pilot.normalize import scoring_status

LOCAL = json.loads((PROJECT_ROOT / "config" / "baseline_local.json").read_text())
OPENAI = json.loads((PROJECT_ROOT / "config" / "baseline.json").read_text())


@pytest.fixture()
def guard(tmp_path):
    import tau2.utils.llm_utils as llm_utils
    from litellm.llms.ollama.chat.transformation import OllamaChatConfig

    saved = (llm_utils.completion, OllamaChatConfig.transform_response, local_llm._installed)
    local_llm._installed = False
    local_llm.install_guard(LOCAL["local"], tmp_path / "raw.jsonl")
    yield tmp_path / "raw.jsonl"
    llm_utils.completion, OllamaChatConfig.transform_response, local_llm._installed = saved


def test_profiles_are_separate_and_consistent():
    assert OPENAI["agent_llm"] == "gpt-4.1-2025-04-14" and "communicate_judge" not in OPENAI
    roles = [LOCAL["agent_llm_args"], LOCAL["user_llm_args"], LOCAL["communicate_judge"]["model_args"]]
    assert all(r == roles[0] for r in roles)  # same model settings for every role
    assert {LOCAL["agent_llm"], LOCAL["user_llm"], LOCAL["communicate_judge"]["model"]} == {"ollama_chat/qwen3:8b"}
    for k in ("domain", "agent", "user", "seed", "max_concurrency", "max_retries", "max_steps", "max_errors"):
        assert LOCAL[k] == OPENAI[k]
    args = collect.tau2_args(LOCAL, "llm_agent", "34", PROJECT_ROOT / "runs" / "x")
    judge = json.loads(args[args.index("--communicate-judge") + 1])
    assert judge["model"] == "ollama_chat/qwen3:8b"
    assert "--communicate-judge" not in collect.tau2_args(OPENAI, "llm_agent", "34", PROJECT_ROOT / "runs" / "x")


def test_guard_blocks_hidden_remote_models(guard):
    import tau2.utils.llm_utils as llm_utils

    msgs = [{"role": "user", "content": "hi"}]
    ok_args = dict(LOCAL["agent_llm_args"])
    for model in ("gpt-5.5", "gpt-5.4-mini-2026-03-17", "openai/gpt-4.1", "claude-opus-4-5"):
        with pytest.raises(local_llm.LocalOnlyViolation):
            llm_utils.completion(model=model, messages=msgs, **ok_args)
    with pytest.raises(local_llm.LocalOnlyViolation, match="api_base"):
        llm_utils.completion(model="ollama_chat/qwen3:8b", messages=msgs,
                             **{**ok_args, "api_base": "https://example.com"})
    with pytest.raises(local_llm.ContextOverflowRisk):
        llm_utils.completion(model="ollama_chat/qwen3:8b",
                             messages=[{"role": "user", "content": "word " * 30000}], **ok_args)


def _transform(body: dict, request: dict):
    from unittest.mock import MagicMock

    import litellm
    from litellm.llms.ollama.chat.transformation import OllamaChatConfig

    raw = httpx.Response(200, json=body, request=httpx.Request("POST", "http://127.0.0.1:11434/api/chat"))
    return OllamaChatConfig().transform_response(
        model="qwen3:8b", raw_response=raw, model_response=litellm.ModelResponse(),
        logging_obj=MagicMock(), request_data=request, messages=[], optional_params={},
        litellm_params={}, encoding=None)


def test_raw_capture_keeps_multi_call_and_flags_without_repair(guard):
    req = {"model": "qwen3:8b", "messages": [], "options": {"num_ctx": 24576}}
    two = {"message": {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "get_weather", "arguments": {"city": "Paris"}}},
        {"function": {"name": "get_local_time", "arguments": {"city": "Tokyo"}}}]},
        "done_reason": "stop", "prompt_eval_count": 300, "eval_count": 40}
    out = _transform(two, req)
    assert len(out.choices[0].message.tool_calls) == 2
    markup = {"message": {"role": "assistant", "content": '<tool_call>{"name": "get_weather"'},
              "done_reason": "length", "prompt_eval_count": 24500, "eval_count": 100}
    out2 = _transform(markup, req)
    assert not out2.choices[0].message.tool_calls  # malformed call stays text; not repaired
    recs = local_llm.load_raw(guard)
    assert [len(json.loads(r["raw_response_text"])["message"].get("tool_calls", [])) for r in recs] == [2, 0]
    assert recs[0]["flags"] == [] and recs[0]["model_response_id"] == out.id
    assert set(recs[1]["flags"]) == {"output_truncated_num_predict", "context_full_possible_truncation",
                                     "tool_call_markup_in_text_not_structured"}


def test_scoring_status_never_turns_skips_into_passes():
    assert scoring_status(None)["status"] == "unscored"
    base = {"reward": 1.0, "reward_breakdown": {"DB": 1.0, "COMMUNICATE": 1.0}}
    judge = {"communicate": {"communicate_scoring": {"judge": {"model": "ollama_chat/qwen3:8b"}}}}
    assert scoring_status({**base, "info": judge, "communicate_checks": []})["status"] == "scored_no_judge_call"
    s = scoring_status({**base, "info": judge, "communicate_checks": [{"info": "327", "met": True}]})
    assert s["status"] == "scored_local_judge_unvalidated"
    up = {"communicate": {"communicate_scoring": {"judge": {"model": "gpt-5.5"}}}}
    assert scoring_status({**base, "info": up, "communicate_checks": [{"info": "x", "met": True}]})["status"] \
        == "scored_upstream_judge"


def test_three_conditions_differ_only_in_policy_clause_and_hint():
    from tau2.registry import registry

    from pilot import agents

    agents.register()
    env = registry.get_env_constructor("airline")()
    prompts = {}
    for arm in ("original", "batching_permitted", "batching_encouraged"):
        a = registry.get_agent_factory(collect.ARMS[arm])(
            tools=env.get_tools(), domain_policy=env.get_policy(), llm="x", llm_args={})
        prompts[arm] = a.system_prompt
    o, p, e = prompts["original"], prompts["batching_permitted"], prompts["batching_encouraged"]
    assert agents.POLICY_ONE_CALL_SENTENCE in o and agents.PARALLEL_HINT not in o
    assert agents.POLICY_ONE_CALL_SENTENCE not in p and agents.PARALLEL_HINT not in p
    assert p == o.replace(agents.POLICY_ONE_CALL_SENTENCE, agents.POLICY_RELAXED_SENTENCE)
    assert agents.POLICY_ONE_CALL_SENTENCE not in e and agents.PARALLEL_HINT in e


def test_sleep_suspension_detected_from_wall_vs_monotonic():
    from pilot.normalize import _suspended_s

    s = 10**9
    assert _suspended_s(0, 30 * s, 0, 30 * s) == 0.0
    assert _suspended_s(0, 22 * s, 0, 584 * s) == 562.0  # wall advanced, monotonic paused
    assert _suspended_s(None, 1, 0, 1) is None


def test_suspended_trace_is_latency_ineligible(scripted_run, tmp_path):
    import shutil

    from pilot import normalize

    run_dir = tmp_path / "slept"
    shutil.copytree(scripted_run[0], run_dir, ignore=shutil.ignore_patterns("normalized"))
    ev = [json.loads(x) for x in (run_dir / "pilot_timing_events.jsonl").read_text().splitlines()]
    i = next(k for k, e in enumerate(ev) if e["event"] == "model_request_end")
    for e in ev[i:]:
        e["t_wall_ns"] += 600 * 10**9  # wall clock jumps 10 min, monotonic does not
    (run_dir / "pilot_timing_events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))
    (path,) = normalize.normalize_run(run_dir)
    t = json.loads(path.read_text())["timing"]
    assert t["latency_eligible"] is False and t["system_suspended_s"] >= 599
    (ok,) = normalize.normalize_run(scripted_run[0])
    assert json.loads(ok.read_text())["timing"]["latency_eligible"] is True


def test_diagnostic_attempts_are_numbered_and_plans_validated(tmp_path):
    att = tmp_path / "attempts.jsonl"
    assert collect.attempt_number("diagnostic", "batching_permitted", "37", att) == 1
    att.write_text("".join(json.dumps({"phase": "diagnostic", "arm": a, "task_id": "37", "status": s}) + "\n"
                           for a, s in [("batching_permitted", "ok"), ("batching_permitted", "infrastructure_failure"),
                                        ("batching_encouraged", "ok")]))
    assert collect.attempt_number("diagnostic", "batching_permitted", "37", att) == 3  # failures count too
    with pytest.raises(SystemExit, match="EXAMPLE"):
        collect.load_plan("config/diagnostic_plans/EXAMPLE_not_scheduled.json")
