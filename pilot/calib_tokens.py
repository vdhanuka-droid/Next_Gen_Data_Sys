"""Calibrate chars-per-token for qwen3:8b on a seeded sample of real assistant turns."""
import json, random, statistics, sys, urllib.request
sys.path.insert(0, "/Users/vaibhavdhanuka/parallel-tools-pilot")
from pilot.predict_next_call import population, load as load92
from pilot.open_arm import effective, load as load300, SELO
from pathlib import Path

SEED, N = 20261130, 300
URL = "http://127.0.0.1:11434/api/generate"

def ntok(text, timeout=600):
    body = {"model": "qwen3:8b", "prompt": text, "raw": True, "stream": False, "keep_alive": "30m",
            "options": {"num_predict": 1, "temperature": 0.0, "num_ctx": 32768}, "think": False}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())["prompt_eval_count"]

ids92 = population()
ids300 = [f"coding-o{o}" for o in effective(json.loads(SELO.read_text()))]
turns = []
for tid in ids92 + ids300:
    n = load92(tid) if tid in ids92 else load300(tid)
    calls = {c["call_id"]: c for c in n["tool_calls"]}
    for ev in n["events"]:
        if ev["role"] != "assistant":
            continue
        # the turn's whole output: its text plus the serialized tool call it emits
        out = ev.get("text") or ""
        for cid in (ev.get("call_ids") or []):
            c = calls[cid]
            out += "\n" + c["tool_name"] + " " + json.dumps(c["arguments"], ensure_ascii=False)
        if out.strip():
            turns.append(out)
print(f"assistant turns across {len(ids92)+len(ids300)} traces: {len(turns)}", flush=True)
sample = random.Random(SEED).sample(turns, N)
rows = []
for i, s in enumerate(sample):
    t = ntok(s)
    rows.append({"chars": len(s), "tokens": t})
    if i % 50 == 0:
        print(f"  {i}/{N}", flush=True)
tot_c = sum(r["chars"] for r in rows)
tot_t = sum(r["tokens"] for r in rows)
per = [r["chars"] / r["tokens"] for r in rows if r["tokens"]]
res = {"seed": SEED, "n_sampled": N, "n_turns_population": len(turns),
       "total_chars": tot_c, "total_tokens": tot_t,
       "chars_per_token_pooled": round(tot_c / tot_t, 4),
       "chars_per_token_median_of_turns": round(statistics.median(per), 4),
       "chars_per_token_p10": round(sorted(per)[int(0.10 * len(per))], 4),
       "chars_per_token_p90": round(sorted(per)[int(0.90 * len(per))], 4),
       "model": "qwen3:8b", "method": "ollama /api/generate raw=true, prompt_eval_count = exact token count"}
print(json.dumps(res, indent=1))
Path("/private/tmp/claude-501/-Users-vaibhavdhanuka/7e257afb-0ef9-4ae5-b499-b346129cb04d/scratchpad/calib_tokens.json").write_text(json.dumps(res, indent=1))
