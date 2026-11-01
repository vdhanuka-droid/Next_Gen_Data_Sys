"""Fixed, content-blind task selection for the pilot.

Rule: take the airline `base` split task IDs in file order, draw a sample of 20
with random.Random(SELECTION_SEED).sample, and use the first 3 drawn as the
calibration set and the remaining 17 as the main annotation set. Task content
is never inspected, so selection cannot favor tasks that look parallelizable.

Run once; the output (config/task_selection.json) is committed and is the
source of truth. Re-running must reproduce it byte-for-byte.
"""

from __future__ import annotations

import json
import random
import sys

from pilot import PROJECT_ROOT, VENDOR_TAU2

DOMAIN = "airline"
SPLIT = "base"
SELECTION_SEED = 20261031
N_CALIBRATION = 3
N_MAIN = 17


def select() -> dict:
    split_path = VENDOR_TAU2 / "data" / "tau2" / "domains" / DOMAIN / "split_tasks.json"
    ids = json.loads(split_path.read_text())[SPLIT]
    drawn = random.Random(SELECTION_SEED).sample(ids, N_CALIBRATION + N_MAIN)
    return {
        "rule": (
            f"random.Random({SELECTION_SEED}).sample(split_tasks.json['{SPLIT}'], "
            f"{N_CALIBRATION + N_MAIN}); first {N_CALIBRATION} = calibration, "
            f"rest = main. Task content not inspected."
        ),
        "domain": DOMAIN,
        "split": SPLIT,
        "split_size": len(ids),
        "selection_seed": SELECTION_SEED,
        "smoke_test_task": drawn[0],
        "calibration": drawn[:N_CALIBRATION],
        "main": drawn[N_CALIBRATION:],
    }


def main() -> int:
    out = PROJECT_ROOT / "config" / "task_selection.json"
    sel = select()
    text = json.dumps(sel, indent=2) + "\n"
    if out.exists() and out.read_text() != text:
        print(f"{out} exists and differs from a fresh draw; not overwriting.", file=sys.stderr)
        return 1
    out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
