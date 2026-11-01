import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(scope="session")
def scripted_run(tmp_path_factory):
    """Run the real `tau2 run` path offline with a scripted LLM; return the run dir."""
    import tau2.utils.llm_utils as llm_utils
    from scripted_llm import FIXTURE_TASK_ID, ScriptedCompletion

    from pilot import run_tau2

    run_dir = tmp_path_factory.mktemp("scripted") / "run"
    fake = ScriptedCompletion()
    orig = llm_utils.completion
    llm_utils.completion = fake
    os.environ.setdefault("OPENAI_API_KEY", "")  # never used: completion is replaced
    try:
        rc = run_tau2.main(
            [
                "--domain", "airline",
                "--agent", "llm_agent",
                "--agent-llm", "scripted-agent",
                "--user-llm", "scripted-user",
                "--task-ids", FIXTURE_TASK_ID,
                "--num-trials", "1",
                "--max-concurrency", "1",
                "--max-retries", "0",
                "--communicate-scorer", "substring",
                "--save-to", str(run_dir),
            ]
        )
    finally:
        llm_utils.completion = orig
    assert rc == 0
    return run_dir, fake
