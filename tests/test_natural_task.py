import json
import subprocess
from pathlib import Path

import pytest

from pilot import natural_task as nt


@pytest.fixture
def ws(tmp_path):
    repo = tmp_path / "ws" / "repo"
    repo.mkdir(parents=True)
    (repo / "a.py").write_text("x = 1\n")
    (repo / ".gitignore").write_text("*.egg-info\n")
    for c in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(["git", *c], cwd=repo, check=True)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (tmp_path / "ws" / "venv" / "bin").mkdir(parents=True)
    plan = {"workspace": {"repo": str(repo), "venv": str(tmp_path / "ws" / "venv")}, "instance": {"base_commit": base}}
    return nt.Workspace(plan)


def _call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def test_calls_in_one_response_run_concurrently_and_keep_order(ws):
    recs = nt.execute_response(ws, [_call("execute_bash", command="sleep 0.5; echo one"),
                                    _call("execute_bash", command="sleep 0.5; echo two")], 0.0, 4)
    assert [r["content"].split("\n")[1] for r in recs] == ["one", "two"]
    assert nt.union_s(recs) < 0.9 and sum(r["duration_s"] for r in recs) > 0.9


def test_concurrency_limit_one_is_sequential(ws):
    recs = nt.execute_response(ws, [_call("execute_bash", command="sleep 0.3")] * 2, 0.0, 1)
    assert nt.union_s(recs) >= 0.55


def test_editor_and_bash_tools(ws):
    r = nt.execute_response(ws, [_call("str_replace_editor", command="create", path="b.py", file_text="y = 2\n")], 0.0, 4)
    assert not r[0]["error"] and r[0]["kind"] == "write"
    r = nt.execute_response(ws, [_call("str_replace_editor", command="str_replace", path="b.py", old_str="2", new_str="3"),
                                 _call("execute_bash", command="false")], 0.0, 4)
    assert not r[0]["error"] and r[1]["error"] and r[1]["exit_code"] == 1
    v = nt.execute_response(ws, [_call("str_replace_editor", command="view", path="b.py", view_range=[1, 1])], 0.0, 4)
    assert "y = 3" in v[0]["content"]
    bad = nt.execute_response(ws, [_call("str_replace_editor", command="str_replace", path="b.py", old_str="zz", new_str="")], 0.0, 4)
    assert bad[0]["error"]


def test_reset_restores_baseline(ws):
    baseline = ws.state()
    (ws.repo / "a.py").write_text("x = 2\n")
    (ws.repo / "new.py").write_text("")
    (ws.repo / "pkg.egg-info").mkdir()
    (ws.repo / "pkg.egg-info" / "PKG").write_text("")
    assert ws.reset(baseline) == []
    assert (ws.repo / "a.py").read_text() == "x = 1\n" and not (ws.repo / "new.py").exists()


def test_unnecessary_work_counts_repeats_without_intervening_write():
    mk = lambda t, a, k="read": {"tool": t, "args": a, "kind": k, "duration_s": 1.0, "error": False}  # noqa: E731
    recs = [mk("execute_bash", {"command": "ls"}, "execute_bash"), mk("execute_bash", {"command": "ls"}, "execute_bash"),
            mk("str_replace_editor", {"command": "create"}, "write"), mk("execute_bash", {"command": "ls"}, "execute_bash")]
    u = nt.unnecessary_work(recs)
    assert u["duplicate_calls"] == 1 and u["tool_s_total"] == 4.0


def test_junit_outcomes_maps_to_node_ids(tmp_path):
    p = tmp_path / "j.xml"
    p.write_text('<testsuites><testsuite><testcase classname="tests.unit.test_help.TestHelpPager" name="test_both"/>'
                 '<testcase classname="tests.unit.test_help.TestHelpPager" name="test_x"><failure/></testcase>'
                 '</testsuite></testsuites>')
    o = nt.junit_outcomes(p)
    assert o["tests/unit/test_help.py::TestHelpPager::test_both"] == "passed"
    assert o["tests/unit/test_help.py::TestHelpPager::test_x"] == "failure"


class FakeClient:
    def __init__(self, script):
        self.script = list(script)

    def chat(self, messages, tools=None):
        if tools is None:
            return {"total_duration": 0}, 0.0, 0.0
        msg = self.script.pop(0)
        return {"message": msg, "eval_count": 5, "prompt_eval_count": 50}, 0.0, 0.01


def test_run_trial_end_to_end_with_fake_model(ws, tmp_path, monkeypatch):
    task = tmp_path / "task.md"
    task.write_text("Fix /orig/repo please")
    import hashlib
    plan = {"task": {"user_message_file": str(task), "user_message_sha256": hashlib.sha256(task.read_bytes()).hexdigest(),
                     "original_repo_path": "/orig/repo"},
            "system_prompts": {"N": "sys"}, "limits": {"max_model_requests": 5}, "executor": {"concurrency_limit": 4},
            "model": {"settings": {"options": {"num_ctx": 32768}}}}
    monkeypatch.setattr(nt, "PROJECT_ROOT", Path("/"))
    monkeypatch.setattr(nt, "run_official_tests", lambda ws, inst, d, tag: {"resolved": True})
    client = FakeClient([
        {"content": "", "tool_calls": [_call("execute_bash", command="sleep 0.3"), _call("execute_bash", command="sleep 0.3")]},
        {"content": "", "tool_calls": [_call("str_replace_editor", command="str_replace", path="a.py", old_str="1", new_str="2")]},
        {"content": "", "tool_calls": [_call("finish", message="done")]},
    ])
    baseline = ws.state()
    rec = nt.run_trial(plan, ws, {}, client, tmp_path / "out", "t1", "N", True, baseline)
    assert rec["status"] == "finish" and rec["resolved"] and rec["n_model_requests"] == 3
    assert rec["tool_calls_per_response"] == [2, 1, 1] and rec["n_multi_call_responses"] == 1
    assert rec["tool_overlap_s"] > 0.2 and rec["n_tool_calls"] == 3
    assert rec["repo_reset_clean"] and (ws.repo / "a.py").read_text() == "x = 1\n"
    msgs = json.loads((tmp_path / "out" / "t1" / "messages.json").read_text())
    assert msgs[1]["content"] == f"Fix {ws.repo} please"


def test_conflicting_calls_keep_issue_order(ws):
    calls = [_call("str_replace_editor", command="create", path="c.py", file_text="v = 1\n"),
             _call("execute_bash", command="cat c.py"),
             _call("str_replace_editor", command="str_replace", path="c.py", old_str="1", new_str="2"),
             _call("str_replace_editor", command="view", path="c.py"),
             _call("execute_bash", command="sleep 0.2; echo free")]
    assert nt.ordering_deps(ws, calls) == [[], [0], [0, 1], [0, 2], [0, 2]]
    recs = nt.execute_response(ws, calls, 0.0, 4)
    assert "v = 1" in recs[1]["content"] and "v = 2" in recs[3]["content"]
    for j, r in enumerate(recs):
        assert all(recs[i]["end_s"] <= r["start_s"] for i in r["waited_for"])


def test_independent_reads_are_not_ordered(ws):
    calls = [_call("execute_bash", command="sleep 0.3"), _call("str_replace_editor", command="view", path="a.py"),
             _call("execute_bash", command="sleep 0.3")]
    assert nt.ordering_deps(ws, calls) == [[], [], []]


def test_agent_cannot_reach_hidden_material(ws, monkeypatch, tmp_path):
    root = tmp_path.resolve()
    (root / "hidden").mkdir()
    secret = root / "hidden" / "secret.txt"
    secret.write_text("gold")
    ws.hidden.append(root)  # root contains the workspace too: workspace stays allowed, the rest is hidden
    ws.sandbox = ws.sandbox.replace('(allow file-read*', f'(deny file-read* file-write* (subpath "{root}"))\n(allow file-read*', 1)
    r = nt.execute_response(ws, [_call("execute_bash", command=f"cat {secret}"),
                                 _call("str_replace_editor", command="view", path=str(secret)),
                                 _call("execute_bash", command="cat a.py")], 0.0, 4)
    assert "gold" not in r[0]["content"] and r[0]["error"]
    assert r[1].get("denied") and "gold" not in r[1]["content"]
    assert "x = 1" in r[2]["content"]


def test_venv_is_read_only_for_editor(ws):
    ws.hidden.append(ws.workspace)
    assert ws.allowed(ws.repo / "a.py", True) and not ws.allowed(ws.venv_bin / "python", True)
    assert ws.allowed(ws.venv_bin / "python", False)


def test_official_ids_cut_at_first_space_match_all_their_tests(ws, tmp_path, monkeypatch):
    t = ws.repo / "tests" / "test_x.py"
    t.parent.mkdir()
    t.write_text("import pytest\n@pytest.mark.parametrize('s', ['a b', 'a c', 'z'])\n"
                 "def test_p(s):\n    assert s != 'a c'\n")
    subprocess.run(["git", "add", "."], cwd=ws.repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"], cwd=ws.repo, check=True)
    import sys
    (ws.venv_bin / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (ws.venv_bin / "python").chmod(0o755)
    inst = {"test_patch": "", "FAIL_TO_PASS": ["tests/test_x.py::test_p[a"], "PASS_TO_PASS": ["tests/test_x.py::test_p[z]"]}
    monkeypatch.setattr(nt.subprocess, "run", _no_apply(nt.subprocess.run))
    r = nt.run_official_tests(ws, inst, tmp_path / "o", "t")
    assert r["fail_to_pass_passed"] == 0 and r["pass_to_pass_passed"] == 1 and not r["resolved"]


def _no_apply(real):
    def run(argv, *a, **k):
        if argv[:2] == ["git", "apply"] or argv[:3] == ["git", "apply", "-v"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real(argv, *a, **k)
    return run


def test_task_message_is_read_byte_exact(tmp_path, ws):
    import hashlib
    f = tmp_path / "m.md"
    f.write_bytes(b"line one\r\nat /orig/repo\r\n")
    plan = {"task": {"user_message_file": str(f), "user_message_sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                     "original_repo_path": "/orig/repo"}}
    assert nt.user_request(plan, ws) == f"line one\r\nat {ws.repo}\r\n"
