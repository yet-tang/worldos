from worldos_core.confidences import derive_confidences
from worldos_core.events import NewEvent
from worldos_core.inspector import WorldInspector
from worldos_core.knowledge import replay_knowledge
from worldos_core.memory import MemoryEngine, replay_memory
from worldos_core.narrator import NarratorReadAPI
from worldos_core.perception import PerceptionEngine
from worldos_core.social import replay_social
from worldos_core.store import InMemoryEventStore
from worldos_core.world import replay_world


def _store(*, sociability=85, tie=35, texts=("我以前做过船工。",), enabled=True):
    store = InMemoryEventStore()
    events = [
        NewEvent(
            tick=0,
            phase="bootstrap",
            event_type="world.created",
            payload={"flags": {"character_lives": enabled}},
        )
    ]
    for key in ("owner", "friend", "neighbor", "remote"):
        components = {
            "position": {"location_id": "mill" if key == "remote" else "bank"},
            "relationships": {"friend": tie, "neighbor": 30, "remote": 99},
            "personality": {"sociability": sociability, "risk_tolerance": 50},
        }
        if key == "owner":
            components["secrets"] = [
                {"text": text, "sensitivity": 50 + i} for i, text in enumerate(texts)
            ]
        events.append(
            NewEvent(
                tick=0,
                phase="bootstrap",
                event_type="entity.created",
                subject_ids=(key,),
                payload={"kind": "character", "components": components},
            )
        )
    store.append_batch("main", events, expected_sequence=0)
    return store


def _chat(tick, who="friend", speaker="owner"):
    return NewEvent(
        tick=tick,
        phase="resolution",
        event_type="social.interacted",
        actor_id=speaker,
        subject_ids=(speaker, who),
        payload={"target_id": who},
    )


def _exchange(store, tick, *actions, timeline="main"):
    def append(events):
        return store.append_batch(timeline, events, expected_sequence=len(store.read(timeline)))

    sources = append(actions)
    history = store.read(timeline)
    world = replay_world(history)
    args = world, replay_social(history), replay_memory(history)
    events = derive_confidences(*args, sources, tick=tick)
    assert events == derive_confidences(*args, list(reversed(sources)), tick=tick)
    confidences = append(events)
    observations = append(PerceptionEngine().derive([*sources, *confidences], world))
    append(MemoryEngine().derive(replay_knowledge(observations), tick=tick))
    return confidences


def test_confidence_requires_trust_personality_and_local_contact():
    for sociability, tie, should_tell in ((85, 35, True), (5, 35, False), (85, 0, False)):
        store = _store(sociability=sociability, tie=tie)
        (private,) = _exchange(store, 1)
        assert private.subject_ids == ("owner",)
        assert private.event_type == "confidence.formed"
        # Even a strong tie and a previous encounter cannot override absence.
        assert not _exchange(store, 2, _chat(2, "remote"))
        assert not _exchange(store, 3)
        shared = _exchange(store, 4, _chat(4))
        assert bool(shared) == should_tell
        if shared:
            assert shared[0].event_type == "confidence.shared"
            assert shared[0].subject_ids == ("owner", "friend")
            assert shared[0].correlation_id == private.correlation_id
            assert shared[0].caused_by == tuple(
                e.event_id
                for e in store.read("main")
                if e.tick == 4 and e.event_type == "social.interacted"
            )
    assert not _exchange(_store(enabled=False), 1)


def test_personal_memories_persist_across_branches_without_leaking_to_a_witness():
    texts = ("旧船是我卖的。", "我没去过南岸。")
    store = _store(texts=texts)
    formed = _exchange(store, 1)
    assert len({e.payload["secret_id"] for e in formed}) == 2
    store.create_timeline("quiet")
    (one,) = _exchange(store, 2, _chat(2, "neighbor"), _chat(2))
    assert one.payload["target_id"] == "friend" and one.payload["text"] == texts[0]
    api = NarratorReadAPI(WorldInspector(store))
    friend = api.context(perspective_actor_id="friend").model_dump_json()
    assert texts[0] in friend and texts[1] not in friend
    (two,) = _exchange(store, 3, _chat(3))
    assert two.payload["text"] == texts[1]
    # Neither a second approach nor a conversation with the confidant leaks the fact.
    assert not _exchange(store, 4, _chat(4, "neighbor"), _chat(4, "neighbor", "friend"), _chat(4))
    assert not _exchange(store, 2, timeline="quiet")
    for viewpoint, timeline in (("neighbor", "main"), ("remote", "main"), ("friend", "quiet")):
        context = api.context(timeline, perspective_actor_id=viewpoint)
        assert all(text not in context.model_dump_json() for text in texts)
        assert "confidence:" not in context.model_dump_json()
    for viewpoint in ("owner", "friend"):
        context = api.context(perspective_actor_id=viewpoint)
        assert all(text in context.model_dump_json() for text in texts)
        for kind in ("episodic", "semantic"):
            assert (
                sum(
                    r.kind == kind and r.content.get("fact_type") == "confidence.shared"
                    for r in context.memories
                )
                == 2
            )


def test_private_facts_need_direct_evidence_and_do_not_recur_under_continuous_pressure():
    store = _store(texts=(), tie=99)
    assert not _exchange(store, 1, _chat(1))

    def empty(tick):
        return NewEvent(
            tick=tick,
            phase="module",
            event_type="scarcity.perceived",
            actor_id="owner",
            subject_ids=("owner",),
            payload={"food": 0, "pressure": 85},
        )

    debt = NewEvent(
        tick=2,
        phase="social",
        event_type="obligation.created",
        actor_id="owner",
        subject_ids=("owner", "friend"),
        payload={
            "kind": "resource_debt",
            "obligation_id": "loan",
            "debtor_id": "owner",
            "creditor_id": "friend",
            "created_tick": 2,
            "due_tick": 4,
        },
    )
    formed = _exchange(store, 2, empty(2), debt)
    assert [e.payload["kind"] for e in formed] == ["hardship", "debt"]
    evidence = store.read("main")
    assert [e.caused_by[0] for e in formed] == [
        e.event_id for e in evidence if e.event_type in {"scarcity.perceived", "obligation.created"}
    ]
    (shared,) = _exchange(store, 3, empty(3), _chat(3))
    assert shared.payload["kind"] == "hardship"
    # The creditor already knows about their own loan.
    assert not _exchange(store, 4, empty(4), _chat(4))
    (shared,) = _exchange(store, 5, _chat(5, "neighbor"))
    assert shared.payload["kind"] == "debt"
    assert "creditor_id" not in shared.payload


def test_equally_long_histories_differ_when_one_conversation_built_trust():
    store = _store(tie=27)
    _exchange(store, 1)
    store.create_timeline("quiet")
    assert not _exchange(store, 2, _chat(2))
    assert not _exchange(store, 2, timeline="quiet")
    # The same speaker and listener meet in both timelines with the same
    # starting relationship. Only one pair has spent time together before.
    (shared,) = _exchange(store, 3, _chat(3))
    assert shared.event_type == "confidence.shared"
    assert not _exchange(store, 3, _chat(3), timeline="quiet")


def test_forgotten_experience_is_neither_shared_nor_reseeded():
    store = _store(tie=85)
    _exchange(store, 1)
    (private,) = replay_memory(store.read("main")).memories("owner", "episodic")
    forgotten = NewEvent(
        tick=2,
        phase="memory",
        event_type="memory.forgotten",
        actor_id="owner",
        subject_ids=("owner",),
        payload={"owner_id": "owner", "memory_id": private.memory_id},
    )
    assert not _exchange(store, 2, forgotten, _chat(2))
    assert not _exchange(store, 3, _chat(3))


def test_later_disclosure_can_be_earned_in_a_persistent_town_across_restart_and_branch(tmp_path):
    from worldos_core.runner import WorldRunner
    from worldos_core.world_creator import WorldCatalog, WorldConfig

    local = {
        "location": "集市",
        "job": None,
        "food": 5,
        "personality": {"sociability": 88, "risk_tolerance": 45, "generosity": 65},
        "drives": {"belonging": 95, "curiosity": 2, "status": 50, "security": 30},
    }
    secrets = [
        {"text": "我想离开城里。", "sensitivity": 40},
        {"text": "我有个弟弟。", "sensitivity": 90},
    ]
    config = WorldConfig(
        name="河岸",
        character_lives=True,
        seed="river",
        population=3,
        cast=[
            {**local, "name": "萤", "relationships": {"泉": 35}, "secrets": secrets},
            {**local, "name": "泉", "relationships": {"萤": 35}},
            {**local, "name": "岚", "personality": {"sociability": 0, "risk_tolerance": 0}},
        ],
    )
    town = WorldCatalog(tmp_path).create(config)

    def disclosures(runner):
        events = [
            e for e in runner.store.read(runner.timeline_id) if e.event_type == "confidence.shared"
        ]
        return [(e.tick, e.actor_id, e.subject_ids, e.payload) for e in events]

    with WorldRunner(town.database_path) as runner:
        runner.run(1)
        runner.branch("other")
        runner.run(14)
        main = disclosures(runner)
        assert [item[3]["text"] for item in main] == [secret["text"] for secret in secrets]
        assert main[0][0] < main[1][0]
        assert all(item[2] == ("人物-001", "人物-002") for item in main)
        api = NarratorReadAPI(WorldInspector(runner.store))
        friend = api.context(perspective_actor_id="人物-002").model_dump_json()
        neighbor = api.context(perspective_actor_id="人物-003").model_dump_json()
        assert all(secret["text"] in friend and secret["text"] not in neighbor for secret in secrets)

    with WorldRunner(town.database_path, timeline_id="other") as runner:
        runner.run(14)
        assert disclosures(runner) == main
