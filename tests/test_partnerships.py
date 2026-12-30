import json
from pathlib import Path

from examples.one_bowl import vary_cast
from worldos_core.events import NewEvent
from worldos_core.inspector import WorldInspector
from worldos_core.knowledge import replay_knowledge
from worldos_core.memory import MemoryEngine, replay_memory
from worldos_core.modules import ModuleContext
from worldos_core.narrator import NarratorReadAPI
from worldos_core.partnerships import _remember
from worldos_core.perception import PerceptionEngine
from worldos_core.runner import WorldRunner
from worldos_core.social import replay_social
from worldos_core.store import InMemoryEventStore
from worldos_core.world import replay_world
from worldos_core.world_creator import (
    WorldCatalog,
    WorldConfig,
    compile_bootstrap_events,
)

A, B, C, D = [f"人物-{i:03d}" for i in range(1, 5)]


def _data():
    path = Path(__file__).parents[1] / "examples/shared_granary.json"
    return json.loads(path.read_text())


def _actor(name, other, **overrides):
    return {
        "name": name,
        "food": 2,
        "job": {"resource": "cloth", "rate": 1},
        "hunger": 10,
        "wallet": 0,
        "personality": {"sociability": 90, "risk_tolerance": 70, "generosity": 85},
        "relationships": {other: 60},
        "life_goal": "belonging",
        "location": "农田",
        **overrides,
    }


def _config(**kwargs):
    return WorldConfig(
        name="禾田",
        seed="autumn",
        population=2,
        location_count=2,
        character_lives=True,
        partnerships=True,
        cast=[_actor("甲", "乙"), _actor("乙", "甲", **kwargs)],
    )


def _events(events, kind):
    return [e for e in events if e.event_type == kind]


def _run(tmp_path, cfg, ticks):
    with WorldRunner(WorldCatalog(tmp_path).create(cfg).database_path) as runner:
        runner.run(ticks)
        return runner.store.read("main")


def _books(events):
    return replay_world(events).entities["农田"].components.get("partnerships", [])


def _food(history, key):
    return replay_world(history).entities[key].components["inventory"]["food"]


def _append(runner, event_type, actor=None, **payload):
    h = runner.store.read("main")
    event = NewEvent(
        tick=h[-1].tick,
        phase="module",
        event_type=event_type,
        actor_id=actor,
        subject_ids=(actor,) if actor else (),
        payload=payload,
    )
    runner.store.append_batch("main", [event], expected_sequence=len(h))


def test_investment_is_mutual_local_voluntary_and_debited(tmp_path):
    h = _run(tmp_path, _config(), 1)
    assert [_food(h, k) for k in (A, B)] == [1, 1]
    assert _books(h)[0]["stock"] == 2
    assert not _events(h, "partnership.settled")
    unwilling = _run(tmp_path, _config(relationships={"甲": -5}), 1)
    assert [e.actor_id for e in _events(unwilling, "partnership.choice")] == [A]
    assert not _books(unwilling)
    assert [_food(unwilling, k) for k in (A, B)] == [2, 2]
    for opts in ({"food": 1}, {"location": "集市"}, {"hunger": 69}):
        assert not _books(_run(tmp_path, _config(**opts), 1))
    with WorldRunner(WorldCatalog(tmp_path).create(_config()).database_path) as r:
        _append(
            r,
            "entity.component_set",
            B,
            component="needs",
            value={"hunger": 10, "fatigue": 74},
        )
        r.run(1)
        assert not _books(r.store.read("main"))
    with WorldRunner(WorldCatalog(tmp_path).create(_config()).database_path) as r:
        _append(
            r,
            "obligation.created",
            B,
            obligation_id="open",
            kind="resource_debt",
            debtor_id=B,
            creditor_id=A,
            created_tick=0,
            due_tick=6,
            resource="food",
            quantity=1,
        )
        r.run(1)
        assert not _books(r.store.read("main"))


def test_shared_harvest_accounts_for_shock_carry_and_lost_work(tmp_path):
    with WorldRunner(WorldCatalog(tmp_path).create(_config()).database_path) as r:
        _append(
            r,
            "world.stimulus.resource_shock",
            resource="food",
            duration_ticks=3,
            magnitude=-0.5,
        )
        r.run(2)
        h = r.store.read("main")
        assert _books(h)[0]["carry"] == 0.5
        assert _books(h)[0]["stock"] == 0
        (p,) = [e.payload for e in _events(h, "partnership.settled")]
        assert p["workers"] == [A, B] and p["harvest"] == 1
        assert not p["refused"] and len(p["supported"]) == 1
        assert sum(_food(h, k) for k in (A, B)) == 5
        assert all(e.tick == 1 for e in _events(h, "resource.produced"))
        assert all(
            e.payload["fatigue_cost"] == 2 and e.payload["forgone"]["quantity"] == 1
            for e in _events(h, "partnership.choice")
            if e.tick == 2
        )
        r.run(1)
        next_h = r.store.read("main")
        assert _books(next_h)[0]["harvested"] == 3
        assert _books(next_h)[0]["carry"] == 0


def test_travel_pauses_the_account_and_death_preserves_both_shares(tmp_path):
    path = WorldCatalog(tmp_path).create(_config()).database_path
    with WorldRunner(path) as r:
        r.run(1)
        before = _books(r.store.read("main"))
        _append(r, "entity.moved", A, to_location_id="集市")
    with WorldRunner(path) as r:
        r.run(1)
        assert _books(r.store.read("main")) == before
        _append(r, "entity.deactivated", B)
        _append(r, "entity.moved", A, to_location_id="农田")
    with WorldRunner(path) as r:
        r.run(2)
        h = r.store.read("main")
        (closed,) = _events(h, "partnership.dissolved")
        assert (
            closed.payload["payouts"] == {A: 1, B: 1}
            and not closed.payload["initiators"]
        )
        assert not _books(h) and not _events(h, "partnership.settled")
        assert _food(h, A) == 2 and _food(h, B) == 1
        assert replay_world(h).entities["农田"].components["partnership_estates"] == {
            B: 1
        }


def test_earlier_closure_cannot_erase_later_cooperation_in_one_tick():
    store = InMemoryEventStore()
    store.append_batch("main", compile_bootstrap_events(_config()))
    world = replay_world(store.read("main"))
    old = store.append_batch(
        "main",
        [
            NewEvent(
                tick=2,
                phase="module",
                event_type="partnership.dissolved",
                actor_id=A,
                subject_ids=(A, B),
                correlation_id=f"farm:1:农田:{A}:{B}:2",
                payload={"members": [A, B]},
            ),
            NewEvent(
                tick=2,
                phase="module",
                event_type="work.awarded",
                actor_id=A,
                subject_ids=(A, B),
                correlation_id="work:2:农田",
                payload={"workers": [A, B]},
            ),
        ],
    )
    observations = store.append_batch("main", PerceptionEngine().derive(old, world))
    memories = store.append_batch(
        "main", MemoryEngine().derive(replay_knowledge(observations), tick=2)
    )
    ctx = ModuleContext(
        timeline_id="main",
        tick=3,
        world=world,
        history=(),
        memory=replay_memory(memories),
    )
    for owner, other in [(A, B), (B, A)]:
        past = _remember(ctx, owner)[other]
        assert past.teamwork == 1 and not past.separated


def test_every_ration_and_day_of_labor_is_accounted_for(tmp_path):
    cfg = WorldConfig.model_validate(_data())
    # Follow the grain past the early successful visits into actual spoilage.
    h = _run(tmp_path, cfg, 24)
    balances, active = {}, set()
    upkeep, lost = 0, 0
    for e in h:
        if not e.event_type.startswith("partnership."):
            continue
        p = e.payload
        key = p["partnership_id"]
        if e.event_type == "partnership.choice":
            upkeep += p["reason"] == "upkeep"
            continue
        if e.event_type == "partnership.formed":
            assert key not in balances and not active.intersection(e.subject_ids)
            active.update(e.subject_ids)
            balances[key] = 2
        elif e.event_type == "partnership.settled":
            assert set(p["workers"]) <= set(e.subject_ids)
            if p["workers"]:
                assert not p["spoiled"]
            for k in p["workers"]:
                assert not any(
                    r.tick == e.tick
                    and r.actor_id == k
                    and r.event_type in ("resource.produced", "work.choice")
                    for r in h
                )
            assert all(
                (p["payouts"][k] == 2) == (k in p["supported"]) for k in e.subject_ids
            )
            assert not set(p["supported"]).intersection(p["refused"])
            balances[key] += p["harvest"] - p["spoiled"] - sum(p["payouts"].values())
            lost += p["spoiled"]
        elif e.event_type == "partnership.dissolved":
            active.difference_update(e.subject_ids)
            assert sum(p["payouts"].values()) == balances[key]
            balances[key] = 0
        assert balances[key] == p["stock"] >= 0
    assert lost > 0 and upkeep > 0
    assert active == {k for b in _books(h) for k in b["members"]}
    for book in _books(h):
        assert book["stock"] == balances[book["partnership_id"]]
        assert (
            book["stock"] + book["spoiled"] + sum(book["drawn"].values())
            == 2 + book["harvested"]
        )


def test_books_private_choices_personal_and_fork_restart_stable(tmp_path):
    path = (
        WorldCatalog(tmp_path).create(WorldConfig.model_validate(_data())).database_path
    )
    with WorldRunner(path) as r:
        r.run(3)
        r.branch("twin")
        r.run(4)
        h = r.store.read("main")
        api = NarratorReadAPI(WorldInspector(r.store))
        for owner in (A, B, C, D):
            view = api.context(perspective_actor_id=owner)
            actual = [
                e.event_id
                for e in view.events
                if e.event_type.startswith("partnership.")
            ]
            assert actual == [
                e.event_id
                for e in h
                if e.event_type.startswith("partnership.") and owner in e.subject_ids
            ]
            assert all(
                e.actor_id == owner for e in _events(view.events, "partnership.choice")
            )
            assert all(
                e.payload.get("component") != "partnerships" for e in view.events
            )
            for m in view.memories:
                if m.content.get("fact_type") == "partnership.choice":
                    assert m.content["data"]["actor_id"] == owner
    with WorldRunner(path, timeline_id="twin") as twin:
        twin.run(4)
        other = twin.store.read("twin")
        assert replay_world(h).canonical_hash() == replay_world(other).canonical_hash()

        def decisions(history):
            return [
                (e.tick, e.event_type, e.payload)
                for e in history
                if e.event_type.startswith(("partnership.", "bond."))
            ]

        assert decisions(h) == decisions(other)


def test_earned_surplus_can_be_taken_before_it_spoils(tmp_path):
    h = _run(tmp_path, WorldConfig.model_validate(_data()), 22)
    prior = {}
    draws = []
    for e in h:
        p = e.payload
        if e.event_type == "entity.component_set" and p["component"] == "partnerships":
            for book in p["value"]:
                previous = prior.get(book["partnership_id"])
                if previous and sum(book["labor"].values()) > sum(
                    previous["labor"].values()
                ):
                    assert book["exposure"] == 0
        if e.event_type == "partnership.choice" and p.get("surplus"):
            last = prior[p["partnership_id"]]
            assert last["labor"][e.actor_id] > last["drawn"][e.actor_id]
            assert last["stock"] > 2 and p["request"] == 1
            draws.append((e.actor_id, e.correlation_id))
        if e.event_type == "partnership.settled":
            prior[p["partnership_id"]] = p
            assert "surplus" not in p
            for member in p["members"]:
                if (member, e.correlation_id) in draws:
                    assert p["payouts"][member] == 1
    assert draws
    assert any(actor in (B, D) for actor, _ in draws)


def test_an_actual_memory_can_change_the_decision_to_leave(tmp_path):
    path = (
        WorldCatalog(tmp_path).create(WorldConfig.model_validate(_data())).database_path
    )
    with WorldRunner(path) as r:
        r.run(4)
        r.branch("forgotten")
        history = r.store.read("main")
        (episode,) = [
            m
            for m in replay_memory(history).memories(D, "episodic")
            if m.tick == 4 and m.content.get("fact_type") == "partnership.settled"
        ]
        r.store.append_batch(
            "forgotten",
            [
                NewEvent(
                    tick=4,
                    phase="memory",
                    event_type="memory.forgotten",
                    actor_id=D,
                    subject_ids=(D,),
                    payload={"owner_id": D, "memory_id": episode.memory_id},
                )
            ],
            expected_sequence=len(history),
        )
        fork = r.store.read("forgotten")
        assert (
            replay_world(history).canonical_hash()
            == replay_world(fork).canonical_hash()
        )
        assert replay_social(history) == replay_social(fork)
        r.run(1)
        closed = r.store.read("main")
    with WorldRunner(path, timeline_id="forgotten") as r:
        r.run(1)
        stayed = r.store.read("forgotten")
    assert _events(closed, "partnership.dissolved")[0].payload["initiators"] == [D]
    assert not _events(stayed, "partnership.dissolved")
    assert any(b["members"] == [A, D] for b in _books(stayed))


def test_no_cast_shared_granary_takes_different_paths(tmp_path):
    data = _data()
    assert "cast" not in data
    cfg = WorldConfig.model_validate(data)
    h = _run(tmp_path, cfg, 10)
    assert [
        (e.tick, e.subject_ids)
        for e in _events(h, "partnership.formed")
        if D in e.subject_ids
    ] == [(1, (A, D)), (6, (B, D))]
    assert [
        e.tick for e in _events(h, "partnership.settled") if D in e.payload["refused"]
    ] == [2, 3, 4]
    (closed,) = _events(h, "partnership.dissolved")
    assert closed.tick == 5 and closed.payload["payouts"] == {A: 1, D: 1}
    assert any(
        e.payload["workers"] == [B, D] for e in _events(h, "partnership.settled")
    )
    vary_cast(data, ["苏若远", "generosity", "50"], [])
    alt = WorldConfig.model_validate(data)
    expected = compile_bootstrap_events(cfg)[1:]
    for e in expected:
        if e.subject_ids == (A,):
            e.payload["components"]["personality"]["generosity"] = 50
    assert compile_bootstrap_events(alt)[1:] == expected
    changed = _run(tmp_path, alt, 10)
    assert not _events(changed, "partnership.dissolved")
    assert [
        e.tick
        for e in _events(changed, "partnership.settled")
        if D in e.payload["supported"]
    ] == [2, 3]


def test_personal_goal_alone_can_change_consent_without_new_personality(tmp_path):
    data = _data()
    original = compile_bootstrap_events(WorldConfig.model_validate(data))[1:]
    vary_cast(data, None, [], ["苏若远", "care"])
    cfg = WorldConfig.model_validate(data)
    for e in original:
        if e.subject_ids == (A,):
            e.payload["components"]["initial_life_goal"] = "care"
    assert compile_bootstrap_events(cfg)[1:] == original
    h = _run(tmp_path, cfg, 10)
    assert not _events(h, "partnership.dissolved")
    assert [
        e.tick for e in _events(h, "partnership.settled") if D in e.payload["supported"]
    ] == [2, 3]


def test_even_a_favorable_role_cannot_buy_a_larger_share(tmp_path):
    def terms(cfg):
        return [
            e.payload
            for e in _run(tmp_path, cfg, 3)
            if e.event_type.startswith("partnership.")
        ]

    assert terms(_config()) == terms(_config(role="protagonist"))
