"""CI test shards must partition collected files without losing cases."""

import pytest
from ci_sharding import assign_files, parse_shard, select_nodeids


def test_file_shards_cover_every_case_once():
    nodeids = [
        "backend/tests/test_a.py::test_one",
        "backend/tests/test_a.py::test_two",
        "backend/tests/test_b.py::test_three",
        "backend/tests/test_c.py::test_four",
        "backend/tests/test_d.py::test_five",
    ]

    assignments = assign_files(nodeids, 3)
    assert assignments == assign_files(list(reversed(nodeids)), 3)
    assert set(assignments) == {nodeid.split("::", 1)[0] for nodeid in nodeids}
    assert set(assignments.values()) == {1, 2, 3}
    parts = [select_nodeids(nodeids, shard, 3) for shard in range(1, 4)]
    assert sorted(nodeid for part in parts for nodeid in part) == sorted(nodeids)
    assert all(len(part) > 0 for part in parts)
    assert any(set(nodeids[:2]).issubset(part) for part in map(set, parts))


def test_file_shards_balance_collected_case_counts():
    nodeids = [
        *(f"backend/tests/test_heavy.py::test_{index}" for index in range(4)),
        *(f"backend/tests/test_medium.py::test_{index}" for index in range(3)),
        *(f"backend/tests/test_light.py::test_{index}" for index in range(2)),
    ]

    assignments = assign_files(nodeids, 3)
    counts = [
        sum(assignments[nodeid.split("::", 1)[0]] == shard for nodeid in nodeids)
        for shard in range(1, 4)
    ]
    assert sorted(counts) == [2, 3, 4]


@pytest.mark.parametrize("value", ["0/3", "4/3", "1/0", "1", "a/3", "1/-3"])
def test_invalid_shard_specification_is_rejected(value):
    with pytest.raises(ValueError, match="shard"):
        parse_shard(value)


def test_valid_shard_specification_uses_one_based_index():
    assert parse_shard("2/3") == (2, 3)
