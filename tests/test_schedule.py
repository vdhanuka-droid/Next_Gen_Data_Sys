import math

import pytest

from pilot.schedule import (
    INDEPENDENT,
    Group,
    GroupError,
    dag_makespan,
    greedy_pair_groups,
    group_saving,
    list_schedule_makespan,
    sanity_example,
    validate_groups,
)


def test_required_sanity_example():
    s = sanity_example()
    assert s["sequential_s"] == 3.0
    assert s["valid_concurrent_s"] == 2.0
    assert s["true_saving_s"] == 1.0
    # Both adjacent pairs look independent; adding their savings would claim 2 s.
    assert s["naive_adjacent_pair_sum_s"] == 2.0
    assert s["conservative_estimator_s"] == 1.0
    assert s["triple_group_rejected"]


def test_group_saving_unlimited_is_sum_minus_max():
    assert group_saving([1.0, 2.0, 3.0]) == pytest.approx(3.0)


def test_concurrency_limits():
    d = [3.0, 1.0, 1.0, 1.0]
    assert list_schedule_makespan(d, 1) == 6.0  # sequential: no saving
    assert group_saving(d, 1) == 0.0
    assert list_schedule_makespan(d, 2) == 3.0
    assert list_schedule_makespan(d, math.inf) == 3.0
    with pytest.raises(ValueError):
        list_schedule_makespan(d, 0)


def test_missing_duration_left_unestimated():
    assert group_saving([0.5, None]) is None


def test_dag_makespan_respects_limit():
    d = {"A": 1.0, "B": 1.0, "C": 1.0}
    assert dag_makespan(d, {"C": {"A"}}, ["A", "B", "C"], limit=1) == 3.0


ORDER = {"t": ["a", "b", "c", "d"]}
ISSUED = {"a": 2, "b": 4, "c": 6, "d": 8}
LABELS = {("a", "b"): INDEPENDENT, ("b", "c"): INDEPENDENT, ("c", "d"): "CONDITIONAL"}


def test_greedy_groups_never_reuse_a_call():
    groups = greedy_pair_groups(ORDER, LABELS, {})
    assert [g.call_ids for g in groups] == [("a", "b")]
    used = [c for g in groups for c in g.call_ids]
    assert len(used) == len(set(used))


@pytest.mark.parametrize(
    "group, msg",
    [
        (Group("g", "t", ("a",), None, "x"), ">= 2"),
        (Group("g", "t", ("a", "c"), None, "x"), "contiguous"),
        (Group("g", "t", ("c", "d"), None, "x"), "CONDITIONAL"),
        (Group("g", "t", ("a", "b"), 3, "x"), "after the first call"),
        (Group("g", "t", ("a", "b", "c"), None, "x"), "unlabeled"),  # (a, c) never confirmed
    ],
)
def test_validate_groups_rejections(group, msg):
    with pytest.raises(GroupError, match=msg):
        validate_groups([group], ORDER, ISSUED, LABELS)


def test_validate_groups_rejects_overlap_and_accepts_common_launch():
    ok = Group("g1", "t", ("a", "b"), 1, "x")
    validate_groups([ok], ORDER, ISSUED, LABELS)  # launch at 1 <= a's issue event 2
    with pytest.raises(GroupError, match="overlap"):
        validate_groups([ok, Group("g2", "t", ("b", "c"), None, "x")], ORDER, ISSUED, LABELS)
    triple = {**LABELS, ("a", "c"): INDEPENDENT}
    validate_groups([Group("g3", "t", ("a", "b", "c"), 2, "x")], ORDER, ISSUED, triple)
