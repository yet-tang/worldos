import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from worldos_core.events import NewEvent
from worldos_core.inspector import WorldInspector
from worldos_core.life_goals import derive_aspirations
from worldos_core.motivation import MotivationEngine
from worldos_core.narrator import NarratorReadAPI
from worldos_core.planning import PlannerProjection
from worldos_core.runner import WorldRunner
from worldos_core.social import SocialProjection, replay_social
from worldos_core.store import InMemoryEventStore
from worldos_core.world import replay_world
from worldos_core.world_creator import (
    WorldCatalog,
    WorldConfig,
    compile_bootstrap_events,
)


def _town(aim, *, role="background"):
    resident = {
        "location": "集市",
        "hunger": 15,
        "food": 4,
        "job": None,
        "wallet": 0,
        "personality": {"generosity": 60, "sociability": 70, "risk_tolerance": 40, "assertiveness": 20},
        "drives": {"belonging": 80, "curiosity": 55, "security": 45, "wealth": 25, "status": 25},
    }
    quiet = {
        **resident,
        "personality": {"sociability": 0, "generosity": 0, "risk_tolerance": 0},
        "life_goal": "standing",
        "drives": {"belonging": 0, "curiosity": 0, "status": 0},
    }
    return WorldConfig(
        name="河岸",
        population=3,
        character_lives=True,
        seed="worldos",
        cast=[
            {
                **resident,
                "name": "青",
                "role": role,
                "life_goal": aim,
                "relationships": {"梅": 1, "竹": 1},
            },
            {**quiet, "name": "梅", "hunger": 53, "food": 1},
            {**quiet, "name": "竹"},
        ],
    )


def _run(tmp_path, config, ticks=3):
    town = WorldCatalog(tmp_path).create(config)
    with WorldRunner(town.database_path) as runner:
        runner.run(ticks)
        return runner.store.read("main")


def _decisions(history):
    return [
        e.payload["goal_type"]
        for e in history
        if e.actor_id == "人物-001" and e.event_type == "motivation.selected"
    ]


def test_aspiration_changes_real_choices_and_progress_but_cast_role_does_not(tmp_path):
    care = _run(tmp_path, _town("care"))
    friend = _run(tmp_path, _town("belonging"))
    assert _decisions(care)[0] == "help_resident"
    assert _decisions(friend)[0] == "strengthen_relationship"
    assert any(e.event_type == "social.helped" for e in care)
    assert any(e.event_type == "social.interacted" for e in friend)
    assert replay_world(care).entities["人物-001"].components["aspiration"]["progress"] == 1
    hero = _run(tmp_path, _town("care", role="protagonist"))
    assert [e for e in care if e.tick] == [e for e in hero if e.tick]


def test_world_without_cast_has_individual_goals_and_is_reproducible(tmp_path):
    cfg = WorldConfig(name="谷地", character_lives=True, population=6, seed="valley")
    first = _run(tmp_path, cfg, 4)
    assert first == _run(tmp_path, cfg, 4)
    goals = [e for e in first if e.event_type == "life.adopted"]
    assert len({e.actor_id for e in goals}) == 6
    assert len({e.payload["kind"] for e in goals}) > 1
    assert all(e.subject_ids == (e.actor_id,) for e in goals)


def test_achieving_discovery_requires_visiting_distinct_places(tmp_path):
    history = _run(tmp_path, _town("discovery"), 10)
    traveled = [e for e in history if e.event_type == "entity.moved" and e.actor_id == "人物-001"]
    finished = next(e for e in history if e.event_type == "life.fulfilled" and e.actor_id == "人物-001")
    assert (
        len(
            {"集市", *(e.payload["to_location_id"] for e in traveled if e.sequence < finished.sequence)}
        )
        == 3
    )
    assert finished.payload["progress"] == finished.payload["target"] == 3
    assert traveled[1].event_id in finished.caused_by


def test_same_hardship_only_changes_course_when_competing_personal_motives_are_close():
    def response(security, owner):
        store = InMemoryEventStore()
        config = _town("belonging")
        config.cast[0].drives.update(security=security, wealth=security)
        store.append_batch("main", compile_bootstrap_events(config), expected_sequence=0)
        world = replay_world(store.read("main"))
        social = SocialProjection()
        adopted = derive_aspirations(world, social, [], tick=1, initial=True)
        store.append_batch("main", adopted, expected_sequence=len(store.read("main")))
        world = replay_world(store.read("main"))
        incident = store.append_batch(
            "main",
            [
                NewEvent(
                    tick=2,
                    event_type="confidence.formed",
                    phase="module",
                    actor_id=owner,
                    subject_ids=(owner,),
                    payload={"kind": "hardship", "secret_id": "shortage"},
                )
            ],
            expected_sequence=len(store.read("main")),
        )
        result = derive_aspirations(world, social, incident, tick=2)
        return [
            e.payload["kind"]
            for e in result
            if e.event_type == "life.reconsidered" and e.actor_id == "人物-001"
        ]

    assert response(71, "人物-001") == ["security"]
    assert response(25, "人物-001") == []
    assert response(71, "人物-002") == []


def test_past_experience_changes_the_listener_without_changing_physical_state():
    store = InMemoryEventStore()
    store.append_batch("main", compile_bootstrap_events(_town("belonging")), expected_sequence=0)
    social = SocialProjection()
    initial = derive_aspirations(replay_world(store.read("main")), social, [], tick=1, initial=True)
    store.append_batch("main", initial, expected_sequence=len(store.read("main")))
    world = replay_world(store.read("main"))
    engine = MotivationEngine()
    tick = next(i for i in range(3, 6) if engine._due("worldos:人物-001", i))

    def selected(ties):
        proposals = engine.derive(world, PlannerProjection(), social=ties, tick=tick)
        return next(
            e.payload["parameters"]["target_id"]
            for e in proposals
            if e.actor_id == "人物-001" and e.event_type == "motivation.selected"
        )

    assert selected(social) == "人物-002"
    history = store.append_batch(
        "main",
        [
            NewEvent(
                tick=1,
                event_type="social.confronted",
                phase="resolution",
                actor_id="人物-002",
                subject_ids=("人物-002", "人物-001"),
                payload={"target_id": "人物-001"},
            )
        ],
        expected_sequence=len(store.read("main")),
    )
    assert selected(replay_social(history)) == "人物-003"
    assert selected(social) == "人物-002"


def test_private_reserves_and_loan_calculation_do_not_leak_without_ration_module(tmp_path):
    cfg = _town("security")
    cfg.cast[0].food, cfg.cast[0].hunger = 0, 50
    town = WorldCatalog(tmp_path).create(cfg)
    with WorldRunner(town.database_path) as runner:
        runner.run(3)
        narrator = NarratorReadAPI(WorldInspector(runner.store))
        view = narrator.context(perspective_actor_id="人物-002")
        request = next(e for e in view.events if e.event_type == "social.request_resolved")
        assert "roll" not in request.payload and "threshold" not in request.payload
        assert all(e.actor_id == "人物-002" for e in view.events if e.event_type.startswith("life."))
        assert all(
            "人物-002" in e.subject_ids for e in view.events if e.event_type == "entity.component_set"
        )


@pytest.mark.parametrize(
    "data",
    [
        {"character_lives": "true"},
        {"cast": [{"name": "甲", "life_goal": "care"}]},
        {"character_lives": True, "cast": [{"name": "甲", "life_goal": "become_the_hero"}]},
        {"character_lives": True, "cast": [{"name": "甲", "secrets": [{"text": " "}]}]},
        {
            "character_lives": True,
            "cast": [{"name": "甲", "secrets": [{"text": "一", "sensitivity": 0}]}],
        },
        {
            "character_lives": True,
            "cast": [{"name": "甲", "secrets": [{"text": "一"}, {"text": "一"}]}],
        },
    ],
)
def test_invalid_character_creation_is_rejected(data):
    with pytest.raises(ValidationError):
        WorldConfig(name="城", **data)


def test_previous_world_config_still_has_its_exact_identity(tmp_path):
    path = Path(__file__).resolve().parents[1] / "examples" / "one_bowl.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    cfg = WorldConfig.model_validate(data)
    assert "character_lives" not in cfg.identity_payload()
    assert all("life_goal" not in m and "secrets" not in m for m in cfg.identity_payload()["cast"])
    history = _run(tmp_path, cfg, 5)
    assert replay_world(history).canonical_hash().startswith("bba6d70bcfd2")
    assert not any(e.event_type.startswith(("life.", "confidence.", "bond.")) for e in history)


def test_completed_journey_can_open_a_different_goal_without_another_external_trigger(tmp_path):
    cfg = _town("discovery")
    cfg.location_count = 2
    cfg.cast[0].drives["belonging"] = 99
    cfg.cast[0].personality.update(sociability=32, generosity=18)
    cfg.cast[1].location = "农田"
    history = _run(tmp_path, cfg, 9)
    finished = next(e for e in history if e.actor_id == "人物-001" and e.event_type == "life.fulfilled")
    reconsidered = next(
        e for e in history if e.actor_id == "人物-001" and e.event_type == "life.reconsidered"
    )
    assert finished.event_id in reconsidered.caused_by
    assert reconsidered.payload["kind"] == "belonging"
    assert any(e.event_type == "social.interacted" and e.actor_id == "人物-001" for e in history)

    cfg.cast[0].personality["generosity"] = 60
    alternate = _run(tmp_path, cfg, 9)
    changed = next(
        e for e in alternate if e.actor_id == "人物-001" and e.event_type == "life.reconsidered"
    )
    assert changed.payload["kind"] == "care"
    assert any(e.event_type == "social.helped" and e.actor_id == "人物-001" for e in alternate)


def test_inventory_progress_does_not_credit_an_unrelated_confidence():
    store = InMemoryEventStore()
    cfg = _town("security")
    cfg.cast[0].drives.update(security=85, wealth=75)
    store.append_batch("main", compile_bootstrap_events(cfg), expected_sequence=0)
    initial = derive_aspirations(
        replay_world(store.read("main")), SocialProjection(), [], tick=1, initial=True
    )
    store.append_batch("main", initial, expected_sequence=len(store.read("main")))
    events = store.append_batch(
        "main",
        [
            NewEvent(
                tick=2,
                event_type="entity.component_set",
                phase="effects",
                subject_ids=("人物-001",),
                payload={"component": "inventory", "value": {"food": 5}},
            ),
            NewEvent(
                tick=2,
                event_type="confidence.shared",
                phase="module",
                actor_id="人物-002",
                subject_ids=("人物-002", "人物-001"),
                payload={"kind": "authored"},
            ),
        ],
        expected_sequence=len(store.read("main")),
    )
    changes = derive_aspirations(replay_world(store.read("main")), SocialProjection(), events, tick=2)
    progress = next(e for e in changes if e.event_type == "life.progressed")
    assert progress.caused_by == (events[0].event_id,)


def test_riverbank_private_disclosure_and_independent_choices(tmp_path):

    data = json.loads((Path(__file__).resolve().parents[1] / "examples" / "riverbank.json").read_text())
    outcomes = []
    for score in (18, 60):
        data["cast"][0]["personality"]["generosity"] = score
        town = WorldCatalog(tmp_path).create(WorldConfig.model_validate(data))
        with WorldRunner(town.database_path) as runner:
            runner.run(16)
            history = runner.store.read("main")
            shared = next(e for e in history if e.event_type == "confidence.shared")
            assert shared.subject_ids == ("人物-001", "人物-002")
            repayment = next(e for e in history if e.event_type == "social.repaid")
            assert repayment.event_id in shared.caused_by
            reader = NarratorReadAPI(WorldInspector(runner.store))
            outsider = reader.context(perspective_actor_id="人物-003")
            assert repayment.event_id in {e.event_id for e in outsider.events}
            secret = shared.payload["text"]
            assert secret not in outsider.model_dump_json()
            assert (
                secret
                not in reader.context(
                    perspective_actor_id="人物-002", through_sequence=repayment.sequence
                ).model_dump_json()
            )
            assert secret in reader.context(perspective_actor_id="人物-002").model_dump_json()
            outcomes.append(
                (
                    replay_social(history).bond("人物-001", "人物-002").trust,
                    any(e.event_type == "social.helped" and e.actor_id == "人物-001" for e in history),
                )
            )
    assert outcomes[1][0] > outcomes[0][0]
    assert (outcomes[0][1], outcomes[1][1]) == (False, True)
