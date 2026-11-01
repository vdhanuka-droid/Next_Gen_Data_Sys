"""Instrumented wrapper around `tau2 run`.

Usage (from the project root, with the tau2 venv's python):
    python -m pilot.run_tau2 --save-to runs/<name> <any other `tau2 run` args>

Behavior is that of upstream `tau2 run` except that:
  * timing events are written to <save-to>/pilot_timing_events.jsonl,
  * a provenance manifest is written to <save-to>/pilot_manifest.json,
  * the extra agent `llm_agent_parallel_hint` is registered (only used if
    selected with --agent),
  * --save-to is resolved to an absolute path so results land under runs/,
  * `--pilot-profile local` (consumed here, not passed to tau2) installs the
    local-only guard and raw-response capture from pilot.local_llm and records
    the Ollama server/model identity in the manifest.
"""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from pilot import PROJECT_ROOT, VENDOR_TAU2, agents, instrument, local_llm

# Names only; values are never recorded.
CREDENTIAL_ENV_VARS = [
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "AZURE_API_KEY",
]


def _git(cwd: Path, *args: str) -> str | None:
    try:
        return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()
    except Exception:
        return None


def _sha256_file(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def build_manifest(argv: list[str], save_dir: Path, profile: str = "openai",
                   local_cfg: dict | None = None) -> dict:
    pinned = json.loads((PROJECT_ROOT / "config" / "pinned.json").read_text())
    upstream_head = _git(VENDOR_TAU2, "rev-parse", "HEAD")
    return {
        "created_wall": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "save_dir": str(save_dir),
        "tau2_argv": argv,
        "upstream": {
            "repo": pinned["upstream"]["repo"],
            "pinned_commit": pinned["upstream"]["commit"],
            "checked_out_commit": upstream_head,
            "matches_pin": upstream_head == pinned["upstream"]["commit"],
            "dirty_files": (_git(VENDOR_TAU2, "status", "--porcelain") or "").splitlines(),
        },
        "project": {
            "commit": _git(PROJECT_ROOT, "rev-parse", "HEAD"),
            "dirty_files": (_git(PROJECT_ROOT, "status", "--porcelain") or "").splitlines(),
        },
        "config_files": {
            p: _sha256_file(PROJECT_ROOT / p)
            for p in ["config/pinned.json", "config/task_selection.json", "config/baseline.json",
                      "config/baseline_local.json"]
        },
        "profile": profile,
        "effective_settings": _effective_settings(argv),
        "local_runtime": (
            local_llm.ollama_info(local_cfg["agent_llm_args"]["api_base"], local_cfg["local"]["ollama_model"])
            if local_cfg else None
        ),
        "prompts": agents.prompt_provenance(),
        "credential_env_vars_present": [v for v in CREDENTIAL_ENV_VARS if os.environ.get(v)],
        "python": sys.version,
        "platform": platform.platform(),
        "packages": {p: md.version(p) for p in ["tau2", "litellm", "pydantic"]},
        "instrumentation": {
            "schema": instrument.SCHEMA,
            "clock_monotonic": "time.perf_counter_ns",
            "clock_wall": "time.time_ns",
        },
    }


def _effective_settings(argv: list[str]) -> dict:
    """Model and run settings exactly as passed to tau2 (JSON args decoded)."""
    out, i = {}, 0
    while i < len(argv):
        if argv[i].startswith("--") and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
            key, val = argv[i][2:].replace("-", "_"), argv[i + 1]
            if key.endswith("_args") or key == "communicate_judge":
                val = json.loads(val)
            out[key] = val
            i += 2
        else:
            out[argv[i].lstrip("-").replace("-", "_")] = True
            i += 1
    return out


def _extract_save_to(argv: list[str]) -> tuple[list[str], Path]:
    out = list(argv)
    for flag in ("--save-to", "--output"):
        if flag in out:
            i = out.index(flag)
            p = Path(out[i + 1])
            p = p if p.is_absolute() else (PROJECT_ROOT / p)
            out[i + 1] = str(p.resolve())
            return out, p.resolve()
    raise SystemExit("pilot.run_tau2 requires --save-to <dir> (e.g. runs/calibration/smoke)")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "run":
        argv = argv[1:]
    profile = "openai"
    if "--pilot-profile" in argv:
        i = argv.index("--pilot-profile")
        profile = argv[i + 1]
        del argv[i:i + 2]
    if profile not in ("openai", "local"):
        raise SystemExit(f"unknown --pilot-profile {profile!r}")
    argv, save_dir = _extract_save_to(argv)
    if (save_dir / "results.json").exists():
        raise SystemExit(f"{save_dir}/results.json exists; refusing to resume/overwrite.")
    save_dir.mkdir(parents=True, exist_ok=True)

    agents.register()
    instrument.install(save_dir / "pilot_timing_events.jsonl")
    local_cfg = None
    if profile == "local":
        local_cfg = json.loads((PROJECT_ROOT / "config" / "baseline_local.json").read_text())
        local_llm.install_guard(local_cfg["local"], save_dir / "pilot_raw_llm.jsonl")
    manifest = build_manifest(argv, save_dir, profile, local_cfg)
    (save_dir / "pilot_manifest.json").write_text(json.dumps(manifest, indent=2))
    if not manifest["upstream"]["matches_pin"]:
        print("WARNING: vendor/tau2-bench is not at the pinned commit", file=sys.stderr)

    from tau2.cli import main as tau2_main

    sys.argv = ["tau2", "run", *argv]
    instrument.emit("run_start", argv=argv)
    try:
        rc = tau2_main()
    finally:
        instrument.emit("run_end")
    return rc or 0


if __name__ == "__main__":
    sys.exit(main())
