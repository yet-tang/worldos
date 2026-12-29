"""Social decisions must be invariant under changes outside the observer's view."""

import pytest

from worldos_core.events import NewEvent
from worldos_core.knowledge import replay_knowledge
from worldos_core.memory import MemoryEngine, MemoryProjection, replay_memory
from worldos_core.motivation import MotivationEngine
from worldos_core.perception import PerceptionEngine
from worldos_core.planning import Goal, GoalPlanner, PlannerProjection, PlanningContext, replay_planning
from worldos_core.scheduler import DeterministicTickEngine
from worldos_core.social import SocialObligation, SocialProjection
from worldos_core.store import InMemoryEventStore
from worldos_core.world import EntityProjection, WorldProjection, replay_world


def _resident(actor_id, place, *, food=0, hunger=0):
    return EntityProjection(
        entity_id=actor_id,
        kind="character",
        components={
            "position": {"location_id": place},
            "inventory": {"food": food},
            "needs": {"hunger": hunger},
            "drives": {"belonging": 80, "status": 80, "curiosity": 0},
            "personality": {"generosity": 80, "sociability": 80, "assertiveness": 80},
        },
    )


def _ideas(world, **kwargs):
    engine = MotivationEngine()
    tick = next(n for n in range(4, 7) if engine._due("worldos:a", n))
    events = engine.derive(world, PlannerProjection(), tick=tick, **kwargs)
    return [
        e.payload for e in events
        if e.actor_id == "a" and e.event_type == "motivation.considered"
    ]


@pytest.mark.parametrize("food,hunger,goal", [(5, 0, "help_resident"), (0, 50, "request_resource")])
def test_distant_people_cannot_displace_a_local_social_target(food, hunger, goal):
    owner = _resident("a", "market", food=food, hunger=hunger)
    owner.components["relationships"] = {"near": 20, "far": -50}
    near = _resident("near", "market", food=4, hunger=55)
    world = WorldProjection(entities={"a": owner, "near": near})
    baseline = _ideas(world)
    assert goal in {item["goal_type"] for item in baseline}
    for location in ("farm", "homes", None):
        world.entities["far"] = _resident("far", location, food=100, hunger=99)
        assert _ideas(world) == baseline


def test_unknown_locations_are_not_shared_space():
    world = WorldProjection(entities={
        "a": _resident("a", None, food=5),
        "b": _resident("b", None, hunger=60),
    })
    assert _ideas(world) == []


def test_exploration_uses_public_map_independent_of_occupancy():
    owner = _resident("a", "market")
    owner.components["personality"]["risk_tolerance"] = 90
    owner.components["drives"]["curiosity"] = 90
    world = WorldProjection(entities={"a": owner, "b": _resident("b", "hidden")})
    assert _ideas(world) == []
    world.flags["locations"] = ["market", "homes", "homes"]
    assert _ideas(world)[0]["parameters"] == {"location_id": "homes"}
    world.flags.clear()
    world.entities["farm"] = EntityProjection(entity_id="farm", kind="location")
    assert _ideas(world)[0]["parameters"] == {"location_id": "farm"}


def _visit(**parameters):
    return Goal(
        goal_id="visit", owner_id="a", goal_type="strengthen_relationship",
        priority=99, parameters={"target_id": "b", **parameters},
    )


def _plan(world, goal, memory=None):
    context = PlanningContext(owner_id="a", tick=4, world=world, memory=memory or MemoryProjection())
    return [e.payload["arguments"] for e in GoalPlanner().plan(goal, context)]


def _encounter():
    store = InMemoryEventStore()
    store.append_batch("main", [
        NewEvent(tick=0, phase="bootstrap", event_type="entity.created", subject_ids=(actor_id,),
                 payload={"kind": "character", "components": _resident(actor_id, place).components})
        for actor_id, place in (("a", "market"), ("b", "market"), ("c", "homes"))
    ], expected_sequence=0)
    state = replay_world(store.read("main"))
    movement = store.append_batch("main", [
        NewEvent(tick=1, phase="effects", event_type="entity.moved", actor_id="b", subject_ids=("b",),
                 payload={"to_location_id": "farm"})
    ], expected_sequence=3)
    observations = PerceptionEngine().derive(movement, state)
    store.append_batch("main", observations, expected_sequence=4)
    memories = MemoryEngine().derive(replay_knowledge(store.read("main")), tick=1)
    store.append_batch("main", memories, expected_sequence=4 + len(observations))
    return store


def test_a_witness_can_follow_a_lead_but_cannot_track_an_unseen_move():
    events = _encounter().read("main")
    world, memory = replay_world(events), replay_memory(events)
    assert _plan(world, _visit()) == []
    outsider = PlanningContext(owner_id="c", tick=4, world=world, memory=memory)
    assert GoalPlanner().plan(_visit().model_copy(update={"owner_id": "c"}), outsider) == []
    for hidden in (_resident("b", "inn"), _resident("b", "homes"), None):
        if hidden:
            world.entities["b"] = hidden
        else:
            del world.entities["b"]
        assert _plan(world, _visit()) == []
        assert _plan(world, _visit(), memory) == [{"to_location_id": "farm"}, {"target_id": "b"}]
        assert _plan(world, _visit(meeting_location_id="pier"), memory)[0] == {"to_location_id": "pier"}
    for record in memory.memories("a"):
        record.active = False
    assert _plan(world, _visit(), memory) == []
    world.entities["b"] = _resident("b", "market")
    assert _plan(world, _visit(), replay_memory(events)) == [{"target_id": "b"}]


@pytest.mark.parametrize("moved_away", [True, False])
def test_debtor_visits_only_the_witnessed_place_and_can_miss_the_creditor(moved_away):
    store = _encounter()
    initial = [
        NewEvent(tick=1, phase="effects", event_type="entity.component_set", subject_ids=("a",),
                 payload={"component": "inventory", "value": {"food": 2}}),
        NewEvent(tick=1, phase="social", event_type="obligation.created", subject_ids=("a", "b"),
                 payload={"obligation_id": "loan", "debtor_id": "a", "creditor_id": "b",
                          "kind": "resource_debt", "created_tick": 1, "due_tick": 8}),
    ]
    if moved_away:
        initial.append(NewEvent(
            tick=2, phase="effects", event_type="entity.moved", actor_id="b", subject_ids=("b",),
            payload={"to_location_id": "woods"},
        ))
    store.append_batch("main", initial, expected_sequence=len(store.read("main")))
    engine = DeterministicTickEngine(store, world_seed="resident-test")
    for tick in range(3, 9):
        engine.run_tick("main", tick)
    events = store.read("main")
    moves = [e for e in events if e.actor_id == "a" and e.event_type == "entity.moved"]
    assert [e.payload["to_location_id"] for e in moves] == ["farm"]
    outcomes = [e.event_type for e in events if e.event_type in {"obligation.defaulted", "obligation.fulfilled"}]
    assert outcomes == (["obligation.defaulted"] if moved_away else ["obligation.fulfilled"])
    repayments = [g for g in replay_planning(events).goals_by_owner["a"].values() if g.goal_type == "repay_obligation"]
    assert [g.status for g in repayments] == (["failed"] if moved_away else ["completed"])


def test_unreachable_social_goal_finishes_once_without_a_route():
    store = InMemoryEventStore()
    store.append_batch("main", [
        NewEvent(tick=0, phase="bootstrap", event_type="entity.created", subject_ids=("a",),
                 payload={"kind": "character", "components": _resident("a", "market").components}),
        NewEvent(tick=0, phase="cognition", event_type="goal.created", actor_id="a",
                 payload=_visit().model_dump(mode="json")),
    ], expected_sequence=0)
    engine = DeterministicTickEngine(store, world_seed="test")
    for tick in (1, 2, 3):
        engine.run_tick("main", tick)
    history = store.read("main")
    assert replay_planning(history).goals_by_owner["a"]["visit"].status == "failed"
    assert sum(e.event_type == "goal.status_changed" for e in history) == 1
    assert not any(e.event_type == "entity.moved" for e in history)


def test_unreachable_creditor_does_not_block_repaying_a_present_creditor():
    social = SocialProjection(obligations={
        who: SocialObligation(obligation_id=who, debtor_id="a", creditor_id=who,
                              kind="resource_debt", created_tick=1, due_tick=due)
        for who, due in (("b", 8), ("c", 10))
    })
    world = WorldProjection(entities={
        "a": _resident("a", "market", food=3), "b": _resident("b", "farm"),
        "c": _resident("c", "market"),
    })
    options = _ideas(world, social=social)
    assert [o["parameters"]["target_id"] for o in options if o["goal_type"] == "repay_obligation"] == ["c"]
