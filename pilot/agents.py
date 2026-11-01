"""Prompt variants for the later prompting comparison.

Three primary conditions (config/prompt_comparison.json):
  original            upstream `llm_agent`, policy unchanged (forbids batching)
  batching_permitted  upstream instruction; the policy's one-call clause removed
  batching_encouraged policy clause removed + the parallel hint appended
Secondary, optional: hint appended under the ORIGINAL policy (instruction
conflicts with policy). Nothing else (tools, llm args, executor) differs.
"""

from __future__ import annotations

import hashlib

PARALLEL_HINT = (
    "Before issuing tools, identify calls whose arguments and prerequisites are "
    "already available and whose execution does not depend on or conflict with "
    "another call. When those calls are required regardless of one another's "
    "results, issue them together. Preserve information dependencies, conditional "
    "checks, and state-changing operation order."
)

PARALLEL_HINT_AGENT_NAME = "llm_agent_parallel_hint"
RELAXED_POLICY_AGENT_NAME = "llm_agent_parallel_hint_relaxed_policy"  # batching_encouraged
PERMITTED_AGENT_NAME = "llm_agent_relaxed_policy"  # batching_permitted

# airline/policy.md:11 (also telecom main_policy.md:9). The permitted and encouraged
# conditions relax only its first clause. They alter benchmark inputs and are not
# leaderboard-comparable.
POLICY_ONE_CALL_SENTENCE = (
    "You should only make one tool call at a time, and if you make a tool call, "
    "you should not respond to the user simultaneously."
)
POLICY_RELAXED_SENTENCE = "If you make a tool call, you should not respond to the user simultaneously."


def relax_policy(policy: str) -> str:
    if policy.count(POLICY_ONE_CALL_SENTENCE) != 1:
        raise ValueError("expected exactly one 'one tool call at a time' sentence in the policy")
    return policy.replace(POLICY_ONE_CALL_SENTENCE, POLICY_RELAXED_SENTENCE)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def hinted_instruction() -> str:
    from tau2.agent.llm_agent import AGENT_INSTRUCTION

    return AGENT_INSTRUCTION + "\n\n" + PARALLEL_HINT


def prompt_provenance() -> dict:
    """Instruction text and hashes for both variants (policy text is domain-specific)."""
    from tau2.agent.llm_agent import AGENT_INSTRUCTION, SYSTEM_PROMPT

    return {
        "system_prompt_template": SYSTEM_PROMPT,
        "variants": {
            "original": {
                "agent": "llm_agent",
                "agent_instruction": AGENT_INSTRUCTION,
                "sha256": _sha(AGENT_INSTRUCTION),
            },
            "parallel_hint": {
                "agent": PARALLEL_HINT_AGENT_NAME,
                "agent_instruction": hinted_instruction(),
                "sha256": _sha(hinted_instruction()),
            },
            "batching_permitted": {
                "agent": PERMITTED_AGENT_NAME,
                "agent_instruction": AGENT_INSTRUCTION,
                "sha256": _sha(AGENT_INSTRUCTION),
                "policy_edit": {"from": POLICY_ONE_CALL_SENTENCE, "to": POLICY_RELAXED_SENTENCE},
            },
            "batching_encouraged": {
                "agent": RELAXED_POLICY_AGENT_NAME,
                "agent_instruction": hinted_instruction(),
                "sha256": _sha(hinted_instruction()),
                "policy_edit": {"from": POLICY_ONE_CALL_SENTENCE, "to": POLICY_RELAXED_SENTENCE},
            },
        },
    }


def register() -> None:
    """Register the variant agents with the tau2 registry (idempotent)."""
    from tau2.agent.llm_agent import SYSTEM_PROMPT, LLMAgent
    from tau2.registry import registry

    if PARALLEL_HINT_AGENT_NAME in registry.get_agents():
        return

    class ParallelHintLLMAgent(LLMAgent):
        @property
        def system_prompt(self) -> str:
            return SYSTEM_PROMPT.format(
                domain_policy=self.domain_policy,
                agent_instruction=hinted_instruction(),
            )

    def factory(relaxed: bool, hinted: bool = True):
        cls = ParallelHintLLMAgent if hinted else LLMAgent

        def create(tools, domain_policy, **kwargs):
            return cls(
                tools=tools,
                domain_policy=relax_policy(domain_policy) if relaxed else domain_policy,
                llm=kwargs.get("llm"),
                llm_args=kwargs.get("llm_args"),
                additional_stop_tool_names=kwargs.get(
                    "additional_stop_tool_names", frozenset()
                ),
            )

        return create

    registry.register_agent_factory(factory(False), PARALLEL_HINT_AGENT_NAME)
    registry.register_agent_factory(factory(True), RELAXED_POLICY_AGENT_NAME)
    registry.register_agent_factory(factory(True, hinted=False), PERMITTED_AGENT_NAME)
