from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from .events import NewEvent
from .inspector import WorldInspector
from .narrator import NarratorReadAPI
from .runner import RunnerMetrics, RunnerStatus, WorldRunner
from .sqlite_store import SQLiteEventStore
from .store import EventStoreError
from .world import replay_world


LOCATIONS = ("farm", "market", "homes")
ACTOR_IDS = tuple(f"resident-{index:02d}" for index in range(1, 13))
ACTIVE_BEHAVIOR_TICKS = 20
CLOCK_BATCH_SIZE = 1_000
ACTIVE_BATCH_SIZE = 50
RunMode = Literal["durability", "active"]


class LivingWorldReport(BaseModel):
    database_path: str
    timeline_id: str
    mode: RunMode
    ticks: int
    behavior_ticks: int
    durability_only_ticks: int
    actor_count: int
    active_actor_count: int
    location_count: int
    event_count: int
    world_hash: str
    restart_tick: int
    restart_verified: bool
    branch_timeline_id: str
    branch_event_count: int
    branch_world_hash: str
    narrator_event_count: int
    perspective_event_count: int
    metrics: dict[str, Any]


def bootstrap_events() -> list[NewEvent]:
    events = [
        NewEvent(
            tick=0,
            phase="bootstrap",
            event_type="world.created",
            payload={
                "flags": {
                    "world_name": "First Living World",
                    "locations": list(LOCATIONS),
                    "scenario_version": 1,
                }
            },
        )
    ]
    for location_id in LOCATIONS:
        events.append(
            NewEvent(
                tick=0,
                phase="bootstrap",
                event_type="entity.created",
                subject_ids=(location_id,),
                payload={"kind": "location", "components": {"name": location_id}},
            )
        )

    jobs = (
        ("food", 2),
        ("food", 1),
        ("wood", 2),
        ("wood", 1),
        ("cloth", 1),
        ("tools", 1),
    )
    for index, actor_id in enumerate(ACTOR_IDS):
        location_id = LOCATIONS[index % len(LOCATIONS)]
        resource, rate = jobs[index % len(jobs)]
        components: dict[str, Any] = {
            "position": {"location_id": location_id},
            "health": {"current": 100, "maximum": 100},
            "needs": {"hunger": index % 20, "fatigue": (index * 3) % 25},
            "survival": {"hunger": index % 20, "fatigue": (index * 3) % 25},
            "metabolism": {"hunger_per_tick": 1, "fatigue_per_tick": 1},
            "inventory": {resource: 4 + index % 3, "food": 2},
            "wallet": 20 + index,
            "job": {"resource": resource, "rate": rate},
            "relationships": {},
            "rumors": ["the old well may be running dry"] if index == 0 else [],
            "identity": {"name": f"Resident {index + 1}", "home": "homes"},
        }
        if index == 0:
            components["trade_offer"] = {
                "buyer_id": ACTOR_IDS[3],
                "resource": "food",
                "quantity": 1,
                "price": 2,
            }
        if index == 1:
            components["conflict"] = {"target_id": ACTOR_IDS[4], "severity": 20}
        events.append(
            NewEvent(
                tick=0,
                phase="bootstrap",
                event_type="entity.created",
                subject_ids=(actor_id,),
                payload={"kind": "character", "components": components},
            )
        )
    return events


def initialize_first_living_world(database_path: str | Path) -> None:
    with SQLiteEventStore(database_path) as store:
        history = store.read("main")
        if history:
            world = replay_world(history)
            if world.flags.get("world_name") != "First Living World":
                raise ValueError("database already contains a different world")
            return
        store.append_batch("main", bootstrap_events(), expected_sequence=0)


def _deactivate_residents(store: SQLiteEventStore, tick: int) -> None:
    history = store.read("main")
    world = replay_world(history)
    active = [
        actor_id
        for actor_id in ACTOR_IDS
        if actor_id in world.entities and world.entities[actor_id].active
    ]
    if not active:
        return
    store.append_batch(
        "main",
        [
            NewEvent(
                tick=tick,
                phase="scenario",
                event_type="entity.deactivated",
                subject_ids=(actor_id,),
                payload={"reason": "durability_phase"},
            )
            for actor_id in active
        ],
        expected_sequence=len(history),
    )


def _advance_durable_clock(store: SQLiteEventStore, start_tick: int, target_tick: int) -> None:
    expected_sequence = len(store.read("main"))
    current = start_tick
    while current < target_tick:
        end = min(target_tick, current + CLOCK_BATCH_SIZE)
        candidates: list[NewEvent] = []
        for tick in range(current + 1, end + 1):
            candidates.extend(
                [
                    NewEvent(
                        tick=tick,
                        phase="scheduler",
                        event_type="tick.started",
                        payload={"tick": tick, "durability_only": True},
                    ),
                    NewEvent(
                        tick=tick,
                        phase="scheduler",
                        event_type="tick.completed",
                        payload={
                            "tick": tick,
                            "actors": [],
                            "modules": [],
                            "accepted_intents": 0,
                            "rejected_intents": 0,
                            "event_count_before_completion": 1,
                            "durability_only": True,
                        },
                    ),
                ]
            )
        store.append_batch("main", candidates, expected_sequence=expected_sequence)
        expected_sequence += len(candidates)
        current = end

    world = replay_world(store.read("main"))
    store.save_snapshot(
        "main",
        expected_sequence,
        "world",
        world.model_dump(mode="json"),
    )


def _advance_to(
    runner: WorldRunner, status: RunnerStatus, target_tick: int, mode: RunMode
) -> RunnerStatus:
    if status.timeline_id != "main":
        raise ValueError("incomplete main timeline requires recovery before the reference run")
    if status.paused and status.last_completed_tick < target_tick:
        raise ValueError("resume the paused world before running the reference scenario")
    active_target = target_tick if mode == "active" else min(target_tick, ACTIVE_BEHAVIOR_TICKS)
    # Drop each batch of TickResult objects as soon as the runner commits it.
    while status.last_completed_tick < active_target:
        batch = min(ACTIVE_BATCH_SIZE, active_target - status.last_completed_tick)
        status = runner.run(batch).status
        if status.paused:
            raise ValueError("world was paused during the reference run")
    if mode == "durability" and status.last_completed_tick < target_tick:
        _deactivate_residents(runner.store, status.last_completed_tick)
        _advance_durable_clock(runner.store, status.last_completed_tick, target_tick)
        status = runner.status()
    return status


def _combined_metrics(first: RunnerMetrics, second: RunnerMetrics) -> dict[str, Any]:
    ticks = first.ticks_run + second.ticks_run
    elapsed = first.elapsed_seconds + second.elapsed_seconds
    return RunnerMetrics(
        ticks_run=ticks,
        events_committed=first.events_committed + second.events_committed,
        elapsed_seconds=elapsed,
        ticks_per_second=ticks / elapsed if elapsed else 0.0,
    ).model_dump(mode="json")


def run_first_living_world(
    database_path: str | Path,
    *,
    ticks: int | None = None,
    mode: RunMode = "durability",
    world_seed: str = "first-living-world",
    restart_at: int | None = None,
    branch_timeline_id: str = "living-world-alternate",
) -> LivingWorldReport:
    """Reach an absolute tick using either the bounded durability guard or full simulation."""
    if mode not in ("durability", "active"):
        raise ValueError("mode must be 'durability' or 'active'")
    if ticks is None:
        ticks = 10_000 if mode == "durability" else 25
    if ticks < 0:
        raise ValueError("ticks must be non-negative")
    if not branch_timeline_id.strip() or branch_timeline_id == "main":
        raise ValueError("choose a separate named branch for the restart checkpoint")
    initialize_first_living_world(database_path)
    split = restart_at if restart_at is not None else ticks // 2
    split = max(0, min(ticks, split))

    with WorldRunner(database_path, world_seed=world_seed, snapshot_interval=500) as runner:
        start = runner.status()
        clock_history = any(
            (event.event_type == "entity.deactivated" and event.payload.get("reason") == "durability_phase")
            or (event.event_type == "tick.completed" and event.payload.get("durability_only"))
            for event in runner.store.read("main")
        )
        if mode == "active" and clock_history:
            raise ValueError("cannot resume a durability-only history as active. Use a fresh database")
        if mode == "durability" and start.last_completed_tick > ACTIVE_BEHAVIOR_TICKS and not clock_history:
            raise ValueError("use active mode to continue this active history")
        try:
            branch = runner.store.timeline(branch_timeline_id)
        except EventStoreError:
            branch = None
        if branch and (
            split > start.last_completed_tick
            or branch.parent_timeline_id != "main"
            or branch.parent_through_sequence != start.event_count
            or len(runner.store.read(branch_timeline_id)) != start.event_count
        ):
            raise ValueError("branch contains a different history. Choose another branch name")
        checkpoint = _advance_to(runner, start, split, mode)

    with WorldRunner(database_path, world_seed=world_seed, snapshot_interval=500) as runner:
        reopened = runner.status()
        if (
            reopened.last_completed_tick != checkpoint.last_completed_tick
            or reopened.event_count != checkpoint.event_count
            or reopened.world_hash != checkpoint.world_hash
        ):
            raise RuntimeError("world changed across restart")
        if branch is None:
            runner.branch(branch_timeline_id, through_sequence=checkpoint.event_count)
        status = _advance_to(runner, reopened, ticks, mode)
        runner.engine.invalidate_cache()
        inspector = WorldInspector(runner.store)
        narrator = NarratorReadAPI(inspector)
        narrator_event_count = len(narrator.context("main").events)
        perspective_event_count = len(
            narrator.context("main", perspective_actor_id=ACTOR_IDS[0]).events
        )
        branch_snapshot = inspector.snapshot(branch_timeline_id)
        history = runner.store.read("main")
        world = replay_world(history)
        completed = [event for event in history if event.event_type == "tick.completed"]
        clock_ticks = sum(bool(event.payload.get("durability_only")) for event in completed)

        return LivingWorldReport(
            database_path=str(database_path),
            timeline_id="main",
            mode=mode,
            ticks=status.last_completed_tick,
            behavior_ticks=len(completed) - clock_ticks,
            durability_only_ticks=clock_ticks,
            actor_count=len(ACTOR_IDS),
            active_actor_count=sum(
                entity.active for entity in world.entities.values() if entity.kind == "character"
            ),
            location_count=len(LOCATIONS),
            event_count=status.event_count,
            world_hash=status.world_hash,
            restart_tick=checkpoint.last_completed_tick,
            restart_verified=(
                branch_snapshot.event_count == checkpoint.event_count
                and branch_snapshot.world_hash == checkpoint.world_hash
            ),
            branch_timeline_id=branch_timeline_id,
            branch_event_count=branch_snapshot.event_count,
            branch_world_hash=branch_snapshot.world_hash,
            narrator_event_count=narrator_event_count,
            perspective_event_count=perspective_event_count,
            metrics=_combined_metrics(checkpoint.metrics, status.metrics),
        )
