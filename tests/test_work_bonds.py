from worldos_core.events import NewEvent
from worldos_core.perception import PerceptionEngine
from worldos_core.projection_runtime import apply_social_in_place
from worldos_core.social import (
    SocialProjection,
    derive_bond_events,
    replay_social,
    tie_score,
)
from worldos_core.store import InMemoryEventStore
from worldos_core.world import EntityProjection, WorldProjection


def _town():
    return WorldProjection(
        flags={"character_lives": True, "work_sites": True},
        entities={
            name: EntityProjection(
                entity_id=name,
                kind="character",
                components={"position": {"location_id": "dock"}},
            )
            for name in ("first", "second", "loser", "friend", "neighbor", "witness")
        },
    )


def _award(*workers, others=(), yielded=None, tick=1):
    yielded = yielded or {}
    contenders = [*workers, *others]
    return NewEvent(
        tick=tick,
        phase="module",
        event_type="work.awarded",
        actor_id=workers[0],
        subject_ids=tuple(sorted([*contenders, *yielded])),
        metadata={"witness_ids": ["witness"]},
        payload={
            "location_id": "dock",
            "site": "pier",
            "contenders": contenders,
            "workers": list(workers),
            "pay": 4,
            "remaining": 1,
            "yielded": yielded,
            "contested": bool(others),
        },
    )


def _changes(world, source, social=None):
    events = InMemoryEventStore().append_batch("main", [source])
    return derive_bond_events(
        world, social or SocialProjection(), events, tick=source.tick
    )


def test_award_has_separate_private_consequences_for_each_counterpart():
    world = _town()
    yielded = {"friend": "first", "neighbor": "first"}
    award = _award("first", "second", others=["loser"], yielded=yielded)
    store = InMemoryEventStore()
    (source,) = store.append_batch("main", [award])
    initial = SocialProjection()
    changes = derive_bond_events(world, initial, [source], tick=1)
    assert initial == SocialProjection()
    assert len(changes) == 6
    assert changes == _changes(
        world,
        _award(
            "first",
            "second",
            others=["loser"],
            yielded=dict(reversed(list(yielded.items()))),
        ),
    )
    committed = store.append_batch("main", changes, expected_sequence=1)
    seen = replay_social([source, committed[0]])
    assert changes[1:] == derive_bond_events(
        world, seen, [source, committed[0]], tick=1
    )
    for event in committed:
        assert event.payload["reason"] == "work.awarded"
        assert event.caused_by == (source.event_id,)
        assert event.subject_ids == (event.actor_id,)
        assert {e.actor_id for e in PerceptionEngine().derive([event], world)} == {
            event.actor_id
        }
        apply_social_in_place(initial, event)
    assert initial == replay_social(store.read("main"))
    assert not derive_bond_events(world, initial, store.read("main"), tick=1)
    assert set(initial.bonds_by_actor) == {"first", "second", "loser"}
    assert initial.bond("first", "second").trust > 0
    assert initial.bond("second", "first").trust > 0
    for giver in yielded:
        assert initial.bond("first", giver).trust > 0
        assert initial.bond("second", giver).trust == 0
    for worker in ("first", "second"):
        assert initial.bond("loser", worker).grievance > 0
        assert initial.bond("loser", worker).trust == 0
        assert tie_score(world.entities["loser"], worker, initial) < 0


def test_losing_depends_on_personal_values_and_earlier_cooperation():
    world = _town()
    loss = _award("first", others=["loser"], tick=2)
    prior = _changes(world, _award("first", "loser"))
    social = replay_social(InMemoryEventStore().append_batch("main", prior))
    loser = world.entities["loser"]
    loser.components["personality"] = {"generosity": 5, "assertiveness": 90}
    (sharp,) = _changes(world, loss)
    loser.components["personality"] = {"generosity": 88, "assertiveness": 50}
    (gentle,) = _changes(world, loss)
    assert gentle.payload["grievance_delta"] < sharp.payload["grievance_delta"]
    assert not _changes(world, loss, social)
    loser.components["relationships"] = {"first": 50}
    assert not _changes(world, loss)
    assert not _changes(world, _award("first", tick=3))


def test_standing_aside_only_reaches_the_actual_beneficiary_and_respects_opt_in():
    world = _town()
    award = _award("first", others=["loser"], yielded={"friend": "loser"})
    (change,) = _changes(world, award)
    assert change.actor_id == "loser" and change.payload["other_id"] == "first"
    (solo,) = _changes(world, _award("first", yielded={"friend": "first"}))
    assert solo.actor_id == "first" and solo.payload["other_id"] == "friend"
    assert solo.payload["trust_delta"] > 0
    for flag in ("work_sites", "character_lives"):
        for value in (False, None, "true"):
            world.flags[flag] = value
            assert not _changes(world, award)
        world.flags[flag] = True


def test_later_gesture_has_its_own_effect_without_reapplying_the_award():
    world = _town()
    store = InMemoryEventStore()
    first = store.append_batch("main", [_award("first", others=["loser"])])
    pre = derive_bond_events(world, SocialProjection(), first, tick=1)
    store.append_batch("main", pre, expected_sequence=1)
    (help_event,) = store.append_batch(
        "main",
        [
            NewEvent(
                tick=1,
                phase="resolution",
                event_type="social.helped",
                actor_id="first",
                subject_ids=("first", "loser"),
                payload={"target_id": "loser"},
            )
        ],
        expected_sequence=2,
    )
    events = store.read("main")
    (after,) = derive_bond_events(
        world, replay_social(events), list(reversed(events)), tick=1
    )
    assert after.caused_by == (help_event.event_id,)
    assert after.payload["grievance_delta"] == -pre[0].payload["grievance_delta"]
    store.append_batch("main", [after], expected_sequence=3)
    assert replay_social(store.read("main")).bond("loser", "first").grievance == 0
