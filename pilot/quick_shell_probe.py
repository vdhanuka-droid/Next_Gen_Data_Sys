"""Measure quick read-only shell commands on the real workspaces.

Commands are representative SHAPES written here, not commands taken from the traces:
trace content is untrusted and is never executed.
"""
import json, statistics, subprocess, time
from pathlib import Path
ROOT = Path("/Users/vaibhavdhanuka/parallel-tools-pilot/external/audit/execution_experiment")
REPOS = {"aws-cli": ROOT/"aws-cli-7413/workspace/repo", "checkov": ROOT/"coding-o54347-p054/workspace/repo"}
SHAPES = {
    "ls_dir":      ["ls", "-la", "tests"],
    "cat_file":    ["cat", "setup.py"],
    "head_file":   ["head", "-n", "100", "setup.py"],
    "wc_tree":     ["sh", "-c", "wc -l $(find . -name '*.py' | head -200) | tail -1"],
    "grep_recurse":["grep", "-rn", "def test_", "tests"],
    "find_name":   ["find", ".", "-name", "*.py"],
}
REPS = 11
out = {}
for rname, repo in REPOS.items():
    if not repo.exists():
        continue
    for shape, argv in SHAPES.items():
        ts = []
        for _ in range(REPS):
            t = time.perf_counter()
            subprocess.run(argv, cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ts.append(time.perf_counter() - t)
        out[f"{rname}:{shape}"] = {"median_s": round(statistics.median(ts), 4),
                                   "min_s": round(min(ts), 4), "max_s": round(max(ts), 4), "n": REPS}
        print(f"{rname:8s} {shape:14s} median={statistics.median(ts):.4f}s  "
              f"min={min(ts):.4f} max={max(ts):.4f}", flush=True)
allm = [v["median_s"] for v in out.values()]
print(f"\nacross shapes: min={min(allm):.4f} median={statistics.median(allm):.4f} max={max(allm):.4f}")
Path("/private/tmp/claude-501/-Users-vaibhavdhanuka/7e257afb-0ef9-4ae5-b499-b346129cb04d/scratchpad/quick_shell.json").write_text(json.dumps(out, indent=1))
