from worldos_core.events import NewEvent
from worldos_core.knowledge import replay_knowledge
from worldos_core.life_goals import derive_aspirations
from worldos_core.memory import MemoryEngine, replay_memory
from worldos_core.motivation import MotivationEngine
from worldos_core.perception import PerceptionEngine
from worldos_core.social import SocialProjection, derive_bond_events, replay_social
from worldos_core.store import InMemoryEventStore
from worldos_core.world import EntityProjection, WorldProjection


def _town():
    world = WorldProjection(
        flags={"partnerships": True, "character_lives": True},
        entities={
            key: EntityProjection(
                entity_id=key,
                kind="character",
                components={
                    "position": {"location_id": "field"},
                    "initial_life_goal": "care",
                    "inventory": {"food": 2},
                },
            )
            for key in ("a", "b", "neighbor")
        },
    )
    for event in derive_aspirations(
        world, SocialProjection(), [], tick=1, initial=True
    ):
        if event.event_type == "entity.component_set":
            world.entities[event.actor_id].components["aspiration"] = event.payload[
                "value"
            ]
    return world


def _settle(*, tick=2, **terms):
    return InMemoryEventStore().append_batch(
        "main",
        [
            NewEvent(
                tick=tick,
                phase="module",
                event_type="partnership.settled",
                actor_id="a",
                subject_ids=("a", "b"),
                payload={
                    "members": ["a", "b"],
                    "workers": ["a", "b"],
                    "requests": {"a": 1, "b": 1},
                    "payouts": {"a": 1, "b": 1},
                    "refused": [],
                    "supported": [],
                    "harvest": 4,
                    "stock": 4,
                    "location_id": "field",
                    "partnership_id": "shared",
                    **terms,
                },
            )
        ],
    )


def _bonds(world, events, prior=None):
    return derive_bond_events(
        world, prior or SocialProjection(), events, tick=events[0].tick
    )


def test_joint_harvest_is_mutual_private_and_does_not_double_credit():
    world = _town()
    events = _settle()
    changes = _bonds(world, events)
    assert [e.actor_id for e in changes] == ["a", "b"]
    reordered = _settle(workers=["b", "a"])
    assert [
        event.model_copy(update={"caused_by": (reordered[0].event_id,)})
        for event in changes
    ] == _bonds(world, reordered)
    world.entities["b"].components["identity"] = {"role": "protagonist"}
    assert changes == _bonds(world, events)
    committed = InMemoryEventStore().append_batch("main", changes)
    for event in committed:
        assert event.subject_ids == (event.actor_id,)
        assert event.caused_by == (events[0].event_id,)
        assert event.payload["trust_delta"] > 0 and event.payload["affinity_delta"] > 0
        assert {e.actor_id for e in PerceptionEngine().derive([event], world)} == {
            event.actor_id
        }
    social = replay_social(committed)
    assert not _bonds(world, events + committed, social)
    assert not _bonds(world, _settle(harvest=0))
    assert not _bonds(world, _settle(members=["a", "neighbor"]))
    world.flags["partnerships"] = False
    assert not _bonds(world, events)
    assert not derive_aspirations(world, SocialProjection(), events, tick=2)


def test_support_counts_only_for_actual_consenting_partner_and_recipient():
    world = _town()
    for giver, recipient in (("a", "b"), ("b", "a")):
        terms = {
            "workers": [giver],
            "harvest": 1,
            "requests": {giver: 0, recipient: 2},
            "supported": [recipient],
        }
        events = _settle(**terms, payouts={giver: 0, recipient: 2})
        (thanks,) = _bonds(world, events)
        assert thanks.actor_id == recipient and thanks.payload["other_id"] == giver
        assert thanks.payload["trust_delta"] > 0
        changes = derive_aspirations(world, SocialProjection(), events, tick=2)
        (progress,) = [e for e in changes if e.event_type == "life.progressed"]
        assert progress.actor_id == giver and progress.payload["progress"] == 1
        assert progress.caused_by == (events[0].event_id,)
        assert {e.actor_id for e in changes} == {giver, recipient}
        unpaid = _settle(**terms, payouts={giver: 0, recipient: 0})
        assert not _bonds(world, unpaid)
        assert not derive_aspirations(world, SocialProjection(), unpaid, tick=2)


def test_unequal_work_depends_on_prior_cooperation_and_personal_priorities():
    world = _town()
    a = world.entities["a"].components
    a["personality"] = {"generosity": 40, "assertiveness": 60}
    events = _settle(tick=17, workers=["a"], harvest=1)
    (gentle,) = _bonds(world, events)
    a["aspiration"]["kind"] = "standing"
    (sharper,) = _bonds(world, events)
    assert sharper.actor_id == "a"
    assert sharper.payload["grievance_delta"] > gentle.payload["grievance_delta"]
    a["personality"]["generosity"] = 90
    (kinder,) = _bonds(world, events)
    assert kinder.payload["grievance_delta"] < sharper.payload["grievance_delta"]
    prior = SocialProjection()
    store = InMemoryEventStore()
    for tick in range(1, 17):
        updates = store.append_batch(
            "main",
            _bonds(world, _settle(tick=tick), prior),
            expected_sequence=len(store.read("main")),
        )
        prior = replay_social(updates, prior)
    assert not _bonds(world, events, prior)
    assert not _bonds(
        world, _settle(workers=["a"], harvest=1, payouts={"a": 1, "b": 0})
    )


def test_rejection_and_joint_success_can_both_matter_but_scarcity_is_no_rejection():
    world = _town()
    a = world.entities["a"].components
    a["drives"] = {"security": 60, "wealth": 60}
    a["personality"] = {"assertiveness": 80}
    terms = {"requests": {"a": 2, "b": 1}}
    denied = _settle(**terms, refused=["a"])
    hurt, other = _bonds(world, denied)
    assert hurt.actor_id == "a" and hurt.payload["grievance_delta"] > 0
    assert other.payload["grievance_delta"] == 0
    empty = _settle(**terms, stock=0)
    assert all(e.payload["grievance_delta"] == 0 for e in _bonds(world, empty))
    choices = derive_aspirations(world, SocialProjection(), denied, tick=2)
    (shift,) = [e for e in choices if e.event_type == "life.reconsidered"]
    assert shift.actor_id == "a" and shift.payload["kind"] == "security"
    assert shift.caused_by == (denied[0].event_id,)
    a["drives"]["security"] = 35
    assert not any(
        e.event_type == "life.reconsidered"
        for e in derive_aspirations(world, SocialProjection(), denied, tick=2)
    )


def test_only_a_new_remembered_grievance_can_reopen_an_answered_dispute():
    world = _town()
    world.entities["a"].components["aspiration"]["kind"] = "security"
    confrontation = NewEvent(
        tick=1,
        phase="resolution",
        event_type="social.confronted",
        actor_id="a",
        subject_ids=("a", "b"),
        payload={"target_id": "b"},
    )

    def remembered(changes):
        store = InMemoryEventStore()
        prior = store.append_batch(
            "main", [confrontation, *changes], expected_sequence=0
        )
        memories = []
        for source in prior:
            knowledge = PerceptionEngine().derive([source], world)
            records = replay_knowledge(
                store.append_batch(
                    "main", knowledge, expected_sequence=len(store.read("main"))
                )
            )
            memories.extend(MemoryEngine().derive(records, tick=source.tick))
        return replay_memory(
            store.append_batch(
                "main", memories, expected_sequence=len(store.read("main"))
            )
        )

    answered = MotivationEngine._already_answered
    assert answered(remembered(_bonds(world, _settle())), "a", "b", 3)
    memory = remembered(_bonds(world, _settle(workers=["a"], harvest=1)))
    assert not answered(memory, "a", "b", 3)
    assert answered(memory, "a", "b", 2)
