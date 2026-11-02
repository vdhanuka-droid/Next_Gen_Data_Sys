"""Offline checks of the LLM-judge plumbing (no model calls)."""

from pilot import llm_judge as lj

ROW = {"pair_id": "p", "workload": "research", "call_a_event": "10"}
GOOD = {"launch_event_assessed": "10", "args_prereqs_available_at_launch": "Y", "information_dependency": "N",
        "state_dependency": "N", "calls_justified": "Y", "calls_required": "Y", "duplicate_or_erroneous": "NONE",
        "conditional_necessity": "N", "env_permission": "PERMITTED", "env_concurrency_support": "BATCH_ONLY",
        "already_batched_assessment": "NOT_VERIFIABLE", "uncertainty": "LOW", "classification": "OPPORTUNITY_A",
        "rationale": "B's query was in the question [1] before A [10].", "cited_events": [1, 10]}


def test_output_checks_reject_without_repair():
    assert lj.check_output(GOOD, ROW) == []
    assert lj.check_output({**GOOD, "rationale": "no citations"}, ROW)
    assert lj.check_output({**GOOD, "already_batched_assessment": "N"}, ROW)
    assert lj.check_output({**GOOD, "information_dependency": "UNCERTAIN"}, ROW)
    assert lj.check_output({**GOOD, "launch_event_assessed": "NONE"}, ROW)
    assert lj.check_output({k: v for k, v in GOOD.items() if k != "uncertainty"}, ROW)


def test_context_excerpt_keeps_task_and_recent_tail():
    md = "# t\n### [0] system\nS\n### [1] user\nTASK\n### [2] a\n" + "x" * 5000 + "\nRECENT\n### [9] b\nAFTER"
    full, dropped = lj.context_excerpt(md, 9, 100000)
    assert dropped == 0 and "AFTER" not in full and "RECENT" in full
    short, dropped = lj.context_excerpt(md, 9, 1500)
    assert dropped > 0 and "TASK" in short and "RECENT" in short and "TRUNCATED" in short


def test_evaluation_reports_precision_recall_abstention():
    def m(pid, c, st="valid", info="N", cond="N"):
        return {"pair_id": pid, "output_status": st, "classification": c, "information_dependency": info,
                "conditional_necessity": cond, "args_prereqs_available_at_launch": "Y", "state_dependency": "N",
                "calls_required": "Y", "duplicate_or_erroneous": "NONE"}

    def r(pid, c, info="N", cond="N"):
        return {"pair_id": pid, "final_classification": c, "final_information_dependency": info,
                "final_conditional_necessity": cond, "final_args_prereqs_available_at_launch": "Y",
                "final_state_dependency": "N", "final_calls_required": "Y", "final_duplicate_or_erroneous": "NONE"}

    machine = [m("1", "OPPORTUNITY_A"), m("2", "OPPORTUNITY_A"), m("3", "UNCERTAIN"), m("4", "x", st="invalid"),
               m("5", "OPPORTUNITY_B", info="N", cond="Y")]
    ref = [r("1", "OPPORTUNITY_A"), r("2", "NOT_OPPORTUNITY", info="Y"), r("3", "OPPORTUNITY_A"),
           r("4", "NOT_OPPORTUNITY"), r("5", "NOT_OPPORTUNITY", info="Y", cond="Y")]
    e = lj.evaluate(machine, ref)
    assert e["OPPORTUNITY_A"]["precision"] == 0.5 and e["OPPORTUNITY_A"]["recall"] == 0.5
    assert e["OPPORTUNITY_A"]["false_positive_pairs"] == ["2"] and e["OPPORTUNITY_A"]["missed_pairs"] == ["3"]
    assert e["abstention"] == {"uncertain": 1, "invalid_output": 1, "rate": 0.4}
    assert e["conditional_vs_information_dependency"]["reference_info_dep_Y_predicted_B"] == ["5"]


def test_context_excerpt_refuses_to_leak_later_events():
    import pytest

    md = "### [0] system\nS\n### [1] user\nT\n**call x** (no heading)\n### [3] tool result\nR"
    with pytest.raises(ValueError, match="no heading"):
        lj.context_excerpt(md, 2, 10**9)  # B's event has no heading: never fall back to the whole trace
    ok, _ = lj.context_excerpt(md, 3, 10**9)
    assert "R" not in ok and "[3]" not in ok
