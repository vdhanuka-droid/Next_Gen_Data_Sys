"""Offline checks of the annotation-stage tooling (sampling, validation, weighting, guards)."""

import json

import pytest

from pilot import audit_stage as st


def _trace(tid, n_calls):
    calls = [{"call_id": f"{tid}c{i}", "tool_name": "search", "arguments": {"query": f"q{i}"}, "tool_kind": "read",
              "issued_event": 2 * i + 1, "result_event": 2 * i + 2, "response_index": i, "output": "r",
              "batch_evidence": "inferred"} for i in range(n_calls)]
    events = [{"idx": 0, "role": "user", "text": "task"}]
    for c in calls:
        events += [{"idx": c["issued_event"], "role": "assistant_tool_call", "call_ids": [c["call_id"]]},
                   {"idx": c["result_event"], "role": "tool", "call_id": c["call_id"], "text": "r"}]
    return {"trace_id": tid, "workload": "research", "tool_calls": calls, "events": events}


CFG = {"seed": 1, "pairs_per_trace": 5, "calibration_traces_per_workload": 2}


def test_manifest_is_deterministic_with_inclusion_probabilities_and_short_traces():
    traces = {"research": [_trace(f"t{i}", n) for i, n in enumerate([20, 11, 4, 30])]}
    m1, m2 = st.build_manifest(traces, CFG), st.build_manifest(traces, CFG)
    assert m1 == m2
    rows = {r["trace_id"]: r for r in m1["workloads"]["research"]["traces"]}
    assert rows["t0"]["k_sampled"] == 5 and rows["t0"]["inclusion_probability"] == 5 / 19
    assert rows["t2"]["n_eligible_pairs"] == 3 and rows["t2"]["k_sampled"] == 3
    assert rows["t2"]["short_trace_all_pairs_included"] and rows["t2"]["inclusion_probability"] == 1.0
    assert len(set(rows["t3"]["sampled_pair_indices_draw_order"])) == 5  # without replacement
    assert sum(r["stage"] == "calibration" for r in rows.values()) == 2


BASE = {"pair_id": "p", "workload": "coding", "call_a_event": "4", "launch_event_assessed": "4", "rater_id": "r1",
        "rubric_version": "audit-v0.2", "label_source": "human", "rationale": "x",
        "args_prereqs_available_at_launch": "Y", "information_dependency": "N", "state_dependency": "N",
        "calls_justified": "Y", "calls_required": "Y", "duplicate_or_erroneous": "NONE",
        "conditional_necessity": "N", "env_permission": "PERMITTED", "env_concurrency_support": "BLOCKED",
        "already_batched_assessment": "N", "uncertainty": "LOW", "classification": "OPPORTUNITY_A"}


def test_validation_rules():
    v = lambda **kw: st.validate_rows([{**BASE, **kw}], "calibration")  # noqa: E731
    assert v() == []
    assert v(information_dependency="UNCERTAIN")                       # missing evidence -> UNCERTAIN
    assert v(information_dependency="UNCERTAIN", classification="UNCERTAIN") == []
    assert v(classification="OPPORTUNITY_B", conditional_necessity="Y") == []
    assert v(classification="OPPORTUNITY_B", conditional_necessity="Y", args_prereqs_available_at_launch="N")
    assert v(duplicate_or_erroneous="B")                                 # duplicates never A
    assert v(workload="research", already_batched_assessment="N")        # inferred batching not verifiable
    assert v(workload="research", already_batched_assessment="NOT_VERIFIABLE") == []
    assert v(launch_event_assessed="NONE")
    assert v(label_source="llm")
    assert st.validate_rows([BASE], "main")                              # wrong rubric version for main


def test_weighted_rates_distinguish_trace_and_pair_weighting():
    manifest = [{"trace_id": "a", "n_eligible_pairs": 10, "k_sampled": 5},
                {"trace_id": "b", "n_eligible_pairs": 90, "k_sampled": 5}]
    rows = ([{"trace_id": "a", "final_classification": "OPPORTUNITY_A"}] * 5
            + [{"trace_id": "b", "final_classification": "NOT_OPPORTUNITY"}] * 5)
    r = st.weighted_rates(rows, manifest, "OPPORTUNITY_A")
    assert r["trace_weighted_rate"] == 0.5
    assert r["pair_weighted_rate"] == pytest.approx(0.1)   # 10 of 100 eligible pairs; unweighted sample would say 0.5
    with pytest.raises(ValueError):
        st.weighted_rates(rows[:4], manifest, "OPPORTUNITY_A")


def test_guards_refuse_estimates_and_premature_adjudication(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STAGE_DIR", tmp_path / "stage")
    monkeypatch.setattr(st, "RUBRIC_DIR", tmp_path / "rubric")
    args = type("A", (), {"stage": "main"})()
    with pytest.raises(SystemExit, match="FROZEN"):
        st.cmd_estimate(args)
    (tmp_path / "rubric").mkdir()
    (tmp_path / "rubric" / "audit_rubric_v1.0.md").write_text("Status: FROZEN")
    with pytest.raises(SystemExit, match="no human labels"):
        st.cmd_estimate(args)
    with pytest.raises(SystemExit, match="agreement first"):
        st.cmd_consensus(args)
    with pytest.raises(SystemExit, match="main-stage"):
        st.cmd_estimate(type("A", (), {"stage": "calibration"})())


def test_consensus_check_applies_opportunity_definitions():
    row = {"pair_id": "p", "workload": "coding", "adjudicators": "x+y", "final_classification": "OPPORTUNITY_A",
           **{f"final_{k}": BASE[k] for k in ("args_prereqs_available_at_launch", "information_dependency",
                                              "state_dependency", "calls_justified", "calls_required",
                                              "duplicate_or_erroneous", "conditional_necessity",
                                              "env_permission", "env_concurrency_support")}}
    assert st.check_consensus_rows([row]) == []
    assert st.check_consensus_rows([{**row, "final_calls_required": "N"}])
    assert st.check_consensus_rows([{**row, "adjudicators": ""}])


def test_real_manifest_matches_requested_sizes():
    m = json.loads(st.MANIFEST.read_text())
    for w in ("coding", "research"):
        wl = m["workloads"][w]
        assert wl["n_pairs_calibration"] == 10 and wl["n_pairs_main"] == 40
        for t in wl["traces"]:
            assert t["inclusion_probability"] == t["k_sampled"] / t["n_eligible_pairs"]
