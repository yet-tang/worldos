import pytest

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


def _town(generosity=50, security=50):
    return WorldProjection(
        flags={"character_lives": True},
        entities={
            name: EntityProjection(
                entity_id=name,
                kind="character",
                components={
                    "position": {"location_id": "square"},
                    "personality": {"generosity": generosity},
                    "drives": {"security": security},
                    "relationships": {"giver": 30} if name == "claimant" else {},
                },
            )
            for name in ("giver", "claimant", "neighbor", "witness")
        },
    )


def _source(kind, actor="giver", *, subjects=("giver", "claimant"), tick=1, **payload):
    return NewEvent(
        tick=tick,
        phase="module",
        event_type=kind,
        actor_id=actor,
        subject_ids=subjects,
        payload=payload,
    )


def _promise(kind, actor="giver", recipients=(), *, tick=1):
    return _source(
        "social.promise_" + kind,
        actor,
        subjects=tuple(dict.fromkeys(("giver", "claimant", *recipients, actor))),
        giver_id="giver",
        promised_id="claimant",
        recipient_ids=list(recipients),
        tick=tick,
    )


def _advance(store, world, events, timeline="main"):
    sources = store.append_batch(timeline, events, expected_sequence=len(store.read(timeline)))
    history = store.read(timeline)
    current = replay_social(history)
    old = current.model_copy(deep=True)
    changes = derive_bond_events(world, current, sources, tick=events[0].tick)
    assert current == old
    assert changes == derive_bond_events(world, current, list(reversed(sources)), tick=events[0].tick)
    committed = store.append_batch(timeline, changes, expected_sequence=len(history))
    for event in committed:
        apply_social_in_place(current, event)
    assert current == replay_social(store.read(timeline))
    assert not derive_bond_events(world, current, sources + committed, tick=events[0].tick)
    return current, committed


def test_broken_promise_has_distinct_direct_consequences_and_private_reactions():
    store = InMemoryEventStore()
    world = _town()
    claimant = world.entities["claimant"]
    social, changes = _advance(store, world, [_promise("broken", recipients=("neighbor",))])
    assert tie_score(claimant, "giver", social) < tie_score(claimant, "giver", None) == 30
    assert social.bond("claimant", "giver").trust < 0
    assert social.bond("neighbor", "giver").trust > 0
    assert not social.bonds_by_actor.get("witness")
    assert not social.bonds_by_actor.get("giver")
    assert len(changes) == 2
    cause = store.read("main")[0]
    for change in changes:
        assert change.caused_by == (cause.event_id,)
        assert change.subject_ids == (change.actor_id,)
        perceived = PerceptionEngine().derive([change], world)
        assert {e.actor_id for e in perceived} == {change.actor_id}


def test_forgiveness_differs_from_restitution_and_mediation_on_inherited_histories():
    world = _town()
    store = InMemoryEventStore()
    initial, _ = _advance(store, world, [_promise("broken")])
    old = initial.bond("claimant", "giver")
    for name in ("forgiven", "repaired", "mediated"):
        store.create_timeline(name)
    forgiven, _ = _advance(store, world, [_promise("forgiven", "claimant", tick=2)], "forgiven")
    repaired, _ = _advance(
        store, world, [_promise("repaired", recipients=("claimant",), tick=2)], "repaired"
    )
    mediated, _ = _advance(
        store, world, [_promise("mediated", "neighbor", ("claimant",), tick=2)], "mediated"
    )
    assert forgiven.bond("claimant", "giver").trust == old.trust
    assert forgiven.bond("claimant", "giver").grievance < old.grievance
    assert repaired.bond("claimant", "giver").trust > old.trust
    assert mediated.bond("claimant", "neighbor").trust > 0
    assert mediated.bond("claimant", "giver") == old
    assert replay_social(store.read("main")) == initial


def test_personality_and_reliance_change_reaction_to_identical_event():
    def response(world, relied=False):
        store = InMemoryEventStore()
        if relied:
            for tick in range(1, 4):
                _advance(store, world, [_promise("kept", recipients=("claimant",), tick=tick)])
        _, events = _advance(store, world, [_promise("broken", tick=4)])
        return events[0].payload

    assert response(_town(90))["grievance_delta"] < response(_town(10))["grievance_delta"]
    assert response(_town(security=90))["trust_delta"] < response(_town(security=10))["trust_delta"]
    assert response(_town(), True)["trust_delta"] < response(_town())["trust_delta"]


@pytest.mark.parametrize("action", ["social.helped", "social.repaid"])
def test_repair_reduces_grievance_without_double_credit_or_negative_overflow(action):
    store = InMemoryEventStore()
    world = _town()
    initial, _ = _advance(store, world, [_promise("broken")])
    acts = [_source(action, tick=2, target_id="claimant") for _ in range(4)]
    result, changes = _advance(store, world, acts)
    bond = result.bond("claimant", "giver")
    assert bond.grievance == 0
    assert (
        sum(c.payload["grievance_delta"] for c in changes)
        == -initial.bond("claimant", "giver").grievance
    )
    assert all(c.payload["trust_delta"] == c.payload["affinity_delta"] == 0 for c in changes)
    assert bond.interactions == len(acts)
    assert any(c.payload["grievance_delta"] < 0 for c in changes)


def test_confidence_changes_only_listeners_view_and_content_never_enters_bond():
    secret = _source(
        "confidence.shared",
        owner_id="giver",
        target_id="claimant",
        text="private story",
        secret_id="private-id",
        sensitivity=95,
    )
    world = _town()
    social, changes = _advance(InMemoryEventStore(), world, [secret])
    assert len(changes) == 1 and changes[0].actor_id == "claimant"
    assert "private" not in changes[0].model_dump_json()
    assert social.bond("claimant", "giver").affinity > 0
    assert set(social.bonds_by_actor) == {"claimant"}


def test_absence_bystanders_opt_out_and_expired_sources_cannot_create_bonds():
    world = _town()
    absent = _promise("broken").model_copy(update={"subject_ids": ("giver",)})
    store = InMemoryEventStore()
    events = store.append_batch("main", [absent, _promise("lapsed"), _promise("broken", tick=2)])
    assert not derive_bond_events(world, SocialProjection(), events, tick=1)
    for enabled in (False, None, "true"):
        world.flags["character_lives"] = enabled
        assert not derive_bond_events(world, SocialProjection(), events, tick=2)
