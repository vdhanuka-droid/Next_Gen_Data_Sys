#!/usr/bin/env python3
"""Post-hoc check: did killing a test suite mid-trial leave anything in gitignored paths?

The speculation harness's state check (spec_agent.fingerprint) is
`git status --porcelain --untracked-files=all`, which does not see gitignored files. A pytest
process terminated mid-run could in principle leave a damaged cache there unnoticed.

This script reruns nothing. It is read-only. For every trial it reads the recorded
wall_clock_start and total_latency_s, then attributes every gitignored file in the workspace to
the trial window its mtime falls in, and validates every .pyc under the interpreter that wrote it.

Usage:  python3 pilot/check_ignored_state.py
"""
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXP = PROJECT_ROOT / "external/audit/execution_experiment"

WORKSPACES = [
    ("aws-cli", EXP / "aws-cli-7413/workspace",
     [EXP / "aws-cli-7413/runs_e2e/spec_D", EXP / "aws-cli-7413/runs_e2e/spec_D_cancel"]),
    ("checkov", EXP / "coding-o54347-p054/workspace",
     [EXP / "coding-o54347-p054/runs_e2e/spec_D"]),
]

SUSPECT = (".tmp", ".part", ".lock", "~")

PYC_VALIDATOR = r'''
import importlib.util, marshal, os, sys
root, mine, bad, foreign, n = sys.argv[1], importlib.util.MAGIC_NUMBER, 0, 0, 0
for dp, _, fns in os.walk(root):
    if os.path.basename(dp) != "__pycache__":
        continue
    for f in fns:
        if not f.endswith(".pyc"):
            continue
        p = os.path.join(dp, f)
        b = open(p, "rb").read()
        n += 1
        if b[:4] != mine:
            foreign += 1; print("FOREIGN-MAGIC", p, b[:4].hex()); continue
        if len(b) < 17:
            bad += 1; print("TRUNCATED-HEADER", p, len(b)); continue
        try:
            marshal.loads(b[16:])
        except Exception as e:
            bad += 1; print("UNMARSHALABLE", p, type(e).__name__, e)
print(json.dumps({"interpreter": sys.version.split()[0], "cache_tag": sys.implementation.cache_tag,
                  "pyc_total": n, "malformed": bad, "foreign_magic": foreign})
      if (json := __import__("json")) else "")
'''


def trials(dirs):
    """Every trial with a recorded wall-clock window, in start order."""
    out = []
    for d in dirs:
        for tj in sorted(d.rglob("trial.json")):
            t = json.loads(tj.read_text())
            if not t.get("wall_clock_start"):
                continue
            start = dt.datetime.strptime(t["wall_clock_start"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
            killed = t.get("killed_processes") or []
            cancel = t.get("cancellation") or {}
            out.append({
                "dir": str(tj.parent.relative_to(EXP)),
                "cond": t["condition"],
                "start": start,
                # the window runs to the end of cleanup, after which no tool process survives
                "end": start + t["total_latency_s"] + (t.get("spec_drain_s") or 0),
                "killed_a_process": bool(killed) or bool(cancel.get("triggered")),
                "fingerprint_unchanged": t.get("git_fingerprint_unchanged"),
                "leftovers": t.get("leftover_processes_after_cleanup") or [],
            })
    return sorted(out, key=lambda x: x["start"])


def ignored_files(repo):
    """Every gitignored file under the workspace, plus any tracked/untracked change."""
    r = subprocess.run(["git", "status", "--porcelain", "--ignored=matching", "-uall"],
                       cwd=repo, capture_output=True, text=True, check=True)
    files, dirty = [], []
    for ln in r.stdout.splitlines():
        code, path = ln[:2], ln[3:].strip().strip('"')
        if code != "!!":
            dirty.append(ln)
            continue
        p = repo / path
        if path.endswith("/"):
            for dirpath, _, names in os.walk(p):
                files += [Path(dirpath) / n for n in names]
        elif p.is_file():
            files.append(p)
    return files, dirty


def main():
    failures = []
    for name, workspace, run_dirs in WORKSPACES:
        repo, venv_py = workspace / "repo", workspace / "venv/bin/python"
        print(f"\n{'=' * 78}\n{name}  {repo.relative_to(PROJECT_ROOT)}\n{'=' * 78}")
        if not repo.exists():
            print("  workspace missing (external/ is gitignored); skipped")
            continue

        ts = trials(run_dirs)
        killing = [t for t in ts if t["killed_a_process"]]
        conds = {}
        for t in ts:
            conds[t["cond"]] = conds.get(t["cond"], 0) + 1
        print(f"trials with a recorded window: {len(ts)}  {conds}")
        print(f"trials that terminated a pytest process: {len(killing)}")
        if ts:
            print(f"span: {dt.datetime.fromtimestamp(ts[0]['start'])} .. "
                  f"{dt.datetime.fromtimestamp(ts[-1]['end'])}")
        broken = [t for t in ts if not t["fingerprint_unchanged"] or t["leftovers"]]
        print(f"trials with a changed fingerprint or leftover process: {len(broken)}")
        failures += [f"{name}: {t['dir']} fingerprint/leftovers" for t in broken]

        files, dirty = ignored_files(repo)
        print(f"\ntracked/untracked changes now: {len(dirty)}")
        for d in dirty:
            print("   ", d)
        print(f"gitignored files present: {len(files)}")

        during, outside = {}, []
        for f in files:
            m = f.stat().st_mtime
            hit = next((t for t in ts if t["start"] <= m <= t["end"]), None)
            (outside if hit is None else during.setdefault((hit["dir"], hit["cond"], hit["killed_a_process"]), [])
             ).append(f if hit is None else f)
        in_killed = sum(len(v) for (_, _, k), v in during.items() if k)
        print(f"\nwritten during a trial that KILLED a process: {in_killed}")
        for (d, c, k), v in sorted(during.items()):
            print(f"   {'KILLED ' if k else 'no kill'} {c:15s} {d:52s} {len(v)} file(s)")
            for f in v[:5]:
                print(f"        {f.relative_to(repo)}")
        print(f"written during a trial with no kill: {sum(len(v) for (_, _, k), v in during.items() if not k)}")
        print(f"written outside every trial window: {len(outside)}")
        if outside:
            mt = [f.stat().st_mtime for f in outside]
            print(f"   mtime range: {dt.datetime.fromtimestamp(min(mt))} .. "
                  f"{dt.datetime.fromtimestamp(max(mt))}")
        if in_killed:
            failures.append(f"{name}: {in_killed} gitignored file(s) written during a killed trial")

        suspect = [f for f in files
                   if f.stat().st_size == 0
                   or f.name.startswith(".nfs")
                   or any(s in f.name for s in SUSPECT)]
        caches = [p for p in repo.rglob(".pytest_cache")] + \
                 [p for p in repo.rglob(".coverage")] + \
                 [p for p in repo.rglob("*.junit.xml")]
        print(f"\nzero-byte / partial / lock-looking ignored files: {len(suspect)}")
        for f in suspect[:10]:
            print("   ", f.relative_to(repo))
        print(f".pytest_cache / coverage data / junit inside the repo: "
              f"{[str(p.relative_to(repo)) for p in caches] or 'none'}")
        failures += [f"{name}: suspect ignored file {f}" for f in suspect]
        failures += [f"{name}: cache artefact in repo {p}" for p in caches]

        # every .pyc re-read under the interpreter that wrote it
        if venv_py.exists():
            r = subprocess.run([str(venv_py), "-I", "-c", PYC_VALIDATOR, str(repo)],
                               capture_output=True, text=True)
            lines = [l for l in r.stdout.splitlines() if l.strip()]
            print(f"\npyc validation: {lines[-1] if lines else r.stderr.strip()}")
            for l in lines[:-1]:
                print("   ", l)
                failures.append(f"{name}: {l}")
        else:
            print(f"\npyc validation skipped: {venv_py} missing")

    print(f"\n{'=' * 78}")
    print("FAILURES:" if failures else "No gitignored artefact attributable to a killed process.")
    for f in failures:
        print("  -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
