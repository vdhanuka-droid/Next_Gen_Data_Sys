"""Conservative scheduling-opportunity arithmetic (pure functions, no I/O).

Assumptions, stated wherever results are reported:
  * call durations are unchanged when calls overlap (no contention),
  * model inference rounds are NOT removed (only tool time can be saved),
  * savings are computed only over non-overlapping, human-validated groups;
    savings of overlapping adjacent pairs are never added.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

INDEPENDENT = "INDEPENDENT_REQUIRED"
CLASSIFICATIONS = (
    "INDEPENDENT_REQUIRED",
    "INFORMATION_DEPENDENCY",
    "CONDITIONAL",
    "STATE_CONFLICT",
    "UNCERTAIN",
)
ENV_SUPPORT = ("SUPPORTED", "BLOCKED", "UNKNOWN")
UNLIMITED = math.inf


def list_schedule_makespan(durations: Sequence[float], limit: float = UNLIMITED) -> float:
    """Makespan of independent calls launched together on `limit` slots.

    Greedy list scheduling in the given order. For limit >= n this equals
    max(durations); for limit == 1 it equals sum(durations). Greedy is never
    better than optimal, so the derived saving is a lower bound (conservative).
    """
    if not durations:
        return 0.0
    if limit < 1:
        raise ValueError("concurrency limit must be >= 1")
    if limit >= len(durations):
        return max(durations)
    slots = [0.0] * int(limit)
    for d in durations:
        t = heapq.heappop(slots)
        heapq.heappush(slots, t + d)
    return max(slots)


def group_saving(durations: Sequence[Optional[float]], limit: float = UNLIMITED) -> Optional[float]:
    """Idealized tool-time saving for one group; None if any duration is missing.

    Unlimited concurrency: sum(d) - max(d).
    """
    if any(d is None for d in durations):
        return None
    ds = [float(d) for d in durations]
    return sum(ds) - list_schedule_makespan(ds, limit)


def dag_makespan(
    durations: dict[str, float],
    deps: dict[str, Iterable[str]],
    order: Sequence[str],
    limit: float = UNLIMITED,
) -> float:
    """Makespan of a dependency DAG under list scheduling (used for sanity checks).

    A call becomes ready when all its predecessors finish; ready calls start in
    `order` priority whenever a slot is free.
    """
    deps = {k: set(v) for k, v in deps.items()}
    finish: dict[str, float] = {}
    running: list[tuple[float, str]] = []
    remaining = list(order)
    t = 0.0
    while remaining or running:
        free = (limit - len(running)) if limit != UNLIMITED else len(remaining)
        started = []
        for c in remaining:
            if free <= 0:
                break
            if all(p in finish and finish[p] <= t for p in deps.get(c, ())):
                heapq.heappush(running, (t + durations[c], c))
                started.append(c)
                free -= 1
        for c in started:
            remaining.remove(c)
        if not running:
            raise ValueError("dependency cycle or unsatisfiable dependency")
        t, c = heapq.heappop(running)
        finish[c] = t
        while running and running[0][0] == t:
            _, c2 = heapq.heappop(running)
            finish[c2] = t
    return max(finish.values()) if finish else 0.0


@dataclass(frozen=True)
class Group:
    group_id: str
    trace_id: str
    call_ids: tuple[str, ...]
    launch_event: Optional[int]
    source: str  # "groups_file" or "greedy_pairs"


class GroupError(ValueError):
    pass


def validate_groups(
    groups: Sequence[Group],
    call_order: dict[str, list[str]],
    issued_event: dict[str, int],
    pair_labels: dict[tuple[str, str], str],
) -> None:
    """Reject groups that would make the estimate non-conservative.

    Rules: >=2 calls; one trace; calls contiguous in that trace's agent-call
    order; no call in two groups; launch event not after the first member's
    issue event; every pair inside the group (not just adjacent ones) has a
    human-validated INDEPENDENT_REQUIRED label.
    """
    seen: dict[str, str] = {}
    for g in groups:
        if len(g.call_ids) < 2:
            raise GroupError(f"{g.group_id}: a group needs >= 2 calls")
        order = call_order.get(g.trace_id)
        if order is None:
            raise GroupError(f"{g.group_id}: unknown trace {g.trace_id}")
        try:
            pos = [order.index(c) for c in g.call_ids]
        except ValueError as e:
            raise GroupError(f"{g.group_id}: call not in trace {g.trace_id}: {e}") from None
        if sorted(pos) != list(range(min(pos), min(pos) + len(pos))):
            raise GroupError(f"{g.group_id}: calls are not contiguous in execution order")
        for c in g.call_ids:
            if c in seen:
                raise GroupError(f"{g.group_id}: call {c} already in group {seen[c]} (overlap)")
            seen[c] = g.group_id
        first = order[min(pos)]
        if g.launch_event is not None and g.launch_event > issued_event[first]:
            raise GroupError(
                f"{g.group_id}: launch event {g.launch_event} is after the first "
                f"call's issue event {issued_event[first]}"
            )
        ordered = [order[p] for p in sorted(pos)]
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                lab = pair_labels.get((ordered[i], ordered[j]))
                if lab != INDEPENDENT:
                    raise GroupError(
                        f"{g.group_id}: pair ({ordered[i]}, {ordered[j]}) is "
                        f"{lab or 'unlabeled'}, not {INDEPENDENT}"
                    )


def greedy_pair_groups(
    call_order: dict[str, list[str]],
    pair_labels: dict[tuple[str, str], str],
    launch_events: dict[tuple[str, str], Optional[int]],
) -> list[Group]:
    """Non-overlapping 2-call groups from confirmed adjacent pairs, in order.

    Scanning left to right and skipping a call once used guarantees no call is
    counted twice (A-B and B-C cannot both contribute).
    """
    groups = []
    for trace_id, order in call_order.items():
        k = 0
        while k + 1 < len(order):
            a, b = order[k], order[k + 1]
            if pair_labels.get((a, b)) == INDEPENDENT:
                groups.append(
                    Group(f"{trace_id[:8]}-g{len(groups)}", trace_id, (a, b),
                          launch_events.get((a, b)), "greedy_pairs")
                )
                k += 2
            else:
                k += 1
    return groups


def sanity_example() -> dict:
    """Required check: A, B, C = 1 s each; C depends on A; B independent of both."""
    d = {"A": 1.0, "B": 1.0, "C": 1.0}
    order = ["A", "B", "C"]
    sequential = dag_makespan(d, {"B": {"A"}, "C": {"B"}}, order)
    concurrent = dag_makespan(d, {"C": {"A"}}, order)
    adjacent_labels = {("A", "B"): INDEPENDENT, ("B", "C"): INDEPENDENT}
    naive_pair_sum = sum(group_saving([d[a], d[b]]) for (a, b) in adjacent_labels)
    groups = greedy_pair_groups({"t": order}, adjacent_labels, {})
    conservative = sum(group_saving([d[c] for c in g.call_ids]) for g in groups)
    full_labels = {**adjacent_labels, ("A", "C"): "INFORMATION_DEPENDENCY"}
    try:
        validate_groups([Group("g3", "t", ("A", "B", "C"), None, "test")],
                        {"t": order}, {"A": 0, "B": 0, "C": 0}, full_labels)
        triple_rejected = False
    except GroupError:
        triple_rejected = True
    return {
        "sequential_s": sequential,
        "valid_concurrent_s": concurrent,
        "true_saving_s": sequential - concurrent,
        "naive_adjacent_pair_sum_s": naive_pair_sum,
        "conservative_estimator_s": conservative,
        "triple_group_rejected": triple_rejected,
    }
