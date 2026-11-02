"""Offline checks of the end-to-end agent harness with a fake model and fake tools."""

import json
import time

from pilot import e2e_agent as e2e

PLAN = {"system_prompts": {"base": "base", "single_call_instruction": "one", "batching_instruction": "batch"},
        "task": {"user_request": "run both"}, "limits": {"max_model_requests_per_trial": 8}}
BENCH = {"repository": {"workspace": "."}}


class FakeModel:
    def __init__(self, script):
        self.script, self.seen = list(script), []

    def chat(self, messages, tools=None):
        self.seen.append([m["role"] for m in messages])
        if tools is None:
            return {"message": {"content": "ready"}}, 0.0, 0.0
        calls, content = self.script.pop(0)
        msg = {"content": content, "tool_calls": [{"function": {"name": n, "arguments": {}}} for n in calls]}
        t = time.perf_counter()
        return {"message": msg, "eval_count": 5, "prompt_eval_count": 10}, t, t


def fake_runner(*_):
    def run(name, tag):
        s = time.perf_counter()
        time.sleep(0.2)
        suite = e2e.SUITE[name][0]
        r = {"suite": suite, "exit_code": 0, "tests_collected": 14 if suite == "cloudformation" else 113,
             "passed": 14 if suite == "cloudformation" else 113, "failed": 0, "errors": 0, "skipped": 0}
        return {"tool": name, "call_tag": tag, "start_s": s, "end_s": time.perf_counter(), "result": r}
    return run


def _trial(monkeypatch, tmp_path, cond, script):
    monkeypatch.setattr(e2e, "make_tool_runner", fake_runner)
    monkeypatch.setattr(e2e, "git_status", lambda repo: [])
    tid = f"t_{cond}_{len(list((tmp_path / 'runs_e2e').glob('*'))) if (tmp_path / 'runs_e2e').exists() else 0}"
    return e2e.run_trial(PLAN, BENCH, tmp_path, tid, cond, True, FakeModel(script))


FINAL = "CloudFormation: 14 tests ran, 14 passed, 0 failed. Terraform: 113 ran, 113 passed, 0 failed."


def test_concurrent_executor_overlaps_only_batched_calls(monkeypatch, tmp_path):
    both = ["run_cloudformation_tests", "run_terraform_tests"]
    c = _trial(monkeypatch, tmp_path, "C", [(both, ""), ([], FINAL)])
    assert c["batched_both_in_one_response"] and c["tool_overlap_s"] > 0.15 and c["success_auto"]
    b = _trial(monkeypatch, tmp_path, "B", [(both, ""), ([], FINAL)])
    assert b["tool_overlap_s"] == 0 and b["executor"] == "sequential"
    a = _trial(monkeypatch, tmp_path, "A", [(both[:1], ""), (both[1:], ""), ([], FINAL)])
    assert a["tool_calls_per_response"] == [1, 1, 0] and not a["batched_both_in_one_response"]


def test_requests_executed_as_issued_and_inaccurate_answers_fail(monkeypatch, tmp_path):
    only_one = _trial(monkeypatch, tmp_path, "C", [(["run_terraform_tests"], ""), ([], FINAL)])
    assert not only_one["both_suites_ran"] and not only_one["success_auto"]  # nothing forced
    wrong = _trial(monkeypatch, tmp_path, "C", [(["run_cloudformation_tests", "run_terraform_tests"], ""),
                                                ([], "CloudFormation passed. Terraform: 3 tests failed.")])
    assert wrong["both_suites_ran"] and not wrong["success_auto"]
    assert json.loads(json.dumps(wrong, default=str))["accuracy_auto"]["claims_failures_falsely"]
