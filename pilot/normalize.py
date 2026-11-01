"""Normalize a tau2 run directory into the pilot analysis format.

Input  (left untouched): <run_dir>/results.json            upstream trace
                         <run_dir>/pilot_timing_events.jsonl  (optional)
Output:                  <run_dir>/normalized/<trace_id>.json  one per simulation

results.json is validated against the installed tau2 schema (Results model)
before anything is read from it. Timing is joined from the event log by
tool-call id / batch position and model-response id; nothing is inferred from
message timestamps. Missing timing is recorded as null plus a reason.

Usage: python -m pilot.normalize runs/calibration/smoke [more run dirs...]
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

SCHEMA = "pilot.trace.v1"
TIMING_FILE = "pilot_timing_events.jsonl"

DENOMINATOR = (
    "task_wall_s = task_end - task_start (monotonic) around Orchestrator.run: "
    "environment init + full agent/user/tool dialogue + finalize. Excludes "
    "post-hoc evaluation (reported separately as evaluation_s)."
)


def _ns_to_s(ns: Optional[int]) -> Optional[float]:
    return None if ns is None else ns / 1e9


def load_timing(run_dir: Path) -> dict[str, list[dict]]:
    """Group timing events by simulation_id ("" for run-level events)."""
    path = run_dir / TIMING_FILE
    by_sim: dict[str, list[dict]] = defaultdict(list)
    if not path.exists():
        return by_sim
    for line in path.read_text().splitlines():
        if line.strip():
            ev = json.loads(line)
            by_sim[ev.get("simulation_id") or ""].append(ev)
    return by_sim


def tool_types_for(domain: str) -> dict[str, str]:
    from tau2.environment.toolkit import get_tool_types
    from tau2.registry import registry

    env = registry.get_env_constructor(domain)()
    return {k: v.value for k, v in get_tool_types(env.tools).items()}


SUSPEND_THRESHOLD_S = 1.0


def _suspended_s(start_ns, end_ns, start_wall_ns, end_wall_ns) -> Optional[float]:
    """Wall minus monotonic time over an interval. perf_counter does not advance while
    macOS sleeps, so a positive gap means the system was suspended inside it."""
    if None in (start_ns, end_ns, start_wall_ns, end_wall_ns):
        return None
    return round(((end_wall_ns - start_wall_ns) - (end_ns - start_ns)) / 1e9, 3)


def _summarize_timing(events: list[dict]) -> dict:
    """Index one simulation's events for joining."""
    task_start = next((e for e in events if e["event"] == "task_start"), None)
    task_end = next((e for e in events if e["event"] == "task_end"), None)
    eval_start = next((e for e in events if e["event"] == "evaluation_start"), None)
    eval_end = next((e for e in events if e["event"] == "evaluation_end"), None)

    starts = {e["llm_call_id"]: e for e in events if e["event"] == "model_request_start"}
    model_calls = []
    for e in events:
        if e["event"] != "model_request_end":
            continue
        s = starts.get(e["llm_call_id"])
        model_calls.append(
            {
                "llm_call_id": e["llm_call_id"],
                "role": e.get("role"),
                "phase": e.get("phase"),
                "status": e.get("status"),
                "model_response_id": e.get("model_response_id"),
                "tool_call_ids": e.get("tool_call_ids") or [],
                "start_ns": s["t_mono_ns"] if s else None,
                "end_ns": e["t_mono_ns"],
                "start_wall_ns": s["t_wall_ns"] if s else None,
                "end_wall_ns": e["t_wall_ns"],
                "upstream_generation_time_seconds": e.get("upstream_generation_time_seconds"),
                "usage": e.get("usage"),
            }
        )

    batches = {}
    for e in events:
        if e["event"] == "batch_submit":
            batches[e["batch_id"]] = {**e, "calls": {}, "end_ns": None}
        elif e["event"] == "batch_end" and e["batch_id"] in batches:
            batches[e["batch_id"]]["end_ns"] = e["t_mono_ns"]
        elif e["event"] in ("tool_exec_start", "tool_exec_end"):
            b = batches.get(e["batch_id"])
            if b is None:
                continue
            c = b["calls"].setdefault(e["position_in_batch"], {"call_id": e["call_id"]})
            key = "start" if e["event"] == "tool_exec_start" else "end"
            c[f"{key}_ns"] = e["t_mono_ns"]
            c[f"{key}_wall_ns"] = e["t_wall_ns"]
            if key == "end":
                c["error"] = e.get("error")
    return {
        "task_start": task_start,
        "task_end": task_end,
        "eval_start": eval_start,
        "eval_end": eval_end,
        "model_calls": model_calls,
        "batches": batches,
    }


def _content_text(msg: dict) -> Optional[str]:
    c = msg.get("content")
    return c if isinstance(c, str) or c is None else json.dumps(c)


def normalize_simulation(
    sim: Any, task: Optional[Any], info: Any, run_dir: Path, events: list[dict],
    tool_types: dict[str, str],
) -> dict:
    trace_id = sim.id
    messages = [m.model_dump(mode="json") for m in (sim.messages or [])]
    timing = _summarize_timing(events) if events else None
    warnings: list[str] = []
    if timing is None:
        warnings.append("no timing events for this simulation; all timing fields are null")

    # Index timing batches by their call ids for joining.
    timing_batch_by_call: dict[str, tuple[str, int]] = {}
    if timing:
        for bid, b in timing["batches"].items():
            for pos, cid in enumerate(b["call_ids"]):
                timing_batch_by_call[cid] = (bid, pos)

    # Model-call join: by response id, else by tool-call ids, else by order.
    agent_model_calls = (
        [m for m in timing["model_calls"] if m["role"] == "agent" and m["phase"] == "dialogue"]
        if timing else []
    )
    user_model_calls = (
        [m for m in timing["model_calls"] if m["role"] == "user_simulator" and m["phase"] == "dialogue"]
        if timing else []
    )
    by_resp = {m["model_response_id"]: m for m in agent_model_calls + user_model_calls if m["model_response_id"]}
    by_first_call = {m["tool_call_ids"][0]: m for m in agent_model_calls + user_model_calls if m["tool_call_ids"]}

    out_events, tool_calls, batches = [], [], []
    calls_by_id: dict[str, dict] = {}
    last_dialogue_idx: Optional[int] = None
    last_user_idx: Optional[int] = None
    order_cursor = {"assistant": 0, "user": 0}

    for idx, m in enumerate(messages):
        role = m.get("role")
        raw = m.get("raw_data") or {}
        tcs = m.get("tool_calls") or []
        ev: dict[str, Any] = {
            "event_index": idx,
            "role": role,
            "turn_idx": m.get("turn_idx"),
            "message_timestamp": m.get("timestamp"),
            "content": _content_text(m),
        }
        if role in ("assistant", "user"):
            model_resp_id = raw.get("id")
            mc, how = None, None
            if raw:  # generated by a model (initial greeting has no raw_data)
                if model_resp_id and model_resp_id in by_resp:
                    mc, how = by_resp[model_resp_id], "model_response_id"
                elif tcs and tcs[0].get("id") in by_first_call:
                    mc, how = by_first_call[tcs[0]["id"]], "tool_call_id"
                else:
                    pool = agent_model_calls if role == "assistant" else user_model_calls
                    k = order_cursor[role]
                    if k < len(pool):
                        mc, how = pool[k], "order"
                        warnings.append(f"event {idx}: model call joined by order")
                order_cursor[role] += 1
            ev.update(
                {
                    "kind": f"{'agent' if role == 'assistant' else 'user'}_"
                    + ("tool_batch" if tcs else "text"),
                    "model_response_id": model_resp_id,
                    "model_generated": bool(raw),
                    "upstream_generation_time_seconds": m.get("generation_time_seconds"),
                    "usage": m.get("usage"),
                    "cost": m.get("cost"),
                    "model_timing": None if mc is None else {
                        "llm_call_id": mc["llm_call_id"],
                        "join": how,
                        "start_ns": mc["start_ns"],
                        "end_ns": mc["end_ns"],
                        "duration_s": _ns_to_s(mc["end_ns"] - mc["start_ns"]) if mc["start_ns"] else None,
                        "system_suspended_s": _suspended_s(mc["start_ns"], mc["end_ns"],
                                                           mc["start_wall_ns"], mc["end_wall_ns"]),
                    },
                }
            )
            if tcs:
                batch_id = f"{trace_id}:m{idx}"
                ev["batch_id"] = batch_id
                ev["call_ids"] = [c.get("id") for c in tcs]
                batches.append(
                    {
                        "batch_id": batch_id,
                        "event_index": idx,
                        "requestor": role,
                        "model_response_id": model_resp_id,
                        "call_ids": ev["call_ids"],
                        "size": len(tcs),
                        "timing_batch_id": None,
                        "executor_mode": None,
                    }
                )
                for pos, c in enumerate(tcs):
                    rec = {
                        "trace_id": trace_id,
                        "task_id": sim.task_id,
                        "call_id": c.get("id"),
                        "requestor": role,
                        "issued_event_index": idx,
                        "result_event_index": None,
                        "tool_name": c.get("name"),
                        "tool_type": tool_types.get(c.get("name"), "unknown"),
                        "arguments": c.get("arguments"),
                        "output": None,
                        "error": None,
                        "execution_status": None,
                        "batch_id": batch_id,
                        "batch_size": len(tcs),
                        "position_in_batch": pos,
                        "model_response_id": model_resp_id,
                        "preceding_dialogue_event_index": last_dialogue_idx,
                        "preceding_user_event_index": last_user_idx,
                        "timing": {"available": False, "missing_reason": "no timing events"},
                    }
                    tool_calls.append(rec)
                    calls_by_id[rec["call_id"]] = rec
            else:
                last_dialogue_idx = idx
                if role == "user":
                    last_user_idx = idx
        elif role == "tool":
            ev.update(
                {
                    "kind": "tool_result",
                    "tool_call_id": m.get("id"),
                    "error": m.get("error"),
                    "execution_status": m.get("execution_status"),
                }
            )
            rec = calls_by_id.get(m.get("id"))
            if rec is None:
                warnings.append(f"event {idx}: tool result {m.get('id')} has no matching call")
            else:
                rec["result_event_index"] = idx
                rec["output"] = m.get("content")
                rec["error"] = m.get("error")
                rec["execution_status"] = m.get("execution_status")
        else:
            ev["kind"] = role or "unknown"
        out_events.append(ev)

    # Attach tool timing.
    if timing:
        for rec in tool_calls:
            hit = timing_batch_by_call.get(rec["call_id"])
            if hit is None:
                reason = (
                    "call not executed (rejected)" if rec["execution_status"] == "rejected"
                    else "no matching timing batch"
                )
                rec["timing"] = {"available": False, "missing_reason": reason}
                continue
            bid, pos = hit
            b = timing["batches"][bid]
            c = b["calls"].get(pos)
            if c is None or c.get("call_id") != rec["call_id"] or "end_ns" not in c:
                rec["timing"] = {"available": False, "missing_reason": "exec events missing"}
                continue
            rec["timing"] = {
                "available": True,
                "timing_batch_id": bid,
                "executor_mode": b.get("executor_mode"),
                "submit_ns": b["t_mono_ns"],
                "start_ns": c["start_ns"],
                "end_ns": c["end_ns"],
                "queue_s": _ns_to_s(c["start_ns"] - b["t_mono_ns"]),
                "exec_s": _ns_to_s(c["end_ns"] - c["start_ns"]),
                "start_wall_ns": c.get("start_wall_ns"),
            }
            for bb in batches:
                if bb["batch_id"] == rec["batch_id"]:
                    bb["timing_batch_id"] = bid
                    bb["executor_mode"] = b.get("executor_mode")

    timing_summary = _timing_summary(timing, tool_calls, agent_model_calls, user_model_calls)
    if timing and timing.get("task_start") and timing.get("task_end"):
        ts, te = timing["task_start"], timing["task_end"]
        susp = _suspended_s(ts["t_mono_ns"], te["t_mono_ns"], ts["t_wall_ns"], te["t_wall_ns"])
        timing_summary["system_suspended_s"] = susp
        timing_summary["system_suspended_note"] = (
            "wall minus monotonic time over the dialogue. Monotonic (awake-time) durations of calls that "
            "straddle a suspension (events[].model_timing.system_suspended_s > "
            f"{SUSPEND_THRESHOLD_S}) are NOT a reliable reconstruction of uninterrupted latency; "
            "a suspended trace is latency-ineligible but kept for content annotation")
        hit = [e["model_timing"]["llm_call_id"] for e in out_events
               if ((e.get("model_timing") or {}).get("system_suspended_s") or 0) > SUSPEND_THRESHOLD_S]
        reasons = []
        if not timing_summary.get("available"):
            reasons.append("timing unavailable")
        if susp is None or susp > SUSPEND_THRESHOLD_S:
            reasons.append(f"system suspended {susp}s during dialogue" if susp is not None
                           else "suspension check impossible (missing wall clock)")
        timing_summary["latency_eligible"] = not reasons
        timing_summary["latency_ineligible_reasons"] = reasons
        if susp is not None and susp > SUSPEND_THRESHOLD_S:
            warnings.append(f"system suspended ~{susp:.0f}s during the dialogue (sleep); "
                            f"{len(hit)} model call(s) straddle it")
    rinfo = sim.reward_info.model_dump(mode="json") if sim.reward_info else None
    local_raw = _local_raw_summary(run_dir)
    if local_raw and local_raw["flags"]:
        warnings.append(f"local model raw-response flags: {local_raw['flags']}")
    return {
        "schema": SCHEMA,
        "trace_id": trace_id,
        "simulation_id": sim.id,
        "task_id": sim.task_id,
        "trial": sim.trial,
        "seed": sim.seed,
        "run_dir": str(run_dir),
        "raw_trace": {"file": str(run_dir / "results.json"), "simulation_id": sim.id},
        "termination_reason": getattr(sim.termination_reason, "value", sim.termination_reason),
        "reward": rinfo.get("reward") if rinfo else None,
        "reward_info": rinfo,
        "scoring": scoring_status(rinfo),
        "local_raw_llm": local_raw,
        "upstream_duration_s": sim.duration,
        "agent_cost": sim.agent_cost,
        "user_cost": sim.user_cost,
        "run_config": {
            "tau2_git_commit": info.git_commit,
            "agent": info.agent_info.model_dump(mode="json"),
            "user": {k: v for k, v in info.user_info.model_dump(mode="json").items()
                     if k in ("implementation", "llm", "llm_args")},
            "domain": info.environment_info.domain_name,
            "seed": info.seed,
            "max_steps": info.max_steps,
            "max_errors": info.max_errors,
        },
        "policy": getattr(sim, "policy", None),
        "task": task.model_dump(mode="json") if task is not None else None,
        "events": out_events,
        "batches": batches,
        "tool_calls": tool_calls,
        "timing": timing_summary,
        "warnings": warnings,
    }


UPSTREAM_COMMUNICATE_JUDGE = "gpt-5.5"


def scoring_status(rinfo: Optional[dict]) -> dict:
    """How the task reward was produced. A skipped or local judge is never a plain pass."""
    if not rinfo:
        return {"status": "unscored", "reason": "no reward_info"}
    comm = ((rinfo.get("info") or {}).get("communicate") or {})
    judge = ((comm.get("communicate_scoring") or {}).get("judge") or {}).get("model")
    checks = rinfo.get("communicate_checks") or []
    out = {"db_reward": (rinfo.get("reward_breakdown") or {}).get("DB"),
           "communicate_reward": (rinfo.get("reward_breakdown") or {}).get("COMMUNICATE"),
           "communicate_judge_model": judge, "n_communicate_checks": len(checks)}
    if not checks:
        out["status"] = "scored_no_judge_call"
        out["note"] = "no communicate_info for this task; DB replay only (deterministic)"
    elif judge == UPSTREAM_COMMUNICATE_JUDGE:
        out["status"] = "scored_upstream_judge"
    elif judge:
        out["status"] = "scored_local_judge_unvalidated"
        out["note"] = (f"communicate checks judged by {judge}, not the upstream {UPSTREAM_COMMUNICATE_JUDGE}; "
                       "confirm with the manual evaluation sheet before treating the reward as task success")
    else:
        out["status"] = "scored_substring"
    return out


def _local_raw_summary(run_dir: Path) -> Optional[dict]:
    path = Path(run_dir) / "pilot_raw_llm.jsonl"
    if not path.exists():
        return None
    raw = [json.loads(x) for x in path.read_text().splitlines()]
    flags: dict[str, int] = {}
    for r in raw:
        for f in r.get("flags", []):
            flags[f] = flags.get(f, 0) + 1
    return {"file": str(path), "n_responses": len(raw), "flags": flags,
            "max_prompt_eval_count": max((r.get("prompt_eval_count") or 0 for r in raw), default=None),
            "num_ctx": next((r.get("num_ctx") for r in raw if r.get("num_ctx")), None)}


def _timing_summary(timing, tool_calls, agent_calls, user_calls) -> dict:
    if not timing or not timing["task_start"] or not timing["task_end"]:
        return {"available": False, "denominator": DENOMINATOR,
                "missing_reason": "task_start/task_end events missing"}

    def dur(calls):
        ds = [c["end_ns"] - c["start_ns"] for c in calls if c["start_ns"] is not None]
        return sum(ds) / 1e9, len(ds)

    task_wall = (timing["task_end"]["t_mono_ns"] - timing["task_start"]["t_mono_ns"]) / 1e9
    agent_s, n_agent = dur(agent_calls)
    user_s, n_user = dur(user_calls)
    timed = [t["timing"] for t in tool_calls if t["timing"]["available"]]
    tool_exec = sum(t["exec_s"] for t in timed)
    tool_queue = sum(t["queue_s"] for t in timed)
    ev = None
    if timing["eval_start"] and timing["eval_end"]:
        ev = (timing["eval_end"]["t_mono_ns"] - timing["eval_start"]["t_mono_ns"]) / 1e9
    return {
        "available": True,
        "denominator": DENOMINATOR,
        "task_wall_s": task_wall,
        "agent_model_s": agent_s,
        "n_agent_model_calls": n_agent,
        "user_sim_model_s": user_s,
        "n_user_sim_model_calls": n_user,
        "tool_exec_s": tool_exec,
        "n_tool_calls_timed": len(timed),
        "n_tool_calls_untimed": len(tool_calls) - len(timed),
        "tool_queue_s": tool_queue,
        "tool_queue_note": "time between batch submission and each call's start; under the sequential upstream executor this overlaps earlier calls' exec time, so it is NOT additive with tool_exec_s",
        "other_s": task_wall - agent_s - user_s - tool_exec,
        "other_note": "orchestration, message validation, env init/sync, logging",
        "tool_exec_fraction_of_task": tool_exec / task_wall if task_wall > 0 else None,
        "evaluation_s": ev,
    }


def normalize_run(run_dir: Path) -> list[Path]:
    from tau2.data_model.simulation import Results

    run_dir = Path(run_dir).resolve()
    results = Results.model_validate_json((run_dir / "results.json").read_text())
    domain = results.info.environment_info.domain_name
    tool_types = tool_types_for(domain)
    tasks = {t.id: t for t in results.tasks}
    timing = load_timing(run_dir)
    out_dir = run_dir / "normalized"
    out_dir.mkdir(exist_ok=True)
    written = []
    for sim in results.simulations:
        norm = normalize_simulation(
            sim, tasks.get(sim.task_id), results.info, run_dir,
            timing.get(sim.id, []), tool_types,
        )
        p = out_dir / f"{sim.id}.json"
        p.write_text(json.dumps(norm, indent=2))
        written.append(p)
    return written


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    for d in argv:
        for p in normalize_run(Path(d)):
            print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
