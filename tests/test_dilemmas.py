import pytest

from worldos_core.adaptive import AdaptiveMemoryModule
from worldos_core.dilemmas import DilemmaModule
from worldos_core.events import NewEvent
from worldos_core.modules import ModuleContext, WorldModuleRegistry
from worldos_core.scheduler import DeterministicTickEngine
from worldos_core.social import replay_social
from worldos_core.store import InMemoryEventStore
from worldos_core.survival import SurvivalEconomyModule
from worldos_core.world import replay_world


def _town(*, enabled=True, food=2, urgency=82, assertiveness=95, generosity=80, reverse=False):
    actors = [
        ("miller", food, 10, generosity, 0, {"friend": 55}, "square"),
        ("friend", 0, 49, 0, assertiveness, {"miller": 5}, "square"),
        ("stranger", 0, urgency, 0, 0, {}, "square"),
        ("far", 0, 99, 0, 0, {}, "hill"),
    ]
    events = [
        NewEvent(
            tick=0,
            phase="bootstrap",
            event_type="world.created",
            payload={"flags": {"social_dilemmas": enabled, "seed": "mill"}},
        )
    ]
    for actor, grain, hunger, care, anger, ties, place in reversed(actors) if reverse else actors:
        components = {
            "position": {"location_id": place},
            "health": {"current": 100, "maximum": 100},
            "inventory": {"food": grain, "wood": 3},
            "needs": {"hunger": hunger, "fatigue": 0},
            "metabolism": {"hunger_per_tick": 1, "fatigue_per_tick": 0},
            "wallet": 0,
            "relationships": ties,
            "personality": {
                "sociability": 0,
                "generosity": care,
                "assertiveness": anger,
                "risk_tolerance": 0,
            },
            "drives": {"belonging": 0, "security": 0, "status": 0, "wealth": 0, "curiosity": 0},
        }
        events.append(
            NewEvent(
                tick=0,
                phase="bootstrap",
                event_type="entity.created",
                subject_ids=(actor,),
                payload={"kind": "character", "components": components},
            )
        )
    store = InMemoryEventStore()
    store.append_batch("main", events, expected_sequence=0)
    return store


def _run(store, start, end, *, timeline="main", full=True):
    modules = (
        (AdaptiveMemoryModule(), SurvivalEconomyModule(), DilemmaModule())
        if full
        else (DilemmaModule(),)
    )
    engine = DeterministicTickEngine(store, world_seed="mill", modules=modules)
    for tick in range(start, end + 1):
        engine.run_tick(timeline, tick)
    return store.read(timeline)


def _story(events):
    return [
        e
        for e in events
        if e.metadata.get("module") == "dilemmas" and e.event_type.startswith("social.")
    ]


def test_public_promise_breaks_and_later_confrontation_has_real_witnesses_and_costs():
    history = _run(_town(), 1, 6)
    promise, breach, confrontation = _story(history)
    assert [(e.tick, e.event_type) for e in _story(history)] == [
        (1, "social.food_promised"),
        (3, "social.promise_broken"),
        (5, "social.confronted"),
    ]
    assert promise.actor_id == "miller" and promise.payload["promised_id"] == "friend"
    assert breach.payload["recipient_ids"] == ["stranger"]
    assert promise.event_id in breach.caused_by and breach.event_id in confrontation.caused_by
    assert promise.correlation_id == breach.correlation_id == confrontation.correlation_id
    assert confrontation.actor_id == "friend" and confrontation.payload["target_id"] == "miller"
    assert replay_social(history).bond("friend", "miller").grievance > 0
    witnesses = {
        e.actor_id
        for e in history
        if e.event_type == "observation.created" and e.payload["source_event_id"] == breach.event_id
    }
    assert witnesses == {"friend", "miller", "stranger"}
    after = replay_world([e for e in history if e.tick <= 3])
    assert {k: v.components["inventory"]["food"] for k, v in after.entities.items()} == {
        "friend": 0,
        "miller": 1,
        "stranger": 1,
        "far": 0,
    }
    assert all(v.components["inventory"]["wood"] == 3 for v in after.entities.values())
    assert replay_world(history).entities["friend"].components["relationships"]["miller"] < 0


def test_alternate_branch_makes_restitution_and_does_not_change_source():
    store = _town()
    initial = _run(store, 1, 3)
    store.create_timeline("harvest")
    store.append_batch(
        "harvest",
        [
            NewEvent(
                tick=3,
                phase="test",
                event_type="entity.component_set",
                subject_ids=("miller",),
                payload={"component": "inventory", "value": {"food": 2, "wood": 3}},
            )
        ],
        expected_sequence=len(initial),
    )
    alternative = _run(store, 4, 6, timeline="harvest")
    assert store.read("main") == initial
    original = _run(store, 4, 6)
    assert _story(original)[-1].event_type == "social.confronted"
    repair = _story(alternative)[-1]
    assert repair.event_type == "social.promise_repaired"
    assert repair.payload["recipient_ids"] == ["friend"]
    assert _story(initial)[-1].event_id in repair.caused_by
    assert replay_world(alternative).entities["friend"].components["inventory"]["food"] == 1
    assert (
        replay_world(alternative).entities["friend"].components["relationships"]["miller"]
        > (replay_world(original).entities["friend"].components["relationships"]["miller"])
    )


def test_no_automatic_betrayal_under_lower_pressure_or_with_extra_food():
    calm = _story(_run(_town(urgency=47), 1, 6, full=False))
    assert calm[-1].event_type == "social.promise_kept"
    assert calm[-1].payload["recipient_ids"] == ["friend"]
    # Isolate the exact delivery decision. With all planners running the regular
    # help action may spend the spare ration independently before the due tick.
    store = _town(food=3)
    modules = WorldModuleRegistry((DilemmaModule(),))
    for tick in range(1, 4):
        history = store.read("main")
        world = replay_world(history)
        context = ModuleContext("main", tick, world, tuple(history))
        batch = modules.after_actions(context, ())
        assert world == replay_world(history)
        store.append_batch("main", batch, expected_sequence=len(history))
    ample = store.read("main")
    assert _story(ample)[-1].event_type == "social.promise_kept"
    assert set(_story(ample)[-1].payload["recipient_ids"]) == {"friend", "stranger"}
    assert sum(e.components["inventory"]["food"] for e in replay_world(ample).entities.values()) == 3


def test_conciliatory_resident_may_forgive_and_order_is_deterministic():
    first = _run(_town(assertiveness=0), 1, 6)
    second = _run(_town(assertiveness=0), 1, 6)
    reversed_actors = _run(_town(assertiveness=0, reverse=True), 1, 6)
    assert first == second
    assert _story(first)[-1].event_type == "social.promise_forgiven"
    assert [e.payload for e in _story(first)] == [e.payload for e in _story(reversed_actors)]


@pytest.mark.parametrize("flag", [False, None, "false"])
def test_off_means_no_events(flag):
    assert not [e for e in _run(_town(enabled=flag), 1, 4) if e.metadata.get("module") == "dilemmas"]


def test_no_pressure_has_no_plot_and_absent_resident_is_not_tracked_or_penalized():
    peaceful = _town()
    for actor in ("friend", "stranger"):
        peaceful.append_batch(
            "main",
            [
                NewEvent(
                    tick=0,
                    phase="test",
                    event_type="entity.component_set",
                    subject_ids=(actor,),
                    payload={"component": "inventory", "value": {"food": 6}},
                )
            ],
            expected_sequence=len(peaceful.read("main")),
        )
    assert not _story(_run(peaceful, 1, 4, full=False))
    store = _town()
    initial = _run(store, 1, 1, full=False)
    store.append_batch(
        "main",
        [
            NewEvent(
                tick=1,
                phase="test",
                event_type="entity.moved",
                subject_ids=("friend",),
                payload={"to_location_id": "hill"},
            )
        ],
        expected_sequence=len(initial),
    )
    events = _run(store, 2, 6, full=False)
    assert _story(events)[-1].event_type == "social.promise_lapsed"
    assert replay_world(events).entities["friend"].components["relationships"]["miller"] == 5
    assert "friend" not in _story(events)[-1].subject_ids


def test_only_generosity_changes_the_choice_between_loyalty_and_urgency():
    loyal = _story(_run(_town(generosity=20), 1, 3))
    compassionate = _story(_run(_town(generosity=80), 1, 3))
    assert loyal[0].payload == compassionate[0].payload
    assert loyal[1].event_type == "social.promise_kept"
    assert loyal[1].payload["recipient_ids"] == ["friend"]
    assert compassionate[1].event_type == "social.promise_broken"
    assert compassionate[1].payload["recipient_ids"] == ["stranger"]


def test_witnesses_can_intervene_but_late_arrivals_cannot_know_of_a_breach():
    def neighbor(generosity, early):
        store = _town()
        updates = [
            NewEvent(
                tick=0,
                phase="bootstrap",
                event_type="entity.component_set",
                subject_ids=("far",),
                payload={"component": component, "value": value},
            )
            for component, value in (
                ("needs", {"hunger": 5}),
                ("inventory", {"food": 2}),
                (
                    "personality",
                    {
                        "generosity": generosity,
                        "sociability": 0,
                        "assertiveness": 0,
                        "risk_tolerance": 0,
                    },
                ),
            )
        ]
        store.append_batch("main", updates, expected_sequence=len(store.read("main")))
        cutoff = 0 if early else 3
        _run(store, 1, cutoff)
        store.append_batch(
            "main",
            [
                NewEvent(
                    tick=cutoff,
                    phase="test",
                    event_type="entity.moved",
                    subject_ids=("far",),
                    payload={"to_location_id": "square"},
                )
            ],
            expected_sequence=len(store.read("main")),
        )
        return _run(store, cutoff + 1, 5)

    aid = neighbor(85, True)
    assert _story(aid)[0].actor_id == "miller"
    assert _story(aid)[1].event_type == "social.promise_broken"
    final = _story(aid)[-1]
    assert final.event_type == "social.promise_mediated"
    assert final.actor_id == "far" and final.payload["target_id"] == "friend"
    assert final.payload["giver_id"] == "miller"
    assert final.payload["recipient_ids"] == ["friend"]
    world = replay_world(aid)
    assert world.entities["far"].components["inventory"]["food"] == 1
    assert world.entities["miller"].components["inventory"]["food"] == 1
    assert world.entities["friend"].components["inventory"]["food"] == 1
    assert world.entities["friend"].components["relationships"]["far"] > 0
    assert _story(neighbor(10, True))[-1].event_type == "social.confronted"
    assert _story(neighbor(85, False))[-1].event_type == "social.confronted"


def test_only_current_bystanders_observe_the_post_movement_confrontation_once():
    store = _town()
    prior = _run(store, 1, 4)
    moves = [
        NewEvent(
            tick=4,
            phase="test",
            event_type="goal.created",
            actor_id=key,
            subject_ids=(key,),
            payload={
                "goal_id": "move-" + key,
                "owner_id": key,
                "goal_type": "reach_location",
                "priority": 999,
                "parameters": {"location_id": target},
                "created_tick": 4,
            },
        )
        for key, target in (("far", "square"), ("stranger", "hill"))
    ]
    store.append_batch("main", moves, expected_sequence=len(prior))
    events = _run(store, 5, 5)
    confrontation = _story(events)[-1]
    assert confrontation.event_type == "social.confronted"
    assert set(confrontation.subject_ids) == {"miller", "friend"}
    witnesses = [
        event.actor_id
        for event in events
        if event.event_type == "observation.created"
        and event.payload["source_event_id"] == confrontation.event_id
    ]
    assert sorted(witnesses) == ["far", "friend", "miller"]


@pytest.mark.parametrize("departing", [("friend",), ("friend", "miller", "stranger")])
def test_missing_appointment_does_not_inform_a_new_arrival(departing):
    store = _town()
    initial = _run(store, 1, 1, full=False)
    store.append_batch(
        "main",
        [
            NewEvent(
                tick=1,
                phase="test",
                event_type="entity.moved",
                subject_ids=(actor,),
                payload={"to_location_id": "square" if actor == "far" else "hill"},
            )
            for actor in (*departing, "far")
        ],
        expected_sequence=len(initial),
    )
    events = _run(store, 2, 3, full=False)
    lapse = next(e for e in events if e.event_type == "social.promise_lapsed")
    observers = {
        e.actor_id for e in events if e.event_type == "observation.created"
        and e.payload["source_event_id"] == lapse.event_id
    }
    assert observers == {"friend", "miller", "stranger"} - set(departing)
    assert "far" not in lapse.metadata["witness_ids"]


def test_private_tradeoff_stays_out_of_witness_memories():
    history = _run(_town(), 1, 3)
    breach = _story(history)[1]
    assert breach.metadata["loyalty_cost"] > 0
    assert "loyalty_cost" not in breach.payload
    for event in history:
        if event.event_type in {"observation.created", "belief.updated"}:
            assert "loyalty_cost" not in str(event.payload)


def test_short_giver_is_not_attributed_to_an_unserved_stranger():
    store = _town()
    initial = _run(store, 1, 1)
    store.append_batch(
        "main",
        [
            NewEvent(
                tick=1,
                phase="test",
                event_type="entity.component_set",
                subject_ids=("miller",),
                payload={"component": "inventory", "value": {"food": 1}},
            )
        ],
        expected_sequence=len(initial),
    )
    history = _run(store, 2, 3)
    pledge, breach = _story(history)
    assert breach.payload["reason"] == "own_need"
    assert breach.payload["recipient_ids"] == []
    causes = [e for e in history if e.event_id in breach.caused_by]
    assert pledge in causes
    assert len(causes) == 2 and all(e.actor_id == "miller" for e in causes)
    assert "competing_id" not in breach.payload


@pytest.mark.parametrize("security, expected", [(95, "social.promise_broken"), (10, "social.promise_kept")])
def test_own_shortage_can_overtake_a_reserve_pledge(security, expected):
    store = _town(urgency=0)
    modules = WorldModuleRegistry((DilemmaModule(),))

    def change(actor, component, value, tick=0):
        store.append_batch(
            "main",
            [NewEvent(
                tick=tick, phase="test", event_type="entity.component_set", subject_ids=(actor,),
                payload={"component": component, "value": value},
            )],
            expected_sequence=len(store.read("main")),
        )

    change("miller", "drives", {"security": security})
    change("stranger", "inventory", {"food": 3})
    change("friend", "inventory", {"food": 2})
    change("friend", "food_security", {"target_reserve": 5, "pressure": 65})
    for tick in range(1, 4):
        if tick == 2:
            change("miller", "food_security", {"target_reserve": 5, "pressure": 65}, tick=1)
        history = store.read("main")
        context = ModuleContext("main", tick, replay_world(history), tuple(history))
        store.append_batch("main", modules.after_actions(context, ()), expected_sequence=len(history))
    pledge, result = _story(store.read("main"))
    assert pledge.payload["promised_id"] == "friend"
    assert result.event_type == expected
    if expected == "social.promise_broken":
        assert result.payload["reason"] == "own_need"
        assert not result.payload["recipient_ids"]


def test_witnesses_see_a_loan_decision_without_the_lenders_private_calculation():
    from worldos_core.actions import ActionContext, RequestResourceRule
    from worldos_core.intents import Intent
    from worldos_core.resolution import DeterministicResolver

    def decision(enabled):
        world = replay_world(_town(enabled=enabled).read("main"))
        context = ActionContext("main", world, DeterministicResolver("mill"))
        intent = Intent(tick=1, intent_type="request_resource", actor_id="friend", target_id="miller")
        events = RequestResourceRule().resolve(intent, context)
        return next(e for e in events if e.event_type == "social.request_resolved")

    original = decision(False)
    public = decision(True)
    assert public.payload["outcome"] == original.payload["outcome"]
    for field in ("roll", "threshold"):
        assert field not in public.payload
        assert public.metadata[field] == original.payload[field]
