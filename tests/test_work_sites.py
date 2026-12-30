from worldos_core.inspector import WorldInspector
from worldos_core.narrator import NarratorReadAPI
from worldos_core.runner import WorldRunner
from worldos_core.social import replay_social
from worldos_core.world import replay_world
from worldos_core.world_creator import WorldCatalog, WorldConfig

A, B, C, D = (f"人物-{i:03}" for i in range(1, 5))


def _actor(
    name,
    *,
    food=1,
    hunger=25,
    skill=75,
    risk=55,
    generosity=15,
    sociability=15,
    aim="standing",
    job=None,
    ties=None,
    place="农田",
    role="background",
):
    return {
        "name": name,
        "role": role,
        "location": place,
        "hunger": hunger,
        "food": food,
        "wallet": 0,
        "job": job,
        "relationships": ties or {},
        "life_goal": aim,
        "personality": {
            "generosity": generosity,
            "sociability": sociability,
            "assertiveness": skill,
            "risk_tolerance": risk,
        },
        "drives": {
            "wealth": 60,
            "security": 65,
            "status": 55,
            "belonging": 25,
            "curiosity": 5,
        },
    }


def _config(people, *, shifts=1, pay=4, seed="tide"):
    return WorldConfig(
        name="渡口",
        location_count=2,
        seed=seed,
        population=len(people),
        character_lives=True,
        cast=people,
        work_sites=[{"location": "农田", "name": "秋收", "shifts": shifts, "pay": pay}],
    )


def _run(tmp_path, config, ticks=1):
    town = WorldCatalog(tmp_path).create(config)
    with WorldRunner(town.database_path) as runner:
        runner.run(ticks)
        return runner.store.read("main")


def _events(history, kind):
    return [e for e in history if e.event_type == kind]


def _food(world, owner):
    return world.entities[owner].components["inventory"]["food"]


def test_one_opening_is_paid_only_once_and_both_give_up_regular_output(tmp_path):
    job = {"resource": "wood", "rate": 3}
    cfg = _config(
        [
            _actor("甲", skill=100, risk=95, job=job),
            _actor("乙", skill=20, risk=10, job=job),
        ]
    )
    events = _run(tmp_path, cfg)
    (result,) = _events(events, "work.awarded")
    assert result.payload["contested"]
    assert result.payload["workers"] == [A]
    assert result.payload["contenders"] == [A, B]
    assert result.payload["remaining"] == 0
    world = replay_world(events)
    assert world.entities["农田"].components["work_site"]["shifts"] == 0
    assert not _events(events, "resource.produced")
    assert [_food(world, actor) for actor in (A, B)] == [5, 1]
    starting = replay_world([e for e in events if not e.tick])
    decisions = _events(events, "work.choice")
    assert len(decisions) == 2
    for e in decisions:
        assert e.payload["forgone"] == {"resource": "wood", "quantity": 3}
        old = starting.entities[e.actor_id].components
        after = world.entities[e.actor_id].components
        assert (
            after["needs"]["fatigue"]
            == old["needs"]["fatigue"] + 1 + e.payload["fatigue_cost"]
        )
        assert after["survival"]["fatigue"] == after["needs"]["fatigue"]
    rest = _run(tmp_path, cfg, 3)
    assert len(_events(rest, "work.awarded")) == 1
    assert [(e.tick, e.actor_id) for e in _events(rest, "resource.produced")] == [
        (2, A),
        (2, B),
        (3, A),
        (3, B),
    ]


def test_shared_wage_requires_mutual_assent_and_real_personal_ties(tmp_path):
    people = [
        _actor("甲", sociability=85, ties={"乙": 65}),
        _actor("乙", sociability=85, ties={"甲": 65}),
    ]
    shared = _run(tmp_path, _config(people))
    (outcome,) = _events(shared, "work.awarded")
    assert outcome.payload["workers"] == [A, B]
    assert not outcome.payload["contested"]
    assert [_food(replay_world(shared), actor) for actor in (A, B)] == [3, 3]
    assert replay_social(shared).bond(A, B).trust > 0
    people[1]["relationships"]["甲"] = -40
    denied = _run(tmp_path, _config(people))
    (rival,) = _events(denied, "work.awarded")
    assert rival.payload["contested"]
    assert len(rival.payload["workers"]) == 1


def test_standing_aside_retains_normal_job_and_no_fictitious_pay(tmp_path):
    first = _actor(
        "甲",
        skill=20,
        food=3,
        generosity=100,
        aim="care",
        ties={"乙": 60},
        job={"resource": "wood", "rate": 2},
    )
    second = _actor("乙", hunger=60, food=0)
    history = _run(tmp_path, _config([first, second]))
    (event,) = _events(history, "work.awarded")
    assert event.payload["yielded"] == {A: B}
    assert event.payload["workers"] == [B] and event.payload["contenders"] == [B]
    assert not event.payload["contested"]
    assert [
        (e.actor_id, e.payload["quantity"])
        for e in _events(history, "resource.produced")
    ] == [(A, 2)]
    assert replay_social(history).bond(B, A).trust > 0


def test_work_requires_local_eligible_interest_no_automatic_conflict(tmp_path):
    idle = [
        _actor("甲", food=12),
        _actor("乙", hunger=69),
        _actor("丙", place="集市"),
        _actor("丁", job={"resource": "food", "rate": 5}),
    ]
    events = _run(tmp_path, _config(idle))
    assert not _events(events, "work.awarded") and not _events(events, "work.choice")
    state = replay_world(events)
    assert state.entities["农田"].components["work_site"]["shifts"] == 1
    assert _food(state, D) == 6


def test_equally_good_partners_not_selected_by_actor_order(tmp_path):
    names = ["甲", "乙", "丙"]
    people = [
        _actor(
            n,
            food=0,
            hunger=23,
            sociability=90,
            skill=70,
            risk=60,
            generosity=20,
            ties={other: 60 for other in names if n != other},
        )
        for n in names
    ]
    pairs = set()
    for seed in ("s", "u", "v", "b", "q", "z"):
        history = _run(tmp_path, _config(people, seed=seed))
        (result,) = _events(history, "work.awarded")
        assert len(result.payload["workers"]) == 2
        pairs.add(tuple(result.payload["workers"]))
    assert len(pairs) > 1


def test_work_memories_have_stable_identity_and_exhaustion_after_fork(tmp_path):
    cfg = _config(
        [_actor("甲", food=0, skill=100, risk=90), _actor("乙", food=0, skill=60)],
        shifts=3,
        pay=2,
    )
    path = WorldCatalog(tmp_path).create(cfg).database_path
    with WorldRunner(path) as runner:
        runner.run(1)
        runner.branch("sibling")
        runner.run(3)
        expected = runner.store.read("main")
    with WorldRunner(path, timeline_id="sibling") as runner:
        runner.run(3)
        actual = runner.store.read("sibling")
        assert (
            replay_world(actual).canonical_hash()
            == replay_world(expected).canonical_hash()
        )
        assert [e.payload for e in _events(actual, "work.awarded")] == [
            e.payload for e in _events(expected, "work.awarded")
        ]
        assert [e.payload for e in _events(actual, "work.choice")] == [
            e.payload for e in _events(expected, "work.choice")
        ]
        assert [e.payload["remaining"] for e in _events(actual, "work.awarded")] == [
            2,
            1,
            0,
        ]

        def remembered(history):
            return [
                e.payload["belief_id"]
                for e in _events(history, "belief.updated")
                if e.payload["fact_type"]
                in {"work.choice", "work.awarded", "bond.changed"}
            ]

        assert remembered(expected) == remembered(actual)


def test_prior_setback_alone_can_change_what_the_same_person_wins(tmp_path):
    from worldos_core.events import NewEvent
    from worldos_core.memory import replay_memory

    cfg = _config(
        [
            _actor("甲", skill=100, risk=100, food=0),
            _actor("乙", skill=80, risk=80, food=2, hunger=10),
        ],
        shifts=2,
        pay=2,
        seed="ebb-4",
    )
    path = WorldCatalog(tmp_path).create(cfg).database_path
    with WorldRunner(path) as runner:
        runner.run(1)
        history = runner.store.read("main")
        runner.branch("forgotten")
        (episode,) = [
            m
            for m in replay_memory(history).memories(B, "episodic")
            if m.content.get("fact_type") == "work.awarded"
        ]
        runner.store.append_batch(
            "forgotten",
            [
                NewEvent(
                    tick=1,
                    phase="memory",
                    event_type="memory.forgotten",
                    actor_id=B,
                    subject_ids=(B,),
                    payload={"owner_id": B, "memory_id": episode.memory_id},
                )
            ],
            expected_sequence=len(history),
        )
        other = runner.store.read("forgotten")
        assert (
            replay_world(history).canonical_hash()
            == replay_world(other).canonical_hash()
        )
        assert replay_social(history) == replay_social(other)
        runner.run(1)
        remembered = runner.store.read("main")
    with WorldRunner(path, timeline_id="forgotten") as runner:
        runner.run(1)
        forgotten = runner.store.read("forgotten")

    def bids(h):
        return [
            (e.payload["reason"], e.payload["effort"])
            for e in _events(h, "work.choice")
            if e.tick == 2 and e.actor_id == B
        ]

    assert bids(remembered) == [("setback", 6)]
    assert bids(forgotten) == [("reserve", 5)]
    assert [e.payload["workers"] for e in _events(remembered, "work.awarded")] == [
        [A],
        [B],
    ]
    assert [e.payload["workers"] for e in _events(forgotten, "work.awarded")] == [
        [A],
        [A],
    ]


def test_private_reasons_public_local_result_and_multiple_sites(tmp_path):
    cfg = _config(
        [_actor("甲"), _actor("乙"), _actor("丙", food=14), _actor("丁", place="集市")]
    )
    data = cfg.identity_payload()
    data["work_sites"].append(
        {"name": "缝补", "location": "集市", "shifts": 2, "pay": 6}
    )
    path = WorldCatalog(tmp_path).create(WorldConfig.model_validate(data)).database_path
    with WorldRunner(path) as runner:
        runner.run(1)
        api = NarratorReadAPI(WorldInspector(runner.store))
        for person in (A, B, C, D):
            view = api.context(perspective_actor_id=person)
            (award,) = _events(view.events, "work.awarded")
            assert award.payload["site"] == ("缝补" if person == D else "秋收")
            assert (
                not {"pressure", "reason", "effort", "fatigue_cost", "forgone"}
                & award.payload.keys()
            )
            assert [e.actor_id for e in _events(view.events, "work.choice")] == (
                [] if person == C else [person]
            )
            for fact in (*view.observations, *view.beliefs):
                if fact.fact_type == "work.choice":
                    assert fact.data["actor_id"] == person
            for record in view.memories:
                if record.content.get("fact_type") == "work.choice":
                    assert record.content["data"]["actor_id"] == person
        state = replay_world(runner.store.read("main"))
        assert state.entities["集市"].components["work_site"]["shifts"] == 1
        assert state.entities["农田"].components["work_site"]["shifts"] == 0
        assert _food(state, D) == 7


def test_two_moons_unwritten_people_can_quarrel_or_team_up(tmp_path):
    import json
    from pathlib import Path

    from examples.one_bowl import vary_cast
    from worldos_core.world_creator import compile_bootstrap_events

    def settings():
        return json.loads(
            (Path(__file__).parents[1] / "examples/two_moons.json").read_text()
        )

    base = settings()
    assert "cast" not in base
    cfg = WorldConfig.model_validate(base)
    main = _run(tmp_path, cfg, 7)
    assert _run(tmp_path, cfg, 7) == main
    first, second = "人物-004", "人物-005"
    awards = _events(main, "work.awarded")
    assert [e.payload["workers"] for e in awards] == [
        [second],
        [second],
        ["人物-006"],
        [first],
    ]
    assert [
        e.payload["grievance_delta"]
        for e in _events(main, "bond.changed")
        if e.actor_id == first
        and e.payload["other_id"] == second
        and e.payload["reason"] == "work.awarded"
    ] == [2, 2]
    assert [
        (e.tick, e.actor_id, e.payload["target_id"])
        for e in _events(main, "social.confronted")
    ] == [(4, first, second), (7, second, first)]
    assert any(
        e.actor_id == first
        and e.tick == 7
        and e.payload["previous_kind"] == "care"
        and e.payload["kind"] == "standing"
        for e in _events(main, "life.reconsidered")
    )
    for trait, ties in (
        (["温清月", "assertiveness", "30"], []),
        (None, [("温清月", "沈清月", "70"), ("沈清月", "温清月", "70")]),
    ):
        variant = settings()
        vary_cast(variant, trait, ties)
        adjusted = WorldConfig.model_validate(variant)
        expected = compile_bootstrap_events(cfg)[1:]
        actual = compile_bootstrap_events(adjusted)[1:]
        for e in expected:
            if e.subject_ids == (first,) and trait:
                e.payload["components"]["personality"]["assertiveness"] = 30
            if e.subject_ids in ((first,), (second,)) and ties:
                other = first if e.subject_ids == (second,) else second
                e.payload["components"]["relationships"][other] = 70
        assert actual == expected
        result = _run(tmp_path, adjusted, 7)
        assert not _events(result, "social.confronted")
        workers = [e.payload["workers"] for e in _events(result, "work.awarded")]
        if ties:
            assert workers[:2] == [[first, second], [first, second]]
        else:
            assert workers == [e.payload["workers"] for e in awards]
    base.pop("work_sites")
    assert not _events(
        _run(tmp_path, WorldConfig.model_validate(base), 7), "social.confronted"
    )


def test_public_roles_do_not_change_work_and_inactive_workers_do_not_bid(tmp_path):
    from worldos_core.events import NewEvent

    people = [_actor("甲"), _actor("乙")]
    cfg = _config(people)
    ordinary = _run(tmp_path, cfg)
    people[1]["role"] = "protagonist"
    hero = _run(tmp_path, _config(people))
    assert [e for e in hero if e.tick] == [e for e in ordinary if e.tick]
    path = WorldCatalog(tmp_path).create(cfg).database_path
    with WorldRunner(path) as runner:
        store = runner.store
        store.append_batch(
            "main",
            [
                NewEvent(
                    tick=0,
                    phase="effects",
                    event_type="entity.deactivated",
                    actor_id=A,
                    subject_ids=(A,),
                )
            ],
            expected_sequence=len(store.read("main")),
        )
        runner.run(1)
        (result,) = _events(store.read("main"), "work.awarded")
        assert result.subject_ids == (B,)
        assert result.metadata["witness_ids"] == [B]


def test_work_does_not_bank_fractional_regular_output(tmp_path):
    from worldos_core.events import NewEvent

    cfg = _config([_actor("乙", job={"resource": "food", "rate": 1})])
    path = WorldCatalog(tmp_path).create(cfg).database_path
    with WorldRunner(path) as runner:
        store = runner.store
        store.append_batch(
            "main",
            [
                NewEvent(
                    tick=0,
                    phase="stimulus",
                    event_type="world.stimulus.resource_shock",
                    payload={
                        "resource": "food",
                        "magnitude": -0.5,
                        "duration_ticks": 3,
                    },
                )
            ],
            expected_sequence=len(store.read("main")),
        )
        runner.run(3)
        history = store.read("main")
    assert [e.tick for e in _events(history, "work.awarded")] == [1]
    assert [
        (e.tick, e.payload["quantity"], e.payload["production_carry"])
        for e in _events(history, "resource.produced")
    ] == [(2, 0, 0.5), (3, 1, 0.0)]
    assert _food(replay_world(history), A) == 6


def test_work_debt_and_a_real_prior_favor_can_change_the_decision(tmp_path):
    from worldos_core.events import NewEvent

    # B has no greater visible need. An open obligation is personal evidence for A alone.
    first = _actor("甲", food=3, skill=10, generosity=85, ties={"乙": 30})
    second = _actor("乙", food=1)
    cfg = _config([first, second])
    normal = _run(tmp_path, cfg)
    assert _events(normal, "work.awarded")[0].payload["contested"]
    path = WorldCatalog(tmp_path).create(cfg).database_path
    with WorldRunner(path) as runner:
        store = runner.store
        store.append_batch(
            "main",
            [
                NewEvent(
                    tick=0,
                    phase="social",
                    event_type="obligation.created",
                    actor_id=A,
                    subject_ids=(A, B),
                    payload={
                        "obligation_id": "earlier",
                        "kind": "favor",
                        "debtor_id": A,
                        "creditor_id": B,
                        "created_tick": 0,
                        "due_tick": 6,
                        "resource": "food",
                        "quantity": 1,
                    },
                )
            ],
            expected_sequence=len(store.read("main")),
        )
        runner.run(1)
        history = store.read("main")
        (award,) = _events(history, "work.awarded")
        assert award.payload["yielded"] == {A: B}
        (choice,) = [e for e in _events(history, "work.choice") if e.actor_id == A]
        assert choice.payload["reason"] == "reciprocity" and "earlier" not in str(
            award.payload
        )
        assert not any(
            e.correlation_id == award.correlation_id
            for e in _events(history, "obligation.fulfilled")
        )
