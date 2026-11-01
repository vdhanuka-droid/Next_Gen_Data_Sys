"""Local-only LLM profile support (Ollama via LiteLLM's `ollama_chat/` route).

install_guard() is used by pilot.run_tau2 (local profile) and pilot.probe_local:
  * every tau2 LLM call must use an allowed model prefix and a local api_base;
    anything else (e.g. the upstream gpt-5.5 / gpt-5.4-mini judges) raises
    LocalOnlyViolation instead of silently reaching OpenAI;
  * a pre-request size estimate raises ContextOverflowRisk rather than let
    Ollama truncate the prompt to num_ctx;
  * the raw Ollama request body and raw HTTP response text of every call are
    appended to a JSONL file, keyed by the LiteLLM response id that tau2 stores
    in AssistantMessage.raw_data["id"]. Nothing is repaired or rewritten.

Ollama/LiteLLM facts this relies on (LiteLLM 1.81.11,
litellm/llms/ollama/chat/transformation.py): unknown kwargs such as num_ctx
land in the request "options"; `think` and `keep_alive` are top-level fields;
max_tokens -> num_predict; tool_choice is dropped; tool results are sent as
{"role": "tool", "content": ...} without tool_call_id or tool_name, so Ollama
matches them to calls by order; finish_reason is always "stop"/"tool_calls",
so a truncated generation is only visible in the raw done_reason.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse


class LocalOnlyViolation(RuntimeError):
    pass


class ContextOverflowRisk(RuntimeError):
    pass


_lock = threading.Lock()
_raw_path: Optional[Path] = None
_settings: dict = {}
_installed = False


def _http_json(url: str, payload: Optional[dict] = None, timeout: float = 10.0) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def ollama_info(api_base: str, model: str) -> dict:
    """Server version and model identity (digest, quantization, capabilities)."""
    info: dict = {"api_base": api_base, "model": model}
    try:
        info["server_version"] = _http_json(f"{api_base}/api/version")["version"]
    except Exception as e:
        info["error"] = f"server unreachable: {e!r}"
        return info
    try:
        tags = _http_json(f"{api_base}/api/tags").get("models", [])
        tag = next((m for m in tags if m.get("name") == model or m.get("model") == model), None)
        info["installed"] = tag is not None
        if tag:
            info["digest"] = tag.get("digest")
            info["size_bytes"] = tag.get("size")
    except Exception as e:
        info["tags_error"] = repr(e)
    try:
        show = _http_json(f"{api_base}/api/show", {"model": model})
        info["details"] = show.get("details")
        info["capabilities"] = show.get("capabilities")
        info["parameters"] = show.get("parameters")
        info["template_sha256"] = hashlib.sha256((show.get("template") or "").encode()).hexdigest()
        mi = show.get("model_info") or {}
        info["model_context_length"] = next(
            (v for k, v in mi.items() if k.endswith(".context_length")), None)
    except Exception as e:
        info["show_error"] = repr(e)
    return info


def _check_call(model: str, kwargs: dict) -> None:
    prefixes = _settings.get("allowed_model_prefixes", ["ollama_chat/"])
    if not any(model.startswith(p) for p in prefixes):
        raise LocalOnlyViolation(
            f"local profile: model {model!r} is not local (allowed prefixes {prefixes}); "
            f"call_name={kwargs.get('call_name')!r}")
    host = urlparse(kwargs.get("api_base") or "").hostname
    if host not in _settings.get("allowed_api_hosts", ["127.0.0.1", "localhost"]):
        raise LocalOnlyViolation(f"local profile: api_base host {host!r} is not local")


def _check_size(messages: list, tools: Optional[list], kwargs: dict) -> dict:
    import litellm

    num_ctx = kwargs.get("num_ctx")
    if not num_ctx:
        raise LocalOnlyViolation("local profile: num_ctx must be set explicitly")
    est = litellm.token_counter(messages=messages) + (
        litellm.token_counter(text=json.dumps(tools)) if tools else 0)
    budget = num_ctx - int(kwargs.get("max_tokens") or 0)
    margin = _settings.get("context_overflow_margin", 1.25)
    if est * margin > budget:
        raise ContextOverflowRisk(
            f"estimated prompt {est} tokens x{margin} > num_ctx {num_ctx} - max_tokens; "
            f"refusing rather than letting Ollama truncate")
    return {"estimated_prompt_tokens_cl100k": est, "num_ctx": num_ctx}


def _append(rec: dict) -> None:
    if _raw_path is None:
        return
    with _lock:
        with open(_raw_path, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")


def install_guard(settings: dict, raw_log_path: Path) -> None:
    """Install the local-only guard and raw capture once per process."""
    global _raw_path, _settings, _installed
    _settings = dict(settings)
    _raw_path = Path(raw_log_path)
    _raw_path.parent.mkdir(parents=True, exist_ok=True)
    if _installed:
        return

    import tau2.utils.llm_utils as llm_utils
    from litellm.llms.ollama.chat.transformation import OllamaChatConfig

    orig_completion = llm_utils.completion
    orig_transform_response = OllamaChatConfig.transform_response

    def completion(model, messages, tools=None, tool_choice=None, **kwargs):
        _check_call(model, kwargs)
        _check_size(messages, tools, kwargs)
        return orig_completion(model=model, messages=messages, tools=tools,
                               tool_choice=tool_choice, **kwargs)

    def transform_response(self, model, raw_response, model_response, logging_obj,
                           request_data, *args, **kwargs):
        rec: dict = {
            "schema": "pilot.raw_llm.v1",
            "t_wall_ns": time.time_ns(),
            "request": request_data,
            "http_status": getattr(raw_response, "status_code", None),
            "raw_response_text": getattr(raw_response, "text", None),
        }
        try:
            body = raw_response.json()
            num_ctx = (request_data.get("options") or {}).get("num_ctx")
            pe, ev = body.get("prompt_eval_count"), body.get("eval_count")
            rec.update(done_reason=body.get("done_reason"), prompt_eval_count=pe,
                       eval_count=ev, num_ctx=num_ctx)
            flags = []
            if body.get("done_reason") == "length":
                flags.append("output_truncated_num_predict")
            if num_ctx and pe is not None and pe + (ev or 0) >= num_ctx:
                flags.append("context_full_possible_truncation")
            msg = body.get("message") or {}
            if not msg.get("tool_calls") and "<tool_call>" in (msg.get("content") or ""):
                flags.append("tool_call_markup_in_text_not_structured")
            rec["flags"] = flags
        except Exception as e:
            rec["parse_error"] = repr(e)
        try:
            out = orig_transform_response(self, model, raw_response, model_response, logging_obj,
                                          request_data, *args, **kwargs)
        except Exception as e:
            rec["litellm_transform_error"] = repr(e)
            _append(rec)
            raise
        rec["model_response_id"] = getattr(out, "id", None)
        rec["litellm_tool_call_ids"] = [
            tc.id for tc in (out.choices[0].message.tool_calls or [])] if out.choices else []
        _append(rec)
        return out

    llm_utils.completion = completion
    OllamaChatConfig.transform_response = transform_response
    _installed = True


def load_raw(path: Path) -> list[dict]:
    p = Path(path)
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
