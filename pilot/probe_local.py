"""Pre-flight checks of the local model through the exact tau2 generate() path.

  python -m pilot.probe_local            # uses config/baseline_local.json

Four checks, each exactly one model request (no retries, no repair):
  1. text          plain text reply, no tool calls
  2. single_tool   one structured tool call with schema-valid arguments
  3. multi_tool    an explicitly independent two-call request. INTEGRATION: every
                   returned call is structured and schema-valid (no tool-call
                   markup left in text). BEHAVIOR (recorded, never gated, never
                   retried): how many calls the model put in this ONE response.
                   One HTTP request = one response; separate requests are never
                   combined into a claimed batch.
  4. continuation  two tool results returned after a two-call assistant turn; the
                   reply must be text that uses both results, and the raw request
                   must show both results delivered in order. Uses the model's own
                   two calls if check 3 produced them, otherwise a CONSTRUCTED
                   two-call history (labelled as such) so the integration path is
                   still tested without re-asking the model.

Writes runs/local/probe/<stamp>/{probe.json,raw_llm.jsonl}; raw Ollama request
bodies and response texts are kept verbatim. Exit code 0 iff integration passes;
behavioral observations never affect the exit code.
"""

from __future__ import annotations

import json
import sys
import time
import traceback

from pilot import PROJECT_ROOT, local_llm

PROBE_DIR = PROJECT_ROOT / "runs" / "local" / "probe"


def get_weather(city: str) -> str:
    """Get the current weather for a city.

    Args:
        city: The city name, e.g. "Paris".

    Returns:
        A short weather description.
    """
    return {"Paris": "14C, light rain"}.get(city, "unknown")


def get_local_time(city: str) -> str:
    """Get the current local time in a city.

    Args:
        city: The city name, e.g. "Tokyo".

    Returns:
        The local time as HH:MM.
    """
    return {"Tokyo": "09:41"}.get(city, "unknown")


SYSTEM = "You are a helpful assistant. Use the provided tools when they are needed."
MULTI_USER = (
    "I need two facts: the current weather in Paris and the current local time in Tokyo. "
    "These two lookups are completely independent of each other, so request both tool calls "
    "together in this single response."
)


def _schema_errors(call, tools_by_name) -> list[str]:
    tool = tools_by_name.get(call.name)
    if tool is None:
        return [f"unknown tool {call.name!r}"]
    params = tool.openai_schema["function"]["parameters"]
    errs = [f"missing required arg {k!r}" for k in params.get("required", []) if k not in call.arguments]
    errs += [f"unexpected arg {k!r}" for k in call.arguments if k not in params.get("properties", {})]
    errs += [f"arg {k!r} not a string" for k, v in call.arguments.items()
             if params.get("properties", {}).get(k, {}).get("type") == "string" and not isinstance(v, str)]
    return errs


def _msg_summary(m) -> dict:
    return {"content": m.content,
            "tool_calls": [tc.model_dump() for tc in (m.tool_calls or [])],
            "raw_response_id": (m.raw_data or {}).get("id")}


def run_probe(cfg: dict) -> dict:
    from tau2.data_model.message import AssistantMessage, SystemMessage, ToolCall, ToolMessage, UserMessage
    from tau2.environment.tool import as_tool
    from tau2.utils.llm_utils import generate

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = PROBE_DIR / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = out_dir / "raw_llm.jsonl"
    local_llm.install_guard(cfg["local"], raw_path)

    model, args = cfg["agent_llm"], dict(cfg["agent_llm_args"])
    api_base = args["api_base"]
    tools = [as_tool(get_weather), as_tool(get_local_time)]
    by_name = {t.name: t for t in tools}
    report: dict = {"stamp": stamp, "model": model, "llm_args": args,
                    "ollama": local_llm.ollama_info(api_base, cfg["local"]["ollama_model"]),
                    "checks": {}}

    def check(name, fn):
        try:
            report["checks"][name] = fn()
        except Exception as e:
            report["checks"][name] = {"pass": False, "exception": repr(e),
                                      "traceback": traceback.format_exc(limit=3)}
        return report["checks"][name]

    sys_msg = SystemMessage(role="system", content=SYSTEM)

    def text():
        m = generate(model, [sys_msg, UserMessage(role="user", content="Reply with one short sentence greeting me.")],
                     call_name="probe_text", **args)
        ok = bool((m.content or "").strip()) and not m.tool_calls
        return {"pass": ok, "response": _msg_summary(m),
                "reason": None if ok else "empty content or unexpected tool calls"}

    def single():
        m = generate(model, [sys_msg, UserMessage(role="user", content="What is the weather in Paris right now?")],
                     tools=tools, call_name="probe_single_tool", **args)
        calls = m.tool_calls or []
        errs = [e for c in calls for e in _schema_errors(c, by_name)]
        ok = len(calls) >= 1 and not errs
        return {"pass": ok, "n_tool_calls": len(calls), "schema_errors": errs,
                "response": _msg_summary(m),
                "reason": None if ok else ("no structured tool call" if not calls else "invalid arguments")}

    multi_state: dict = {}

    def multi():
        msgs = [sys_msg, UserMessage(role="user", content=MULTI_USER)]
        n_raw_before = len(local_llm.load_raw(raw_path))
        m = generate(model, msgs, tools=tools, call_name="probe_multi_tool", **args)
        raw = local_llm.load_raw(raw_path)[n_raw_before:]
        calls = m.tool_calls or []
        errs = [e for c in calls for e in _schema_errors(c, by_name)]
        names = sorted(c.name for c in calls)
        ids = [c.id for c in calls]
        markup = any("tool_call_markup_in_text_not_structured" in r.get("flags", []) for r in raw)
        integration_ok = (len(raw) == 1 and not errs and not markup
                          and len(set(ids)) == len(ids) and all(ids))
        multi_state.update(msgs=msgs, reply=m)
        return {
            "pass": integration_ok,
            "integration": {"model_requests": len(raw), "schema_errors": errs,
                            "tool_call_markup_in_text": markup, "tool_call_ids_unique": len(set(ids)) == len(ids)},
            "behavior_observation": {
                "n_tool_calls_in_one_response": len(calls), "tool_names": names,
                "batched_both_independent_calls": names == ["get_local_time", "get_weather"],
                "note": "recorded once; not retried; does not gate collection"},
            "tool_call_ids": ids, "response": _msg_summary(m),
            "reason": None if integration_ok else "integration failure (see 'integration')"}

    def continuation():
        reply = multi_state.get("reply")
        own = reply is not None and sorted(c.name for c in (reply.tool_calls or [])) == ["get_local_time", "get_weather"]
        if own:
            calls, content, source = reply.tool_calls, reply.content, "model"
        else:
            calls = [ToolCall(id="constructed_0", name="get_weather", arguments={"city": "Paris"}),
                     ToolCall(id="constructed_1", name="get_local_time", arguments={"city": "Tokyo"})]
            content, source = None, "constructed (model did not batch both calls in check 3)"
        results = [ToolMessage(id=c.id, role="tool", requestor="assistant",
                               content=(get_weather if c.name == "get_weather" else get_local_time)(**c.arguments))
                   for c in calls]
        n_raw_before = len(local_llm.load_raw(raw_path))
        m = generate(model, [sys_msg, UserMessage(role="user", content=MULTI_USER),
                             AssistantMessage(role="assistant", content=content, tool_calls=calls), *results],
                     tools=tools, call_name="probe_continuation", **args)
        raw = local_llm.load_raw(raw_path)[n_raw_before:]
        sent_tool_msgs = [x.get("content") for x in (raw[0]["request"]["messages"] if raw else [])
                          if x.get("role") == "tool"]
        delivered = sent_tool_msgs == [r.content for r in results]
        txt = (m.content or "").lower()
        uses_both = ("14" in txt and "rain" in txt) and "9:41" in txt
        ok = delivered and bool(txt.strip()) and not m.tool_calls and uses_both
        return {"pass": ok, "history_source": source,
                "tool_results_sent": [r.model_dump(include={"id", "content"}) for r in results],
                "raw_request_tool_messages": sent_tool_msgs, "results_delivered_in_order": delivered,
                "response": _msg_summary(m), "uses_both_results": uses_both,
                "reason": None if ok else "results not delivered, reply missing, re-called tools, "
                                          "or reply did not use both results"}

    for name, fn in [("text", text), ("single_tool", single), ("multi_tool", multi), ("continuation", continuation)]:
        check(name, fn)

    raw = local_llm.load_raw(raw_path)
    report["n_model_requests"] = len(raw)
    report["raw_flags"] = sorted({f for r in raw for f in r.get("flags", [])})
    report["raw_llm_jsonl"] = str(raw_path)
    report["integration_pass"] = all(c.get("pass") for c in report["checks"].values())
    report["behavior_observations"] = {
        "multi_tool": report["checks"].get("multi_tool", {}).get("behavior_observation")}
    (out_dir / "probe.json").write_text(json.dumps(report, indent=2, default=str))
    return report


def latest_passing(cfg: dict) -> dict | None:
    """Most recent probe that passed with the same model and args (used as a gate)."""
    if not PROBE_DIR.exists():
        return None
    for d in sorted(PROBE_DIR.iterdir(), reverse=True):
        p = d / "probe.json"
        if p.exists():
            r = json.loads(p.read_text())
            if r.get("model") == cfg["agent_llm"] and r.get("llm_args") == cfg["agent_llm_args"]:
                return r if r.get("integration_pass") else None
    return None


def main(argv: list[str] | None = None) -> int:
    cfg = json.loads((PROJECT_ROOT / "config" / "baseline_local.json").read_text())
    r = run_probe(cfg)
    for name, c in r["checks"].items():
        print(f"{name:13s} integration {'PASS' if c.get('pass') else 'FAIL'}  {c.get('reason') or ''}")
    print(f"behavior (not gated): {json.dumps(r['behavior_observations'])}")
    print(f"continuation history: {r['checks'].get('continuation', {}).get('history_source')}")
    print(f"ollama: {json.dumps({k: r['ollama'].get(k) for k in ('server_version', 'digest', 'details', 'capabilities', 'error', 'show_error')})}")
    print(f"raw flags: {r['raw_flags']}\nreport: {PROBE_DIR / r['stamp'] / 'probe.json'}")
    return 0 if r["integration_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
