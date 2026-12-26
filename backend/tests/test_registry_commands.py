"""Operator commands work on the requested catalog and isolated database."""

import json
import runpy
import sys

import pytest
from model_registry import __main__ as command
from model_registry import api, measurements, store
from storage import database as db
from test_model_registry import ROOT


@pytest.fixture
def invoke(monkeypatch, capsys):
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["model_registry", *args])
        command.main()
        return json.loads(capsys.readouterr().out)

    return run


def test_module_checks_catalog_from_disk_without_database(monkeypatch, capsys):
    def forbidden():
        pytest.fail("check should not connect to a database")

    monkeypatch.setattr(db, "engine", forbidden)
    monkeypatch.setattr(
        sys, "argv", ["model_registry", "check", "--directory", str(ROOT)]
    )
    monkeypatch.delitem(sys.modules, command.__name__)
    runpy.run_module("model_registry", run_name="__main__")
    report = json.loads(capsys.readouterr().out)
    assert report["providers"] > 0
    assert report["models"] > 0
    assert report["offerings"] > report["models"]
    assert len(report["revision"]) >= 16


def test_catalog_operator_preview_pin_resume_and_refresh(
    monkeypatch, storage, invoke, capsys
):
    monkeypatch.setattr(db, "engine", lambda: storage)
    initial = invoke("history")
    active = next(row for row in initial if row["active"])
    key = active["id"]
    preview = invoke("diff", "--directory", str(ROOT))
    assert preview["candidate"] == key
    assert preview["active"] == key
    assert invoke("stats", "--days", "1", "--group-by", "model") == []
    assert invoke("pin", key)[0]["pinned"] is True
    with pytest.raises(SystemExit) as blocked:
        invoke("refresh")
    assert blocked.value.code == 2
    assert "Run resume before refresh" in capsys.readouterr().err
    assert invoke("resume")[0]["pinned"] is False
    refreshed = invoke("refresh")
    assert refreshed[0]["id"] == key
    assert refreshed[0]["checked"] > 0
    assert len(refreshed) == len(initial)


def test_registry_database_failure_omits_internal_query(
    monkeypatch, empty_database, invoke, capsys
):
    monkeypatch.setattr(db, "engine", lambda: empty_database)
    with pytest.raises(SystemExit) as missing:
        invoke("history")
    assert missing.value.code == 2
    output = capsys.readouterr().err
    assert "Check the database and migrations" in output
    assert "SELECT" not in output


async def test_stale_publisher_and_missing_workspace_do_not_change_active_catalog(
    storage,
):
    active = await command.history(storage)
    package = store.prepare(ROOT)
    async with storage.begin() as connection:
        assert not await store.publish(connection, package, 100, expected="superseded")
    assert await command.history(storage) == active
    with pytest.raises(db.WorkspaceMissing):
        await api.overlay(storage, "deleted")


def test_aggregate_rejects_unknown_roles_and_has_no_finite_overflow_bound():
    calls = measurements.Calls()
    calls.add(
        {"auxiliary": [{"role": "other", "dispatched": True, "latency_ms": 7}]},
        {
            "calls": [
                {
                    "role": "other",
                    "index": 0,
                    "offering_id": "shown",
                    "model_id": "m",
                    "provider_id": "openai",
                    "operation": "chat",
                }
            ]
        },
    )
    assert not calls.rows
    bins = [0] * len(measurements.BOUNDS)
    bins[0] = 94
    assert measurements.upper_bound([*bins, 6]) is None
    bins[0] = 95
    assert measurements.upper_bound([*bins, 5]) == measurements.BOUNDS[0]
