import pytest

from pilot.llm_judge import check_revised_output, context_through_b, revised_card

CTX = """# t

- source: {"x": 1}
- outcome: {"resolved": 0}
- gold answer (for outcome review only; hidden from the agent): SECRET

### [0] user

task

### [1] assistant (response 0)

run a

**call ca** `execute_bash`:
```json
{"command": "pytest a"}
```

### [2] tool result for ca
ok

### [3] assistant (response 1)

All passed, now b

**call cb** `execute_bash`:
```json
{"command": "pytest b"}
```

### [4] tool result for cb
RESULT_B

### [5] assistant (response 2)
later
"""


def test_history_includes_b_message_excludes_result_outcome_and_later():
    h = context_through_b(CTX, 3, "cb")
    assert "All passed, now b" in h and '"pytest b"' in h
    assert "RESULT_B" not in h and "later" not in h and "### [4]" not in h
    assert "SECRET" not in h and "outcome" not in h and "source" in h


def test_history_refuses_wrong_call():
    with pytest.raises(ValueError):
        context_through_b(CTX, 3, "zz")


def test_card_drops_b_result():
    card = "# c\n## Call B\nArguments:\n```\nx\n```\nResult (shown for completeness; ...):\n```\nRESULT_B\n```\n"
    out = revised_card(card)
    assert "RESULT_B" not in out and "Arguments" in out


ROW = {"pair_id": "p", "workload": "coding", "call_a_event": "1", "call_b_event": "3"}


def _lab(**kw):
    lab = {"pair_id": "p", "launch_event_assessed": 1, "args_prereqs_available_at_launch": "Y",
           "information_dependency": "N", "state_dependency": "N", "calls_justified": "Y", "calls_required": "Y",
           "duplicate_or_erroneous": "NONE", "conditional_necessity": "N", "env_permission": "PERMITTED",
           "env_concurrency_support": "BLOCKED", "already_batched_assessment": "N", "uncertainty": "LOW",
           "classification": "OPPORTUNITY_A", "structural_independence": "INDEPENDENT",
           "task_creates_opportunity": "Y", "missing_context": "none", "rationale": "see [0] [1]",
           "cited_events": [0, 1]}
    for k in ["availability_evidence", "information_dependency_evidence", "conditional_necessity_evidence",
              "state_interactions", "justification_evidence", "executor_evidence", "task_naturalness_evidence"]:
        lab[k] = "path in [0]"
    lab.update(kw)
    return lab


def test_revised_valid_label_passes():
    assert check_revised_output(_lab(), ROW) == []


def test_revised_rejects_later_events_and_uncited_evidence():
    errs = check_revised_output(_lab(cited_events=[0, 4], state_interactions="none"), ROW)
    assert any("after B" in e for e in errs) and any("state_interactions" in e for e in errs)


def test_revised_availability_must_cite_pre_a_event():
    errs = check_revised_output(_lab(availability_evidence="only in B's message [3]"), ROW)
    assert any("R4" in e for e in errs)


def test_revised_structural_independence_consistency():
    errs = check_revised_output(_lab(information_dependency="UNCERTAIN", classification="UNCERTAIN"), ROW)
    assert any("must be UNCERTAIN" in e for e in errs)
