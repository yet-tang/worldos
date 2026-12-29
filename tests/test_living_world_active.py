from __future__ import annotations

import json
import sys

import pytest

from worldos_core import living_world, living_world_cli
from worldos_core.runner import WorldRunner
from worldos_core.sqlite_store import SQLiteEventStore
from worldos_core.world import replay_world


def test_active_mode_keeps_residents_running_after_restart_and_tick_twenty(tmp_path, monkeypatch):
    # Keep both original counterparties and three locations for a short CI run.
    monkeypatch.setattr(living_world, "ACTOR_IDS", living_world.ACTOR_IDS[:5])
    database = tmp_path / "restarted.db"
    report = living_world.run_first_living_world(
        database, mode="active", ticks=22, restart_at=11, world_seed="active-test"
    )
    assert report.mode == "active"
    assert report.behavior_ticks == report.ticks == report.metrics["ticks_run"] == 22
    assert report.durability_only_ticks == 0
    assert report.restart_tick == 11 and report.restart_verified
    with SQLiteEventStore(database) as store:
        history = store.read("main")
        checkpoint = store.read(report.branch_timeline_id)
        assert checkpoint == history[:report.branch_event_count]
        assert checkpoint[-1].tick == 11 and checkpoint[-1].event_type == "tick.completed"
        assert replay_world(checkpoint).canonical_hash() == report.branch_world_hash
    assert not any(e.payload.get("reason") == "durability_phase" for e in history)
    assert {e.tick for e in history if e.event_type == "survival.metabolized"} == set(range(1, 23))
    world = replay_world(history)
    assert report.world_hash == world.canonical_hash()
    assert report.active_actor_count == sum(world.entities[a].active for a in living_world.ACTOR_IDS) > 0

    uninterrupted = tmp_path / "uninterrupted.db"
    living_world.initialize_first_living_world(uninterrupted)
    with WorldRunner(uninterrupted, world_seed="active-test") as runner:
        runner.run(22)
        assert runner.store.read("main") == history

    with pytest.raises(ValueError, match="active"):
        living_world.run_first_living_world(
            database, ticks=24, world_seed="active-test", branch_timeline_id="other"
        )
    with SQLiteEventStore(database) as store:
        assert store.read("main") == history


def test_durability_is_audited_and_cannot_be_resumed_as_active(tmp_path, monkeypatch):
    monkeypatch.setattr(living_world, "ACTOR_IDS", living_world.ACTOR_IDS[:5])
    database = tmp_path / "clock.db"
    report = living_world.run_first_living_world(database, ticks=23, restart_at=21)
    assert report.mode == "durability"
    assert report.behavior_ticks == 20
    assert report.durability_only_ticks == 3
    assert report.active_actor_count == 0
    assert report.restart_tick == 21 and report.restart_verified
    with SQLiteEventStore(database) as store:
        before = store.read("main")
    with pytest.raises(ValueError, match="durability"):
        living_world.run_first_living_world(database, mode="active", ticks=24)
    with SQLiteEventStore(database) as store:
        assert store.read("main") == before


def test_living_cli_exposes_active_mode(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "worldos-living", "run", "--db", str(tmp_path / "active.db"),
        "--mode", "active", "--ticks", "1", "--restart-at", "0",
    ])
    living_world_cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "active"
    assert result["actor_count"] == result["active_actor_count"] == 12
    assert result["behavior_ticks"] == 1 and result["durability_only_ticks"] == 0
    assert result["restart_tick"] == 0 and result["restart_verified"]


def test_conflicting_branch_name_fails_before_advancing(tmp_path):
    database = tmp_path / "existing.db"
    living_world.initialize_first_living_world(database)
    with SQLiteEventStore(database) as store:
        store.create_timeline("taken")
        before = store.read("main")
    with pytest.raises(ValueError, match="branch"):
        living_world.run_first_living_world(
            database, mode="active", ticks=2, restart_at=1, branch_timeline_id="taken"
        )
    with SQLiteEventStore(database) as store:
        assert store.read("main") == store.read("taken") == before
