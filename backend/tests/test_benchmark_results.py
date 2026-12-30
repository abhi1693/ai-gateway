"""Recompute the published Responses benchmark from its individual timings."""

import json
from math import ceil
from pathlib import Path
from statistics import median

import pytest

ROOT = Path(__file__).resolve().parents[2] / "benchmarks"
RUNS = [ROOT / "2026-12-30" / f"run-{index}.jsonl" for index in range(1, 4)]


@pytest.mark.parametrize("path", RUNS, ids=lambda path: path.stem)
def test_recorded_measurements(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 8
    assert {(r["model"], r["stream"], r["concurrency"]) for r in rows} == {
        (model, stream, concurrency)
        for model in ("a/m", "test")
        for stream in (False, True)
        for concurrency in (1, 4)
    }
    for row in rows:
        samples = row["samples_ms"]
        assert len(samples) == row["requests"] == 200
        assert row["tokens"] == 1 and row["pool_pre_ping"]
        assert round(len(samples) / row["elapsed_s"], 2) == row["rps"]
        times, first = map(sorted, zip(*samples, strict=True))
        assert times[0] > 0
        for p in (50, 95, 99):
            assert round(times[ceil(len(times) * p / 100) - 1], 3) == row[f"p{p}"]
        if row["stream"]:
            assert all(0 < delta <= total for total, delta in samples)
            assert round(first[99], 3) == row["ttft"]
        else:
            assert row["ttft"] is None and not any(first)


def test_published_table():
    report = (ROOT / "README.md").read_text()
    runs = [
        [json.loads(line) for line in path.read_text().splitlines()] for path in RUNS
    ]
    for rows in zip(*runs, strict=True):
        (scenario,) = {(r["model"], r["stream"], r["concurrency"]) for r in rows}
        model, stream, concurrency = scenario
        fields = [
            "Direct" if model == "a/m" else "Alias",
            "SSE" if stream else "JSON",
            str(concurrency),
        ]
        for key in ("p50", "p95", "p99", "ttft", "rps"):
            values = [r[key] for r in rows]
            fields.append("—" if values[0] is None else f"{median(values):.2f}")
        rates = [r["rps"] for r in rows]
        fields.append(f"{min(rates):.2f}–{max(rates):.2f}")
        assert "| " + " | ".join(fields) + " |" in report
