"""Natural-opportunity comparison: an ordinary SWE task (the original issue), a concurrent-capable
executor in every condition, and ordinary vs batching-encouraged instructions.

  python -m pilot.natural_task fetch-instance --instance aws__aws-cli-7413
  python -m pilot.natural_task validate-instance --plan config/natural_plans/<plan>.json
  caffeinate -i python -m pilot.natural_task run --plan config/natural_plans/<plan>.json --phase smoke
  caffeinate -i python -m pilot.natural_task run --plan config/natural_plans/<plan>.json --phase measure

The user request is the original task message of the audited trace (only the repository path is
substituted); it never names the calls to batch. Every tool call the model requests is executed as
requested; nothing is forced, split or retried. Calls returned in one model response run
concurrently (limit from the plan) in BOTH conditions; only editor writes to the same path are
serialized in issue order. After the agent finishes, the instance's official tests (test_patch +
FAIL_TO_PASS + PASS_TO_PASS from nebius/SWE-rebench) decide complete-task correctness, then the
repository is reset to the base commit. Every trial is appended to
external/natural/runs/<plan name>/<phase>/trials.jsonl.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import random
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from pilot import PROJECT_ROOT
from pilot.audit import _get
from pilot.e2e_agent import FLUSH, Ollama
from pilot.exec_bench import junit_summary, plan_meta

NATURAL = PROJECT_ROOT / "external" / "natural"
SWE_REBENCH = "nebius/SWE-rebench"
MAX_OUTPUT_CHARS = 8000

TOOLS = [
    {"type": "function", "function": {
        "name": "execute_bash",
        "description": "Run a bash command in a NEW bash process whose working directory is the repository root. "
                       "Nothing persists between calls (no cd, no environment variables). Returns the exit code and "
                       "the combined stdout/stderr (long output is truncated).",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string", "description": "The bash command to run."},
            "timeout": {"type": "integer", "description": "Optional timeout in seconds (default 120, max 600)."}},
            "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "str_replace_editor",
        "description": "View, create and edit files. `view` shows a file with line numbers (optionally a "
                       "view_range [start, end]) or lists a directory two levels deep; `create` writes file_text to a "
                       "new path; `str_replace` replaces old_str (which must occur exactly once) with new_str; "
                       "`insert` inserts new_str after line insert_line. Paths are absolute or relative to the "
                       "repository root.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string", "enum": ["view", "create", "str_replace", "insert"]},
            "path": {"type": "string"},
            "file_text": {"type": "string"},
            "old_str": {"type": "string"},
            "new_str": {"type": "string"},
            "insert_line": {"type": "integer"},
            "view_range": {"type": "array", "items": {"type": "integer"}}},
            "required": ["command", "path"]}}},
    {"type": "function", "function": {
        "name": "finish",
        "description": "Call when the task is complete, with a short summary of the changes.",
        "parameters": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}}},
]
EDITOR_WRITES = {"create", "str_replace", "insert"}


# ------------------------------------------------------------------ instance metadata

def _listfield(v) -> list[str]:
    return list(v) if isinstance(v, list) else list(ast.literal_eval(v or "[]"))


def load_instance(instance_id: str) -> dict:
    p = NATURAL / "instances" / f"{instance_id}.json"
    if not p.exists():
        raise SystemExit(f"{p} missing; run fetch-instance first")
    r = json.loads(p.read_text())
    r["FAIL_TO_PASS"], r["PASS_TO_PASS"] = _listfield(r["FAIL_TO_PASS"]), _listfield(r["PASS_TO_PASS"])
    return r


def cmd_fetch_instance(args) -> int:
    url = (f"https://datasets-server.huggingface.co/filter?dataset={urllib.parse.quote(SWE_REBENCH)}"
           f"&config=default&split=test&where={urllib.parse.quote(chr(34) + 'instance_id' + chr(34) + '=' + chr(39) + args.instance + chr(39))}&length=1")
    last = None
    for attempt in range(6):  # the datasets-server filter endpoint fails transiently
        try:
            o = json.loads(_get(url, timeout=120))
            if o.get("rows"):
                break
            last = o.get("error", "no rows")
        except Exception as e:
            last = repr(e)
        time.sleep(5 * (attempt + 1))
    else:
        raise SystemExit(f"fetch failed: {last}")
    row = o["rows"][0]["row"]
    out = NATURAL / "instances" / f"{args.instance}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(row, indent=1))
    with open(NATURAL / "instances" / "fetch_log.jsonl", "a") as f:
        f.write(json.dumps({"instance_id": args.instance, "dataset": SWE_REBENCH, "split": "test",
                            "fetched": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            "sha256": hashlib.sha256(out.read_bytes()).hexdigest()}) + "\n")
    r = load_instance(args.instance)
    print(args.instance, r["base_commit"], f"FAIL_TO_PASS={len(r['FAIL_TO_PASS'])} PASS_TO_PASS={len(r['PASS_TO_PASS'])}")
    return 0


# ------------------------------------------------------------------ workspace

class Workspace:
    def __init__(self, plan: dict):
        w = plan["workspace"]
        self.repo = (PROJECT_ROOT / w["repo"]).resolve()
        self.venv_bin = (PROJECT_ROOT / w["venv"] / "bin").resolve()
        self.base = plan["instance"]["base_commit"]
        self.env = {**os.environ, "PATH": f"{self.venv_bin}:{os.environ['PATH']}"}
        self.workspace = self.repo.parent
        home = Path.home()
        # evaluation material (test_patch, gold patch, traces, transcripts, caches) the agent must not see
        self.hidden = [PROJECT_ROOT.resolve(), home / ".cache" / "huggingface", home / ".claude",
                       Path("/private/tmp/claude-501")]
        self.sandbox = "\n".join(
            ["(version 1)", "(allow default)"]
            + [f'(deny file-read* file-write* (subpath "{h}"))' for h in self.hidden]
            + [f'(allow file-read* (subpath "{self.workspace}"))', f'(allow file-write* (subpath "{self.repo}"))',
               '(deny network-outbound (remote ip "*:*"))'])

    def allowed(self, p: Path, write: bool) -> bool:
        """Editor-tool counterpart of the bash sandbox: no access to hidden roots outside the workspace,
        writes only inside the repository when under a hidden root (the venv stays read-only)."""
        inside = lambda root: p == root or root in p.parents  # noqa: E731
        if any(inside(h) for h in self.hidden):
            return inside(self.repo) if write else inside(self.workspace)
        return True

    def git(self, *a: str, check: bool = True) -> str:
        return subprocess.run(["git", *a], cwd=self.repo, capture_output=True, text=True, check=check).stdout

    def state(self) -> list[str]:
        """Tracked/untracked/ignored entries, without interpreter and test caches."""
        lines = self.git("status", "--porcelain", "--ignored", "--untracked-files=all").splitlines()
        return sorted(x for x in lines if "__pycache__" not in x and not x.endswith(".pyc")
                      and ".pytest_cache" not in x and ".hypothesis" not in x)

    def reset(self, baseline: list[str]) -> list[str]:
        self.git("reset", "-q", "--hard", self.base)
        self.git("clean", "-q", "-fd")
        for x in set(self.state()) - set(baseline):  # ignored files the run created
            p = self.repo / x[3:].strip()
            if x.startswith("!! ") and p.is_file():
                p.unlink()
        return sorted(set(self.state()) ^ set(baseline))

    def resolve(self, path: str) -> Path:
        p = Path(path)
        return (p if p.is_absolute() else self.repo / p).resolve()


def run_official_tests(ws: Workspace, inst: dict, out_dir: Path, tag: str) -> dict:
    """Apply test_patch to the current tree, run FAIL_TO_PASS + PASS_TO_PASS, and leave test files reverted."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{tag}.test_patch.diff").write_text(inst["test_patch"])
    ap = subprocess.run(["git", "apply", "-v", str(out_dir / f"{tag}.test_patch.diff")], cwd=ws.repo,
                        capture_output=True, text=True)
    if ap.returncode != 0:
        return {"test_patch_applied": False, "apply_stderr": ap.stderr[-2000:], "resolved": False}
    junit = out_dir / f"{tag}.junit.xml"
    # SWE-rebench ids come from a log parser that cuts each node id at its first space (e.g.
    # "test_find_urls[*"), so they are not always runnable node ids: run their test files instead and
    # match ids the way that parser does (see status()).
    files = sorted({i.split("::")[0] for i in inst["FAIL_TO_PASS"] + inst["PASS_TO_PASS"]})
    t0 = time.perf_counter()
    p = subprocess.run([str(ws.venv_bin / "python"), "-m", "pytest", "-p", "no:cacheprovider", "-q",
                        f"--junitxml={junit}", *files], cwd=ws.repo, env=ws.env, capture_output=True, text=True,
                       timeout=1800)
    (out_dir / f"{tag}.pytest.out").write_text(p.stdout[-200000:] + "\n--- stderr ---\n" + p.stderr[-50000:])
    subprocess.run(["git", "apply", "-R", str(out_dir / f"{tag}.test_patch.diff")], cwd=ws.repo, capture_output=True)
    outcomes = junit_outcomes(junit)

    def status(i: str) -> str:
        """passed only if every test whose node id, cut at the first space, equals i passed."""
        hits = [v for k, v in outcomes.items() if k == i or k.split(" ")[0] == i]
        if not hits:
            return "missing"
        return "passed" if all(v == "passed" for v in hits) else next(v for v in hits if v != "passed")
    f2p = {i: status(i) for i in inst["FAIL_TO_PASS"]}
    p2p = {i: status(i) for i in inst["PASS_TO_PASS"]}
    return {"test_patch_applied": True, "exit_code": p.returncode, "duration_s": time.perf_counter() - t0,
            "fail_to_pass_passed": sum(v == "passed" for v in f2p.values()), "fail_to_pass_total": len(f2p),
            "pass_to_pass_passed": sum(v == "passed" for v in p2p.values()), "pass_to_pass_total": len(p2p),
            "not_passed": {k: v for k, v in {**f2p, **p2p}.items() if v != "passed"},
            "resolved": all(v == "passed" for v in f2p.values()) and all(v == "passed" for v in p2p.values()),
            "test_files_run": files,
            "junit": junit_summary(junit)}


def junit_outcomes(path: Path) -> dict[str, str]:
    """pytest node id -> passed/failure/error/skipped, from a junit file."""
    import xml.etree.ElementTree as ET
    if not path.exists():
        return {}
    out = {}
    for tc in ET.parse(path).getroot().iter("testcase"):
        outcome = "passed"
        for tag in ("failure", "error", "skipped"):
            if tc.find(tag) is not None:
                outcome = tag
        cls, name = tc.get("classname", ""), tc.get("name", "")
        parts = cls.split(".")
        # classname is dotted module path + optional class; map back to a file path node id
        for k in range(len(parts), 0, -1):
            f = "/".join(parts[:k]) + ".py"
            rest = parts[k:]
            out["::".join([f, *rest, name])] = outcome
    return out


def cmd_validate_instance(args) -> int:
    """No model calls: gold patch must make FAIL_TO_PASS and PASS_TO_PASS pass in this (adapted) environment,
    and FAIL_TO_PASS must not all pass without it. Decides whether the official tests can judge correctness."""
    plan = json.loads((PROJECT_ROOT / args.plan).read_text())
    inst, ws = load_instance(plan["instance"]["instance_id"]), Workspace(plan)
    baseline = ws.state()
    if ws.git("rev-parse", "HEAD").strip() != ws.base or [x for x in baseline if not x.startswith("!! ")]:
        raise SystemExit("workspace is not clean at the base commit")
    out = NATURAL / "validation" / plan["name"] / time.strftime("%Y%m%d-%H%M%S")
    res = {"without_gold": run_official_tests(ws, inst, out, "without_gold")}
    (out / "gold.diff").write_text(inst["patch"])
    subprocess.run(["git", "apply", str(out / "gold.diff")], cwd=ws.repo, check=True)
    res["with_gold"] = run_official_tests(ws, inst, out, "with_gold")
    res["reset_diff"] = ws.reset(baseline)
    res["usable_as_correctness_check"] = (res["with_gold"].get("resolved", False)
                                          and res["without_gold"].get("fail_to_pass_passed", 0)
                                          < res["without_gold"].get("fail_to_pass_total", 0))
    (out / "validation.json").write_text(json.dumps(res, indent=2))
    print(json.dumps({k: (v if not isinstance(v, dict) else {x: v.get(x) for x in (
        "resolved", "fail_to_pass_passed", "fail_to_pass_total", "pass_to_pass_passed", "pass_to_pass_total")})
        for k, v in res.items()}, indent=2))
    print(out)
    return 0


# ------------------------------------------------------------------ tools

def _truncate(s: str) -> str:
    if len(s) <= MAX_OUTPUT_CHARS:
        return s
    half = MAX_OUTPUT_CHARS // 2
    return f"{s[:half]}\n…[{len(s) - MAX_OUTPUT_CHARS} characters truncated]…\n{s[-half:]}"


def run_bash(ws: Workspace, args: dict) -> tuple[str, dict]:
    timeout = max(1, min(int(args.get("timeout") or 120), 600))
    try:
        p = subprocess.run(["sandbox-exec", "-p", ws.sandbox, "bash", "-c", str(args["command"])], cwd=ws.repo,
                           env=ws.env, capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        out, code = (p.stdout + p.stderr), p.returncode
    except subprocess.TimeoutExpired as e:
        out, code = f"{e.stdout or ''}{e.stderr or ''}\n[timed out after {timeout}s]", -9
    return f"[exit code {code}]\n{_truncate(out)}", {"exit_code": code, "error": code != 0}


def run_editor(ws: Workspace, args: dict, locks: dict) -> tuple[str, dict]:
    cmd, p = args.get("command"), ws.resolve(str(args.get("path", "")))
    if not ws.allowed(p, cmd in EDITOR_WRITES):
        return f"Error: permission denied: {p}", {"error": True, "denied": True}
    try:
        if cmd == "view":
            if p.is_dir():
                lines = sorted(str(x.relative_to(p)) for x in p.rglob("*")
                               if len(x.relative_to(p).parts) <= 2 and not any(s.startswith(".") for s in x.relative_to(p).parts))
                return _truncate("\n".join(lines)), {"error": False}
            text = p.read_text().splitlines()
            vr = list(args.get("view_range") or [])[:2]
            lo, hi = (int(vr[0]), int(vr[1])) if len(vr) == 2 else (1, len(text))
            hi = len(text) if hi < 0 else hi
            return _truncate("\n".join(f"{i:6}\t{text[i - 1]}" for i in range(max(1, lo), min(hi, len(text)) + 1))), {"error": False}
        with locks.setdefault(str(p), threading.Lock()):
            if cmd == "create":
                if p.exists():
                    return f"Error: {p} already exists", {"error": True}
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(args.get("file_text", ""))
                return f"Created {p}", {"error": False}
            if cmd == "str_replace":
                s, old = p.read_text(), args.get("old_str", "")
                n = s.count(old) if old else 0
                if n != 1:
                    return f"Error: old_str occurs {n} times in {p}; it must occur exactly once", {"error": True}
                p.write_text(s.replace(old, args.get("new_str", ""), 1))
                return f"Edited {p}", {"error": False}
            if cmd == "insert":
                lines = p.read_text().splitlines(keepends=True)
                k = int(args.get("insert_line", 0))
                new = args.get("new_str", "")
                lines.insert(k, new if new.endswith("\n") else new + "\n")
                p.write_text("".join(lines))
                return f"Inserted into {p} after line {k}", {"error": False}
        return f"Error: unknown command {cmd!r}", {"error": True}
    except Exception as e:
        return f"Error: {e}", {"error": True}


def _parse(c: dict) -> tuple[str, dict]:
    name, args = c["function"]["name"], c["function"].get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {"_unparsed": args}
    return name, args


def ordering_deps(ws: Workspace, calls: list[dict]) -> list[list[int]]:
    """For each call, the earlier calls of the same response it must wait for (issue order is kept):
    editor calls on the same path when either writes, and an editor write vs any bash call (bash effects
    are unknown). Everything else starts together."""
    info = []
    for c in calls:
        name, args = _parse(c)
        ed = name == "str_replace_editor"
        info.append((name, ws.resolve(str(args.get("path", ""))) if ed else None,
                     ed and args.get("command") in EDITOR_WRITES))
    deps = []
    for j, (nj, pj, wj) in enumerate(info):
        d = []
        for i, (ni, pi, wi) in enumerate(info[:j]):
            same_path = pi is not None and pi == pj and (wi or wj)
            write_vs_bash = (wi and nj == "execute_bash") or (wj and ni == "execute_bash")
            if same_path or write_vs_bash:
                d.append(i)
        deps.append(d)
    return deps


def execute_response(ws: Workspace, calls: list[dict], t_origin: float, limit: int) -> list[dict]:
    """Run one model response's calls concurrently (at most `limit` at once), except that conflicting calls
    (ordering_deps) run in issue order; results keep request order."""
    locks: dict = {}
    deps = ordering_deps(ws, calls)
    done = [threading.Event() for _ in calls]

    def one(i_call):
        i, c = i_call
        name, args = _parse(c)
        for k in deps[i]:  # earlier calls are submitted first, so they hold workers before this one waits
            done[k].wait()
        start = time.perf_counter()
        try:
            if name == "execute_bash" and "command" in args:
                content, info = run_bash(ws, args)
            elif name == "str_replace_editor":
                content, info = run_editor(ws, args, locks)
            elif name == "finish":
                content, info = "ok", {"error": False}
            else:
                content, info = f"Error: unknown tool or missing arguments: {name}", {"error": True}
        except Exception as e:  # reported to the model as a tool error, never retried
            content, info = f"Error: {e!r}", {"error": True}
        finally:
            done[i].set()
        end = time.perf_counter()
        return {"index": i, "tool": name, "args": args, "content": content, **info, "waited_for": deps[i],
                "start_s": start - t_origin, "end_s": end - t_origin, "duration_s": end - start,
                "kind": ("write" if name == "str_replace_editor" and args.get("command") in EDITOR_WRITES
                         else "read" if name == "str_replace_editor" else name)}
    with ThreadPoolExecutor(max_workers=max(1, limit)) as ex:
        return list(ex.map(one, enumerate(calls)))


def union_s(recs: list[dict]) -> float:
    iv = sorted((r["start_s"], r["end_s"]) for r in recs)
    total, cur = 0.0, None
    for a, b in iv:
        if cur is None or a > cur[1]:
            if cur:
                total += cur[1] - cur[0]
            cur = [a, b]
        else:
            cur[1] = max(cur[1], b)
    return total + (cur[1] - cur[0] if cur else 0.0)


def unnecessary_work(recs: list[dict]) -> dict:
    """Repeats of an identical call with no editor write in between, and failed calls."""
    seen: dict[str, int] = {}
    dup, dup_s = 0, 0.0
    for r in recs:
        if r["kind"] == "write":
            seen.clear()
            continue
        key = json.dumps([r["tool"], r["args"]], sort_keys=True)
        if key in seen:
            dup, dup_s = dup + 1, dup_s + r["duration_s"]
        seen[key] = 1
    return {"duplicate_calls": dup, "duplicate_call_s": dup_s, "failed_calls": sum(r.get("error", False) for r in recs),
            "tool_s_total": sum(r["duration_s"] for r in recs)}


# ------------------------------------------------------------------ trials

def user_request(plan: dict, ws: Workspace) -> str:
    t = plan["task"]
    with open(PROJECT_ROOT / t["user_message_file"], newline="") as f:  # byte-exact: keep original \r
        text = f.read()
    if hashlib.sha256(text.encode()).hexdigest() != t["user_message_sha256"]:
        raise SystemExit("task message changed since the plan was committed")
    return text.replace(t["original_repo_path"], str(ws.repo))


def run_trial(plan: dict, ws: Workspace, inst: dict, client: Ollama, out_dir: Path, tid: str, cond: str,
              measured: bool, baseline: list[str]) -> dict:
    tdir = out_dir / tid
    tdir.mkdir(parents=True, exist_ok=False)
    pre = ws.state()
    if pre != baseline or ws.git("rev-parse", "HEAD").strip() != ws.base:
        raise RuntimeError("repository not at the clean base state before the trial")
    flush, _, _ = client.chat(FLUSH)  # uncounted; same cold prefix-cache state for every trial
    lim = plan["limits"]
    messages = [{"role": "system", "content": plan["system_prompts"][cond]},
                {"role": "user", "content": user_request(plan, ws)}]
    t0 = time.perf_counter()
    requests, tool_recs, per_resp, status, final = [], [], [], "max_model_requests", ""
    for n in range(lim["max_model_requests"]):
        resp, a, b = client.chat(messages, TOOLS)
        msg = resp.get("message", {})
        calls = msg.get("tool_calls") or []
        requests.append({"n": n, "start_s": a - t0, "end_s": b - t0, "eval_count": resp.get("eval_count"),
                         "done_reason": resp.get("done_reason"), "raw_message": msg,
                         "prompt_eval_count": resp.get("prompt_eval_count"), "n_calls": len(calls),
                         **{k: resp.get(k, 0) / 1e9 for k in ("total_duration", "load_duration",
                                                              "prompt_eval_duration", "eval_duration")}})
        messages.append({"role": "assistant", "content": msg.get("content", ""), "tool_calls": calls} if calls
                        else {"role": "assistant", "content": msg.get("content", "")})
        per_resp.append(len(calls))
        if (resp.get("prompt_eval_count") or 0) + (resp.get("eval_count") or 0) >= plan["model"]["settings"]["options"]["num_ctx"] - 64:
            status = "context_limit"
            break
        if not calls:
            status, final = "final_text", msg.get("content", "")
            break
        recs = execute_response(ws, calls, t0, plan["executor"]["concurrency_limit"])
        for r in recs:
            r["response"] = n
            messages.append({"role": "tool", "tool_name": r["tool"], "content": r["content"]})
        tool_recs += recs
        if any(r["tool"] == "finish" for r in recs):
            status = "finish"
            final = next(r["args"].get("message", "") for r in recs if r["tool"] == "finish")
            break
    total = time.perf_counter() - t0
    ws.git("add", "-A")  # include new files in the recorded patch; the index is reset afterwards
    diff = ws.git("diff", "--cached", ws.base)
    ws.git("reset", "-q")
    touched = [ln[len("+++ b/"):] for ln in diff.splitlines() if ln.startswith("+++ b/")]
    (tdir / "model_patch.diff").write_text(diff)
    (tdir / "messages.json").write_text(json.dumps(messages, indent=1, default=str))
    (tdir / "requests.json").write_text(json.dumps(requests, indent=1))
    (tdir / "tools.json").write_text(json.dumps([{k: v for k, v in r.items() if k != "content"} | {"content_head": r["content"][:2000]}
                                                 for r in tool_recs], indent=1, default=str))
    tests = run_official_tests(ws, inst, tdir, "official") if diff.strip() else {"resolved": False, "empty_patch": True}
    reset_diff = ws.reset(baseline)
    multi = [k for k in per_resp if k > 1]
    work = [r for r in tool_recs if r["tool"] != "finish"]
    return {
        "trial_id": tid, "condition": cond, "measured": measured, "status": status,
        "total_latency_s": total, "flush_wall_s": flush.get("total_duration", 0) / 1e9,
        "n_model_requests": len(requests), "gen_tokens": sum(r["eval_count"] or 0 for r in requests),
        "prompt_tokens": sum(r["prompt_eval_count"] or 0 for r in requests),
        "model_wall_s": sum(r["end_s"] - r["start_s"] for r in requests),
        "n_tool_calls": len(work), "tool_calls_per_response": per_resp,
        "n_multi_call_responses": len(multi), "max_calls_per_response": max(per_resp, default=0),
        "tool_wall_union_s": union_s(work), "tool_s_sum": sum(r["duration_s"] for r in work),
        "tool_overlap_s": sum(r["duration_s"] for r in work) - union_s(work),
        "unnecessary_work": unnecessary_work(work),
        "correctness": tests, "resolved": bool(tests.get("resolved")),
        "patch_lines": len(diff.splitlines()), "patch_files": touched,
        "patch_touches_tests": [f for f in touched if f.startswith("tests/") or f.endswith("conftest.py")],
        "ordered_calls": sum(bool(r["waited_for"]) for r in work), "denied_calls": sum(bool(r.get("denied")) for r in work),
        "final_message": final[:4000],
        "repo_reset_clean": not reset_diff, "reset_diff": reset_diff,
    }


def cmd_run(args) -> int:
    path = (PROJECT_ROOT / args.plan).resolve()
    plan, meta = json.loads(path.read_text()), plan_meta(path)
    if not meta["committed_unchanged"]:
        raise SystemExit("plan must be committed unchanged before running")
    if args.phase == "measure" and plan.get("measure_enabled") is not True:
        raise SystemExit("the measure phase is disabled for this plan (measure_enabled is not true)")
    if args.phase not in plan["schedule"]:
        raise SystemExit(f"plan has no {args.phase!r} schedule")
    if f"(pid {os.getpid()})" not in subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True).stdout:
        raise SystemExit("run under `caffeinate -i`")
    inst, ws = load_instance(plan["instance"]["instance_id"]), Workspace(plan)
    val = sorted((NATURAL / "validation" / plan["name"]).glob("*/validation.json"))
    if not val or not json.loads(val[-1].read_text()).get("usable_as_correctness_check"):
        raise SystemExit("run validate-instance first; the official tests must be usable in this environment")
    baseline = ws.state()
    out_dir = NATURAL / "runs" / plan["name"] / args.phase
    if (out_dir / "trials.jsonl").exists():
        raise SystemExit(f"{out_dir}/trials.jsonl exists; each phase runs once (no reruns)")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "environment.json").write_text(json.dumps({"plan": meta, "pid": os.getpid(), "phase": args.phase,
                                                          "validation": str(val[-1]),
                                                          "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, indent=2))
    user_request(plan, ws)  # integrity check before any trial or model request
    client = Ollama(plan)
    sched = plan["schedule"][args.phase]
    order = [(f"{args.phase}_{blk}_{c}", c, args.phase == "measure" and blk != "warmup")
             for blk, conds in sched for c in conds]
    for tid, cond, measured in order:
        try:
            rec = run_trial(plan, ws, inst, client, out_dir, tid, cond, measured, baseline)
        except Exception as e:  # preserved, not retried
            rec = {"trial_id": tid, "condition": cond, "measured": measured, "status": "exception", "exception": repr(e),
                   "reset_diff": ws.reset(baseline)}
        with open(out_dir / "trials.jsonl", "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        stop = args.phase == "screen" and plan.get("screen_rule") == "continue_only_if_resolved" and not rec.get("resolved")
        print(f"{tid}: {rec.get('status')} resolved={rec.get('resolved')} total={rec.get('total_latency_s', float('nan')):.1f}s "
              f"requests={rec.get('n_model_requests')} calls={rec.get('n_tool_calls')} multi={rec.get('n_multi_call_responses')} "
              f"overlap={rec.get('tool_overlap_s', 0):.2f}s", flush=True)
        if stop:
            print(f"screen stops after {tid}: not resolved (rule continue_only_if_resolved)", flush=True)
            break
    return 0


def blocks(seed: int, n: int, conds: list[str]) -> list[list[str]]:
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        b = list(conds)
        rng.shuffle(b)
        out.append(b)
    return out


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["fetch-instance", "validate-instance", "run"])
    ap.add_argument("--instance")
    ap.add_argument("--plan")
    ap.add_argument("--phase", choices=["smoke", "screen", "measure"], default="smoke")
    args = ap.parse_args(argv)
    return {"fetch-instance": cmd_fetch_instance, "validate-instance": cmd_validate_instance,
            "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
