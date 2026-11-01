"""Opt-in timing instrumentation for tau2-bench half-duplex text runs.

Wraps upstream methods at runtime; every wrapper calls the original unchanged,
so agent, user, executor, and evaluator behavior is preserved. Nothing in
vendor/ is edited.

Wrapped entry points (tau2 v2.0.0, see docs/executor_inspection.md):
  - Orchestrator.run                    -> task_start / task_end
  - Orchestrator._execute_tool_calls    -> batch_submit / batch_end
  - Environment.get_response            -> tool_exec_start / tool_exec_end
  - tau2.utils.llm_utils._generate_once -> model_request_start / model_request_end
  - tau2.runner.simulation.evaluate_simulation -> evaluation_start / evaluation_end

Every event carries t_mono_ns (time.perf_counter_ns, monotonic, process-wide)
for durations and t_wall_ns (time.time_ns) for reference only.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

SCHEMA = "pilot.timing.v1"

# Upstream executor semantics we are observing; recorded on every batch.
UPSTREAM_EXECUTOR_MODE = "sequential_for_loop"

_ctx = threading.local()
_installed = False
_log: Optional["EventLog"] = None


class EventLog:
    """Thread-safe append-only JSONL writer."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fh = open(self.path, "a", buffering=1)

    def write(self, event: dict) -> None:
        with self._lock:
            self._fh.write(json.dumps(event, default=str) + "\n")

    def close(self) -> None:
        with self._lock:
            self._fh.close()


def _role_for_call_name(call_name: Optional[str]) -> str:
    if call_name == "agent_response":
        return "agent"
    if call_name == "user_simulator_response":
        return "user_simulator"
    return call_name or "unknown"


def emit(event: str, **fields: Any) -> dict:
    rec = {
        "schema": SCHEMA,
        "event": event,
        "t_mono_ns": time.perf_counter_ns(),
        "t_wall_ns": time.time_ns(),
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
        "simulation_id": getattr(_ctx, "simulation_id", None),
        "task_id": getattr(_ctx, "task_id", None),
        "phase": getattr(_ctx, "phase", None),
    }
    rec.update(fields)
    if _log is not None:
        _log.write(rec)
    return rec


def install(events_path: Path) -> EventLog:
    """Install the wrappers once per process and direct events to events_path."""
    global _installed, _log
    if _log is not None:
        _log.close()
    _log = EventLog(events_path)
    if _installed:
        return _log

    import tau2.runner.simulation as sim_mod
    import tau2.utils.llm_utils as llm_utils
    from tau2.environment.environment import Environment
    from tau2.orchestrator.orchestrator import Orchestrator

    orig_run = Orchestrator.run
    orig_exec = Orchestrator._execute_tool_calls
    orig_get_response = Environment.get_response
    orig_generate_once = llm_utils._generate_once
    orig_evaluate = sim_mod.evaluate_simulation

    def run(self, *args, **kwargs):
        _ctx.simulation_id = self.simulation_id
        _ctx.task_id = getattr(self.task, "id", None)
        _ctx.phase = "dialogue"
        _ctx.batch_counter = 0
        _ctx.batch_id = None
        emit("task_start", seed=self.seed, domain=getattr(self, "domain", None))
        status, term = "exception", None
        try:
            result = orig_run(self, *args, **kwargs)
            status = "ok"
            term = getattr(result.termination_reason, "value", result.termination_reason)
            return result
        finally:
            emit("task_end", status=status, termination_reason=term)
            _ctx.phase = None

    def _execute_tool_calls(self, tool_calls):
        msg = getattr(self, "message", None)
        raw = getattr(msg, "raw_data", None) or {}
        batch_id = f"{self.simulation_id}:b{_ctx.batch_counter}"
        _ctx.batch_counter += 1
        _ctx.batch_id = batch_id
        _ctx.batch_pos = 0
        emit(
            "batch_submit",
            batch_id=batch_id,
            executor_mode=UPSTREAM_EXECUTOR_MODE,
            requestor=getattr(msg, "role", None),
            model_response_id=raw.get("id"),
            call_ids=[c.id for c in tool_calls],
            tool_names=[c.name for c in tool_calls],
            batch_size=len(tool_calls),
        )
        try:
            return orig_exec(self, tool_calls)
        finally:
            emit("batch_end", batch_id=batch_id)
            _ctx.batch_id = None

    def get_response(self, message):
        batch_id = getattr(_ctx, "batch_id", None)
        if batch_id is None:
            # Initialization replay or evaluator replay: not part of the dialogue.
            return orig_get_response(self, message)
        pos = _ctx.batch_pos
        _ctx.batch_pos += 1
        emit(
            "tool_exec_start",
            batch_id=batch_id,
            call_id=message.id,
            tool_name=message.name,
            position_in_batch=pos,
        )
        error = None
        try:
            result = orig_get_response(self, message)
            error = bool(result.error)
            return result
        finally:
            emit(
                "tool_exec_end",
                batch_id=batch_id,
                call_id=message.id,
                tool_name=message.name,
                position_in_batch=pos,
                error=error,
            )

    def _generate_once(model, messages, *args, **kwargs):
        call_name = kwargs.get("call_name")
        llm_call_id = str(uuid.uuid4())
        common = dict(
            llm_call_id=llm_call_id,
            call_name=call_name,
            role=_role_for_call_name(call_name),
            model=model,
        )
        emit("model_request_start", n_input_messages=len(messages), **common)
        try:
            reply = orig_generate_once(model, messages, *args, **kwargs)
        except Exception as e:
            emit("model_request_end", status="exception", error=repr(e)[:500], **common)
            raise
        raw = getattr(reply, "raw_data", None) or {}
        emit(
            "model_request_end",
            status="ok",
            model_response_id=raw.get("id"),
            tool_call_ids=[c.id for c in (reply.tool_calls or [])],
            upstream_generation_time_seconds=reply.generation_time_seconds,
            usage=reply.usage,
            **common,
        )
        return reply

    def evaluate_simulation(*args, **kwargs):
        simulation = kwargs.get("simulation", args[0] if args else None)
        prev_phase = getattr(_ctx, "phase", None)
        _ctx.simulation_id = getattr(simulation, "id", _ctx.__dict__.get("simulation_id"))
        _ctx.task_id = getattr(simulation, "task_id", _ctx.__dict__.get("task_id"))
        _ctx.phase = "evaluation"
        emit("evaluation_start")
        try:
            return orig_evaluate(*args, **kwargs)
        finally:
            emit("evaluation_end")
            _ctx.phase = prev_phase

    Orchestrator.run = run
    Orchestrator._execute_tool_calls = _execute_tool_calls
    Environment.get_response = get_response
    llm_utils._generate_once = _generate_once
    sim_mod.evaluate_simulation = evaluate_simulation
    _installed = True
    return _log
