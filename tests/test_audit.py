"""Offline checks of the opportunity-audit tooling on small synthetic records (no network)."""

import base64
import hashlib
import json

from pilot import audit


def _enc(text: str) -> str:
    raw = text.encode()
    k = hashlib.sha256(audit.BROWSECOMP_CANARY.encode()).digest()
    key = k * (len(raw) // len(k)) + k[: len(raw) % len(k)]
    return base64.b64encode(bytes(a ^ b for a, b in zip(raw, key))).decode()


def test_decrypt_roundtrip_and_prefix_consistent_draws():
    assert audit.bcp_decrypt(_enc("héllo wörld")) == "héllo wörld"
    assert audit.draws(7, 67074, 15)[:10] == audit.draws(7, 67074, 10)
    assert audit.draws(8, 830, 14)[:10] == audit.draws(8, 830, 10)


def _research_record():
    return {"query_id": "1", "status": "completed", "search_counts": 3, "_question": "Q?", "_gold_answer": "A",
            "result": [
                {"type": "reasoning", "tool_name": None, "arguments": None, "output": []},
                {"type": "tool_call", "tool_name": "search", "arguments": '{"query": "alpha beta"}', "output": _enc("[]")},
                {"type": "tool_call", "tool_name": "search", "arguments": '{"query": "gamma"}', "output": _enc('[{"docid": "d7788"}]')},
                {"type": "reasoning", "tool_name": None, "arguments": None, "output": [{"text": _enc("think")}]},
                {"type": "tool_call", "tool_name": "get_document", "arguments": '{"docid": "d7788"}', "output": _enc("doc")},
                {"type": "reasoning", "tool_name": None, "arguments": None, "output": []},
                {"type": "tool_call", "tool_name": "search", "arguments": '{"query": "gamma"}', "output": _enc("[]")},
                {"type": "output_text", "tool_name": None, "arguments": None, "output": _enc("Exact Answer: A")},
            ]}


def test_research_normalization_infers_batches_and_flags_repeats():
    n = audit.normalize_research(_research_record(), 5)
    assert audit.usable(n) is None and n["timing"]["available"] is False
    calls = n["tool_calls"]
    assert [c["batch_size"] for c in calls] == [2, 2, 1, 1]
    assert all("inferred" in c["batch_evidence"] for c in calls)
    rows = audit.pairs_for(n)
    assert [r["same_response"] for r in rows] == ["Y", "N", "N"]
    assert rows[2]["b_exact_repeat_of"] == calls[1]["call_id"]
    sugg = [audit.suggest(n, r) for r in rows]
    assert sugg[1]["suggested"] == "NOT_OPPORTUNITY" and "d7788" in sugg[1]["evidence"]  # docid from A's result
    assert "duplicate" in sugg[2]["evidence"]
    assert all("NOT a human annotation" in s["source"] for s in sugg)


def test_coding_normalization_links_results_and_skips_non_work_calls():
    def tc(i, name, args):
        return {"id": f"t{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

    traj = [
        {"role": "system", "content": "sys"}, {"role": "user", "content": "fix bug in /w/a.py"},
        {"role": "assistant", "content": "", "tool_calls": [tc(0, "str_replace_editor", {"command": "view", "path": "/w/a.py"})]},
        {"role": "tool", "content": "file", "tool_call_id": "t0", "name": "str_replace_editor"},
        {"role": "assistant", "content": "", "tool_calls": [tc(1, "think", {"thought": "hm"})]},
        {"role": "tool", "content": "logged", "tool_call_id": "t1", "name": "think"},
        {"role": "assistant", "content": "", "tool_calls": [tc(2, "execute_bash", {"command": "pytest"}),
                                                           tc(3, "str_replace_editor", {"command": "view", "path": "/w/b.py"})]},
        {"role": "tool", "content": "ok", "tool_call_id": "t2", "name": "execute_bash"},
        {"role": "tool", "content": "b", "tool_call_id": "t3", "name": "str_replace_editor"},
    ]
    raw = {"rows": [{"row": {"trajectory": traj, "trajectory_id": "x", "instance_id": "i", "repo": "r",
                             "tools": [], "resolved": 0, "exit_status": "submit", "gen_tests_correct": 0,
                             "pred_passes_gen_tests": 0}}]}
    n = audit.normalize_coding(raw, 3)
    assert audit.usable(n) is None and n["warnings"] == []
    rows = audit.pairs_for(n)
    assert [(r["call_a_id"], r["call_b_id"]) for r in rows] == [("t0", "t2"), ("t2", "t3")]
    assert "think" in rows[0]["intervening"] and rows[1]["same_response"] == "Y"
    assert "recorded" in rows[1]["batch_evidence"]


def test_validate_enforces_opportunity_definitions():
    base = {"pair_id": "p", "call_a_event": "4", "launch_event": "2", "rater_id": "r1",
            "rubric_version": audit.RUBRIC_VERSION, "label_source": "human",
            "args_prereqs_available_at_launch": "Y", "information_dependency": "N", "state_dependency": "N",
            "calls_justified": "Y", "calls_required": "Y", "duplicate_or_erroneous": "NONE",
            "conditional_necessity": "N", "env_permission": "PERMITTED", "env_concurrency_support": "BATCH_ONLY",
            "already_batched_confirmed": "N", "uncertainty": "LOW", "classification": "OPPORTUNITY_A"}
    assert audit.validate_rows([base]) == []
    assert audit.validate_rows([{**base, "duplicate_or_erroneous": "B"}])  # duplicates never count as A
    assert audit.validate_rows([{**base, "classification": "OPPORTUNITY_B"}])  # B needs conditional=Y
    assert audit.validate_rows([{**base, "classification": "OPPORTUNITY_B", "conditional_necessity": "Y"}]) == []
    assert audit.validate_rows([{**base, "label_source": "llm"}])
    assert audit.validate_rows([{**base, "launch_event": "9"}])
