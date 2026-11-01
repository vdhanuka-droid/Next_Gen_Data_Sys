"""End-to-end offline checks on a scripted (synthetic) tau2 run.

The scripted run goes through the real `tau2 run` CLI, Orchestrator, LLMAgent,
generate() and airline environment; only litellm.completion is replaced.
"""

import json
import shutil
from collections import Counter

import pytest

from pilot import annotate, estimate, normalize


@pytest.fixture(scope="module")
def events(scripted_run):
    run_dir, _ = scripted_run
    return [json.loads(line) for line in (run_dir / "pilot_timing_events.jsonl").read_text().splitlines()]


@pytest.fixture(scope="module")
def norm(scripted_run):
    run_dir, _ = scripted_run
    (path,) = normalize.normalize_run(run_dir)
    return json.loads(path.read_text())


def test_events_are_linked_and_monotonic(events, scripted_run):
    results = json.loads((scripted_run[0] / "results.json").read_text())
    sim = results["simulations"][0]
    dialogue = [e for e in events if e["phase"] == "dialogue"]
    assert {e["simulation_id"] for e in dialogue} == {sim["id"]}
    assert {e["task_id"] for e in dialogue} == {"0"}
    ts = [e["t_mono_ns"] for e in events]
    assert ts == sorted(ts)
    kinds = Counter(e["event"] for e in events)
    assert kinds["task_start"] == kinds["task_end"] == 1
    assert kinds["batch_submit"] == kinds["batch_end"] == 2
    assert kinds["tool_exec_start"] == kinds["tool_exec_end"] == 4
    roles = Counter(e["role"] for e in events if e["event"] == "model_request_end")
    assert roles == {"agent": 3, "user_simulator": 2}
    # tool-call ids in the event log are exactly those in the saved trajectory
    traj_ids = [c["id"] for m in sim["messages"] for c in (m.get("tool_calls") or [])]
    assert [e["call_id"] for e in events if e["event"] == "tool_exec_start"] == traj_ids


def test_normalized_calls_results_and_errors(norm):
    calls = norm["tool_calls"]
    assert [c["call_id"] for c in calls] == ["call_0_0", "call_1_0", "call_1_1", "call_1_2"]
    assert all(c["result_event_index"] is not None for c in calls)
    by_id = {c["call_id"]: c for c in calls}
    assert by_id["call_1_1"]["error"] is True and "NOPE00" in by_id["call_1_1"]["arguments"]["reservation_id"]
    assert by_id["call_1_0"]["error"] is False and "EHGLP3" in by_id["call_1_0"]["output"]
    assert by_id["call_1_2"]["error"] is False and "66EEUA" in by_id["call_1_2"]["output"]
    assert {c["tool_type"] for c in calls} == {"read"}
    assert [b["size"] for b in norm["batches"]] == [1, 3]
    assert all(c["timing"]["available"] for c in calls)
    assert norm["reward"] == 1.0
    assert norm["warnings"] == []
    # model calls joined by response id, never by order
    joins = {e["model_timing"]["join"] for e in norm["events"] if e.get("model_timing")}
    assert joins == {"model_response_id"}
    # user messages and agent text remain accessible around tool calls
    assert calls[0]["preceding_user_event_index"] == 1


def test_timing_summary_components(norm):
    t = norm["timing"]
    assert t["available"]
    assert t["n_agent_model_calls"] == 3 and t["n_user_sim_model_calls"] == 2
    parts = t["agent_model_s"] + t["user_sim_model_s"] + t["tool_exec_s"]
    assert 0 < parts <= t["task_wall_s"]
    assert t["other_s"] >= 0


def test_model_batching_is_not_concurrency(norm):
    bc = estimate.batch_concurrency(norm)
    multi = [b for b in bc if b["size"] > 1]
    assert len(multi) == 1
    assert multi[0]["executor_mode"] == "sequential_for_loop"
    assert multi[0]["executed_with_overlap"] is False
    calls = [c for c in norm["tool_calls"] if c["batch_size"] == 3]
    for prev, nxt in zip(calls, calls[1:]):
        assert nxt["timing"]["start_ns"] >= prev["timing"]["end_ns"]
        assert nxt["timing"]["queue_s"] >= prev["timing"]["exec_s"]


def test_missing_timing_is_marked_not_inferred(scripted_run, tmp_path):
    run_dir = tmp_path / "no_timing"
    run_dir.mkdir()
    shutil.copy(scripted_run[0] / "results.json", run_dir / "results.json")
    (path,) = normalize.normalize_run(run_dir)
    n = json.loads(path.read_text())
    assert n["timing"]["available"] is False
    assert all(not c["timing"]["available"] for c in n["tool_calls"])
    assert all(e.get("model_timing") is None for e in n["events"])
    assert any("no timing events" in w for w in n["warnings"])


def test_wrapper_is_passthrough_outside_dialogue():
    from tau2.data_model.message import ToolCall
    from tau2.registry import registry

    env = registry.get_env_constructor("airline")()
    msg = env.get_response(ToolCall(id="x", name="get_user_details",
                                    arguments={"user_id": "emma_kim_9957"}))
    assert not msg.error and "emma_kim_9957" in msg.content


# ------------------------------------------------------------ annotation + estimate

@pytest.fixture()
def phase_dirs(tmp_path, monkeypatch, norm, scripted_run):
    ad, rep = tmp_path / "annotations", tmp_path / "reports"
    monkeypatch.setattr(annotate, "ANNOT_DIR", ad)
    monkeypatch.setattr(estimate, "ANNOT_DIR", ad)
    monkeypatch.setattr(estimate, "REPORTS", rep)
    monkeypatch.setattr(annotate, "load_selection", lambda: {"calibration": ["0"], "main": []})
    assert annotate.main(["generate", "--phase", "calibration", "--rubric-version", "v0.1",
                          str(scripted_run[0])]) == 0
    return ad / "calibration", rep


def _fill(path, rater, labels):
    rows = annotate.read_csv(path)
    for r in rows:
        cls = labels[r["pair_id"][-3:]]
        r.update({
            "rater_id": rater, "label_source": "human", "launch_event": r["call_a_event"],
            "args_prereqs_available": "Y" if cls == "INDEPENDENT_REQUIRED" else "UNCERTAIN",
            "availability_evidence": "test", "information_dependency": "N" if cls == "INDEPENDENT_REQUIRED" else "UNCERTAIN",
            "conditional_necessity": "N" if cls == "INDEPENDENT_REQUIRED" else "UNCERTAIN",
            "classification": cls, "rationale": "test", "env_support": "BLOCKED",
            "env_evidence": "policy.md:11 + sequential executor", "online_identifiable": "Y",
        })
    annotate.write_csv(path, rows, annotate.STRUCT_COLS + annotate.RATER_COLS)


def test_generate_sheets_structure(phase_dirs):
    d, _ = phase_dirs
    a = annotate.read_csv(d / "rater_A.csv")
    b = annotate.read_csv(d / "rater_B.csv")
    assert [r["pair_id"] for r in a] == [r["pair_id"] for r in b]
    assert [r["eligibility"] for r in a] == ["eligible", "already_batched", "already_batched"]
    assert all(r["rater_id"] == "" and r["classification"] == "" for r in a)  # nothing pre-labeled
    sugg = annotate.read_csv(d / "suggestions_auto_NOT_HUMAN.csv")
    assert all("NOT a human annotation" in s["source"] for s in sugg)
    # get_user_details -> get_reservation_details(EHGLP3): id first visible in A's result
    assert sugg[0]["suggested_classification"] == "INFORMATION_DEPENDENCY"
    assert (d / "context").glob("*.md")


def test_validate_flags_bad_and_duplicate_raters(phase_dirs):
    d, _ = phase_dirs
    _fill(d / "rater_A.csv", "alice", {"p00": "INDEPENDENT_REQUIRED", "p01": "UNCERTAIN", "p02": "INDEPENDENT_REQUIRED"})
    _fill(d / "rater_B.csv", "alice", {"p00": "INDEPENDENT_REQUIRED", "p01": "UNCERTAIN", "p02": "INDEPENDENT_REQUIRED"})
    assert annotate.main(["validate", "--phase", "calibration"]) == 1  # same rater id
    _fill(d / "rater_B.csv", "bob", {"p00": "INDEPENDENT_REQUIRED", "p01": "UNCERTAIN", "p02": "INDEPENDENT_REQUIRED"})
    assert annotate.main(["validate", "--phase", "calibration"]) == 0
    rows = annotate.read_csv(d / "rater_B.csv")
    rows[0]["information_dependency"] = "Y"   # contradicts INDEPENDENT_REQUIRED
    rows[1]["launch_event"] = "99"             # after A's issue event
    rows[2]["label_source"] = "llm"            # not a human label
    annotate.write_csv(d / "rater_B.csv", rows, annotate.STRUCT_COLS + annotate.RATER_COLS)
    errs = annotate.validate_sheet(rows, "v0.1")
    assert any("INDEPENDENT_REQUIRED requires" in e for e in errs)
    assert any("launch_event 99" in e for e in errs)
    assert any("label_source='llm'" in e for e in errs)


def test_refuses_to_overwrite_labels(phase_dirs, scripted_run):
    d, _ = phase_dirs
    _fill(d / "rater_A.csv", "alice", {"p00": "UNCERTAIN", "p01": "UNCERTAIN", "p02": "UNCERTAIN"})
    with pytest.raises(SystemExit, match="already contains labels"):
        annotate.main(["generate", "--phase", "calibration", "--rubric-version", "v0.1", str(scripted_run[0])])


def test_main_phase_requires_frozen_rubric(phase_dirs, scripted_run):
    with pytest.raises(SystemExit, match="FROZEN"):
        annotate.main(["generate", "--phase", "main", "--rubric-version", "v0.1", str(scripted_run[0])])


def test_agreement_kappa():
    assert annotate.cohen_kappa(list("aabb"), list("aabb")) == 1.0
    assert annotate.cohen_kappa(list("aabb"), list("abab")) == 0.0


def test_estimate_end_to_end_uncertain_and_nonoverlap(phase_dirs, norm):
    d, rep = phase_dirs
    labels = {"p00": "INDEPENDENT_REQUIRED", "p01": "UNCERTAIN", "p02": "INDEPENDENT_REQUIRED"}
    _fill(d / "rater_A.csv", "alice", labels)
    _fill(d / "rater_B.csv", "bob", labels)
    annotate.main(["consensus", "--phase", "calibration"])
    rows = annotate.read_csv(d / "consensus_template.csv")
    for r in rows:
        r["final_classification"] = r["A_classification"]
        r["final_env_support"] = "BLOCKED"
        r["final_launch_event"] = r["A_launch_event"]
        r["final_online_identifiable"] = "Y"
    annotate.write_csv(d / "consensus.csv", rows, annotate.CONSENSUS_COLS)
    assert estimate.main(["--phase", "calibration", "--synthetic-latency-ms", "1000"]) == 0
    out = json.loads((rep / "calibration_opportunity_summary.json").read_text())
    pr, sv = out["opportunity"]["pairs"], out["opportunity"]["savings"]
    assert pr["eligible"] == 1 and pr["already_batched"] == 2
    assert pr["opportunity_A_rate"] == 1.0
    assert pr["already_batched_labels"] == {"UNCERTAIN": 1, "INDEPENDENT_REQUIRED": 1}
    # greedy: (call_0_0, call_1_0) then (call_1_1, call_1_2); no call used twice
    assert [g["call_ids"] for g in sv["groups"]] == [["call_0_0", "call_1_0"], ["call_1_1", "call_1_2"]]
    assert sv["idealized_tool_time_saving_s_by_concurrency_limit"]["1"] == 0.0
    d_ = {c["call_id"]: c["timing"]["exec_s"] for c in norm["tool_calls"]}
    expected = min(d_["call_0_0"], d_["call_1_0"]) + min(d_["call_1_1"], d_["call_1_2"])
    got = sv["idealized_tool_time_saving_s_by_concurrency_limit"]["unlimited"]
    assert got == pytest.approx(expected, rel=0.05)
    synth = out["opportunity"]["synthetic_sensitivity_NOT_MEASURED"]["saving_s_by_limit"]["1000ms_per_call"]
    assert synth == {"1": 0.0, "2": 2.0, "unlimited": 2.0}
    assert out["sanity_example"]["conservative_estimator_s"] == 1.0
