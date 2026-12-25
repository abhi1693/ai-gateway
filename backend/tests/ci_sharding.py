"""Assign complete pytest files to deterministic CI shards."""

from collections import Counter
from collections.abc import Sequence


def parse_shard(value: str) -> tuple[int, int]:
    try:
        index_text, count_text = value.split("/", 1)
        if not index_text.isdecimal() or not count_text.isdecimal():
            raise ValueError
        index, count = int(index_text), int(count_text)
    except ValueError as exc:
        raise ValueError("test shard must be INDEX/COUNT") from exc
    if count < 1 or not 1 <= index <= count:
        raise ValueError("test shard index must be between 1 and COUNT")
    return index, count


def assign_files(nodeids: Sequence[str], shard_count: int) -> dict[str, int]:
    if shard_count < 1:
        raise ValueError("test shard count must be positive")
    counts = Counter(nodeid.split("::", 1)[0] for nodeid in nodeids)
    loads = [0] * shard_count
    assignments = {}
    for filename, size in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
        shard = min(range(shard_count), key=lambda index: (loads[index], index))
        assignments[filename] = shard + 1
        loads[shard] += size
    return assignments


def select_nodeids(nodeids: Sequence[str], shard: int, count: int) -> list[str]:
    if not 1 <= shard <= count:
        raise ValueError("test shard index must be between 1 and COUNT")
    assignments = assign_files(nodeids, count)
    return [
        nodeid for nodeid in nodeids if assignments[nodeid.split("::", 1)[0]] == shard
    ]
