"""Scripted stand-in for litellm.completion, used only by offline tests.

It lets the real tau2 CLI -> Orchestrator -> LLMAgent -> generate ->
environment path run with zero provider calls. The script is synthetic; its
output is a pipeline fixture, never a research trace.

Agent calls are recognized by `tools` being non-empty (airline has no user
tools). The agent script includes one 3-call batch containing an erroring
call, to exercise batching, error handling and result association.
"""

from __future__ import annotations

import json
import time

from litellm import ModelResponse

USER_ID = "emma_kim_9957"  # airline task "0"
FIXTURE_TASK_ID = "0"
MODEL_DELAY_S = 0.02

AGENT_SCRIPT = [
    [("get_user_details", {"user_id": USER_ID})],
    [
        ("get_reservation_details", {"reservation_id": "EHGLP3"}),
        ("get_reservation_details", {"reservation_id": "NOPE00"}),  # -> error
        ("get_reservation_details", {"reservation_id": "66EEUA"}),
    ],
    "I found your reservations EHGLP3 and 66EEUA. Anything else?",
]
USER_SCRIPT = [
    f"Hi, my user id is {USER_ID}. Can you look up my reservations?",
    "No, that's all. ###STOP###",
]


class ScriptedCompletion:
    def __init__(self):
        self.agent_i = 0
        self.user_i = 0
        self.calls: list[dict] = []

    def __call__(self, model, messages, tools=None, tool_choice=None, **kwargs):
        time.sleep(MODEL_DELAY_S)
        is_agent = bool(tools)
        self.calls.append({"role": "agent" if is_agent else "user", "model": model})
        if is_agent:
            step = AGENT_SCRIPT[self.agent_i]
            k = self.agent_i
            self.agent_i += 1
        else:
            step = USER_SCRIPT[self.user_i]
            k = self.user_i
            self.user_i += 1
        rid = f"scripted-{'agent' if is_agent else 'user'}-{k}"
        if isinstance(step, str):
            message = {"role": "assistant", "content": step}
            finish = "stop"
        else:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{k}_{j}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for j, (name, args) in enumerate(step)
                ],
            }
            finish = "tool_calls"
        return ModelResponse(
            id=rid,
            model=model,
            choices=[{"index": 0, "finish_reason": finish, "message": message}],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )
