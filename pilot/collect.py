"""Collect baseline traces with the fixed configuration (config/baseline.json).

  python -m pilot.collect smoke          # 1 attempt: the smoke-test task (first calibration task)
  python -m pilot.collect calibration    # remaining calibration tasks, 1 attempt each
  python -m pilot.collect main           # the 17 main tasks (only after calibration is validated)
  python -m pilot.collect compare --arm batching_permitted   # later prompting comparison, all 20 tasks
  python -m pilot.collect diagnostic --task 37 --arm batching_permitted   # one unplanned exploratory run
  python -m pilot.collect diagnostic --plan config/diagnostic_plans/<name>.json
      # predeclared repetitions: runs every remaining planned attempt, in plan order,
      # regardless of outcomes. Unplanned repeats of a task/arm are refused.
      # Every attempt gets a unique, append-only attempt_id (<phase>:<arm>:task<id>:aNNN).

  --profile openai (default): config/baseline.json, outputs under runs/
  --profile local: config/baseline_local.json (Ollama), outputs under runs/local/;
                   requires a passing `python -m pilot.probe_local` for the same
                   model, args and Ollama model digest

Each task runs in its own subprocess and its own run directory
runs/<phase>/<task>__<stamp>/ and is normalized afterwards. Every attempt,
including failures, is appended to runs/attempts.jsonl. There is no automatic
retry. The calibration phase is hard-capped at 3 attempts in total.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from pilot import PROJECT_ROOT
from pilot.agents import PARALLEL_HINT_AGENT_NAME, PERMITTED_AGENT_NAME, RELAXED_POLICY_AGENT_NAME

RUNS = PROJECT_ROOT / "runs"
ATTEMPTS = RUNS / "attempts.jsonl"
PROFILES = {
    "openai": ("baseline.json", RUNS),
    "local": ("baseline_local.json", RUNS / "local"),
}
CALIBRATION_ATTEMPT_CAP = 3
ARMS = {
    "original": "llm_agent",
    "batching_permitted": PERMITTED_AGENT_NAME,
    "batching_encouraged": RELAXED_POLICY_AGENT_NAME,
    "hint_under_original_policy": PARALLEL_HINT_AGENT_NAME,  # secondary, optional
}


def tau2_args(cfg: dict, agent: str, task_id: str, save_to: Path) -> list[str]:
    return [
        "--domain", cfg["domain"],
        "--agent", agent,
        "--agent-llm", cfg["agent_llm"],
        "--agent-llm-args", json.dumps(cfg["agent_llm_args"]),
        "--user", cfg["user"],
        "--user-llm", cfg["user_llm"],
        "--user-llm-args", json.dumps(cfg["user_llm_args"]),
        "--task-split-name", "base",
        "--task-ids", task_id,
        "--num-trials", str(cfg["num_trials"]),
        "--seed", str(cfg["seed"]),
        "--max-concurrency", str(cfg["max_concurrency"]),
        "--max-retries", str(cfg["max_retries"]),
        "--max-steps", str(cfg["max_steps"]),
        "--max-errors", str(cfg["max_errors"]),
        "--save-to", str(save_to),
    ] + (["--communicate-judge", json.dumps(cfg["communicate_judge"])] if cfg.get("communicate_judge") else [])


def prior_attempts(phase: str, attempts: Path = ATTEMPTS) -> list[dict]:
    if not attempts.exists():
        return []
    return [a for a in map(json.loads, attempts.read_text().splitlines()) if a["phase"] == phase]


def local_preflight(cfg: dict) -> str | None:
    """Reason the local profile cannot run, or None."""
    from pilot.local_llm import ollama_info
    from pilot.probe_local import latest_passing

    info = ollama_info(cfg["agent_llm_args"]["api_base"], cfg["local"]["ollama_model"])
    if info.get("error"):
        return f"Ollama not reachable at {info['api_base']}: {info['error']}"
    if not info.get("installed"):
        return f"model {cfg['local']['ollama_model']} not installed (ollama pull {cfg['local']['ollama_model']})"
    probe = latest_passing(cfg)
    if probe is None:
        return "no passing probe for this model/args; run `python -m pilot.probe_local` first"
    if probe["ollama"].get("digest") != info.get("digest"):
        return "model digest changed since the last passing probe; re-run pilot.probe_local"
    return None


def attempt_number(phase: str, arm: str, task_id: str, attempts: Path) -> int:
    """1 + all prior attempts (any status) for this phase/arm/task; numbers are never reused."""
    return 1 + sum(1 for a in prior_attempts(phase, attempts) if a["arm"] == arm and a["task_id"] == task_id)


def load_plan(path: str) -> dict:
    """A predeclared repetition plan; its hash and git status are recorded with each attempt."""
    import hashlib
    plan_path = (PROJECT_ROOT / path).resolve() if not Path(path).is_absolute() else Path(path)
    plan = json.loads(plan_path.read_text())
    for k in ("name", "created", "rationale", "runs"):
        if k not in plan:
            raise SystemExit(f"plan {plan_path} lacks {k!r}")
    if plan["name"].startswith("EXAMPLE"):
        raise SystemExit("EXAMPLE plans are format references and cannot be run")
    for r in plan["runs"]:
        if r["arm"] not in ARMS or int(r["repetitions"]) < 1:
            raise SystemExit(f"bad plan entry {r}")
    rel = str(plan_path.relative_to(PROJECT_ROOT))
    status = subprocess.run(["git", "status", "--porcelain", "--", rel], cwd=PROJECT_ROOT,
                            capture_output=True, text=True).stdout.strip()
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=PROJECT_ROOT,
                             capture_output=True).returncode == 0
    plan["_meta"] = {"path": rel, "sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
                     "committed_unchanged": tracked and not status}
    return plan


def run_one(phase: str, arm: str, task_id: str, cfg: dict, dry_run: bool,
            profile: str = "openai", plan: dict | None = None) -> dict:
    runs_root = PROFILES[profile][1]
    attempts = runs_root / "attempts.jsonl"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    sub = f"{phase}/{arm}" if phase in ("compare", "diagnostic") else phase
    n = attempt_number(phase, arm, task_id, attempts)
    attempt_id = f"{phase}:{arm}:task{task_id}:a{n:03d}"
    suffix = f"__a{n:03d}" if phase == "diagnostic" else ""
    save_to = (RUNS / "_scratch" if dry_run else runs_root) / sub / f"task{task_id}{suffix}__{stamp}"
    cmd = [sys.executable, "-m", "pilot.run_tau2", *tau2_args(cfg, ARMS[arm], task_id, save_to)]
    if profile != "openai":
        cmd += ["--pilot-profile", profile]
    # macOS idle sleep pauses the run and the monotonic clock (seen in the first local
    # smoke run); `caffeinate -i` holds a no-idle-sleep assertion for the subprocess.
    keep_awake = sys.platform == "darwin" and shutil.which("caffeinate") is not None
    if keep_awake and not dry_run:
        cmd = ["caffeinate", "-i", *cmd]
    if dry_run:
        cmd.append("--dry-run")
    print("+", " ".join(cmd), flush=True)
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=PROJECT_ROOT)
    rec = {"attempt_id": attempt_id, "attempt_no": n,
           "plan": ({"name": plan["name"], **plan["_meta"]} if plan else None),
           "profile": profile, "phase": phase, "arm": arm, "task_id": task_id, "run_dir": str(save_to),
           "exit_code": proc.returncode, "dry_run": dry_run, "wall_s": time.time() - t0,
           "started": stamp, "caffeinate": keep_awake and not dry_run}
    results = save_to / "results.json"
    if results.exists() and not dry_run:
        r = json.loads(results.read_text())
        sims = r.get("simulations") or []
        rec["n_simulations"] = len(sims)
        if sims:
            rec["termination_reason"] = sims[0].get("termination_reason")
            rec["reward"] = (sims[0].get("reward_info") or {}).get("reward")
        from pilot.normalize import normalize_run
        rec["normalized"] = [str(p) for p in normalize_run(save_to)]
    raw_log = save_to / "pilot_raw_llm.jsonl"
    if raw_log.exists():
        from pilot.local_llm import load_raw
        raw = load_raw(raw_log)
        rec["n_raw_model_responses"] = len(raw)
        rec["raw_flags"] = {f: sum(f in r.get("flags", []) for r in raw)
                            for f in sorted({f for r in raw for f in r.get("flags", [])})}
    rec["status"] = "ok" if rec.get("n_simulations") else ("dry_run" if dry_run else "infrastructure_failure")
    if not dry_run:
        runs_root.mkdir(parents=True, exist_ok=True)
        with open(attempts, "a") as f:
            f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec, indent=2))
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("phase", choices=["smoke", "calibration", "main", "compare", "diagnostic"])
    ap.add_argument("--task", help="diagnostic phase only: the single task id")
    ap.add_argument("--plan", help="diagnostic phase only: predeclared repetition plan (JSON)")
    ap.add_argument("--arm", choices=list(ARMS), default="original")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--profile", choices=list(PROFILES), default="openai")
    args = ap.parse_args(argv)

    cfg_name, runs_root = PROFILES[args.profile]
    attempts = runs_root / "attempts.jsonl"
    cfg = json.loads((PROJECT_ROOT / "config" / cfg_name).read_text())
    sel = json.loads((PROJECT_ROOT / "config" / "task_selection.json").read_text())
    missing = [v for v in cfg["required_env"] if not os.environ.get(v)]
    if missing and not args.dry_run:
        print(f"Missing environment variable(s): {missing}. Set them (e.g. export OPENAI_API_KEY=...) "
              f"and re-run. No traces were collected.", file=sys.stderr)
        return 2
    if args.profile == "local" and not args.dry_run:
        reason = local_preflight(cfg)
        if reason:
            print(f"Local profile not ready: {reason}. No traces were collected.", file=sys.stderr)
            return 2
    if args.phase not in ("compare", "diagnostic") and args.arm != "original":
        raise SystemExit("baseline phases use the original prompt only")

    if args.phase in ("smoke", "calibration"):
        done = {a["task_id"] for a in prior_attempts("calibration", attempts) if a["status"] == "ok"}
        n_prior = len(prior_attempts("calibration", attempts))
        tasks = [sel["smoke_test_task"]] if args.phase == "smoke" else [t for t in sel["calibration"] if t not in done]
        if args.phase == "calibration" and sel["smoke_test_task"] not in done:
            raise SystemExit("run `python -m pilot.collect smoke` first and inspect it")
        if n_prior + len(tasks) > CALIBRATION_ATTEMPT_CAP and not args.dry_run:
            raise SystemExit(f"calibration cap: {n_prior} prior attempt(s) + {len(tasks)} > "
                             f"{CALIBRATION_ATTEMPT_CAP}. Investigate failures in {attempts} first.")
        phase = "calibration"
    elif args.phase == "main":
        tasks, phase = sel["main"], "main"
    elif args.phase == "diagnostic":
        phase = "diagnostic"
        prior = prior_attempts("diagnostic", attempts)
        if args.plan:
            plan = load_plan(args.plan)
            if not plan["_meta"]["committed_unchanged"] and not args.dry_run:
                raise SystemExit(f"plan {plan['_meta']['path']} must be committed unchanged before running "
                                 "(evidence that it was predeclared)")
            queue = []
            for r in plan["runs"]:
                done = sum(1 for a in prior if (a.get("plan") or {}).get("sha256") == plan["_meta"]["sha256"]
                           and a["task_id"] == r["task"] and a["arm"] == r["arm"])
                queue += [(r["task"], r["arm"])] * (int(r["repetitions"]) - done)
            for t, arm in queue:
                if t not in sel["calibration"] + sel["main"]:
                    raise SystemExit(f"plan task {t} is not a selected task id")
            recs = [run_one(phase, arm, t, cfg, args.dry_run, args.profile, plan) for t, arm in queue]
            print(f"plan {plan['name']}: ran {len(recs)} remaining attempt(s)")
            return 0 if all(r["status"] in ("ok", "dry_run") for r in recs) else 1
        if args.task not in sel["calibration"] + sel["main"]:
            raise SystemExit("diagnostic --task must be one of the selected task ids")
        if any(a["task_id"] == args.task and a["arm"] == args.arm and not a.get("plan") for a in prior):
            raise SystemExit(f"an unplanned diagnostic attempt for task {args.task} / arm {args.arm} exists; "
                             "predeclare repetitions with --plan instead of re-running ad hoc")
        tasks = [args.task]
    else:
        tasks, phase = sel["calibration"] + sel["main"], "compare"

    recs = [run_one(phase, args.arm, t, cfg, args.dry_run, args.profile) for t in tasks]
    return 0 if all(r["status"] in ("ok", "dry_run") for r in recs) else 1


if __name__ == "__main__":
    sys.exit(main())
